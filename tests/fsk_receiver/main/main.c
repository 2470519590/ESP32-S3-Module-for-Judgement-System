#include <inttypes.h>
#include <stdio.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/gpio.h"
#include "driver/mcpwm_cap.h"
#include "esp_app_desc.h"
#include "esp_attr.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "fsk_decode.h"

#define CAPTURE_GPIO 17
#define RING_SIZE 8192U
static uint32_t captures[RING_SIZE];
static uint32_t producer, consumer, ring_overflow;
static FskDecoder decoder;
static uint32_t period_hist[41], period_outside, previous_stamp;
static bool have_stamp;
static uint32_t checked_frames, payload_errors;
static uint32_t checked_commands[4];
static uint16_t expected_index[4];
static bool have_index[4];
static bool Matches(unsigned cmd, unsigned n)
{
    const uint8_t *p = decoder.stats.last_payload[cmd];
    if (cmd == 0) {
        uint8_t status = 1U | ((n & 1U) << 2U) | (((n >> 1U) & 1U) << 3U) |
                         ((n % 3U) << 4U) | (((n / 3U) % 3U) << 6U);
        return p[0] == status && p[1] == (n & 3U);
    }
    if (cmd == 1 || cmd == 2)
        return (p[0] | ((unsigned)p[1] << 8)) == 11000U + n % 1000U &&
               (p[2] | ((unsigned)p[3] << 8)) == n * (cmd == 1 ? 37U : 53U) % 5000U;
    return p[0] == 28U + n % 40U && p[1] == 20U && p[2] == n % 21U;
}
/* Validate every CRC-valid payload against the sender's published test pattern.
   Each command has its own index: a log snapshot can straddle a send cycle. */
static void CheckPayload(void)
{
    unsigned cmd = 0;
    for (unsigned i = 0; i < 4; ++i)
        if (decoder.stats.command_frames[i] != checked_commands[i]) cmd = i;
    checked_commands[cmd] = decoder.stats.command_frames[cmd];
    unsigned modulus = cmd == 0 ? 36U : cmd == 3 ? 840U : 5000U;
    if (!have_index[cmd]) {
        unsigned n;
        for (n = 0; n < modulus && !Matches(cmd, n); ++n) {}
        if (n == modulus) { ++payload_errors; return; }
        expected_index[cmd] = n;
        have_index[cmd] = true;
    }
    if (!Matches(cmd, expected_index[cmd])) ++payload_errors;
    expected_index[cmd] = (expected_index[cmd] + 1U) % modulus;
}
static bool IRAM_ATTR Capture(mcpwm_cap_channel_handle_t channel,
                             const mcpwm_capture_event_data_t *event, void *context)
{
    (void)channel; (void)context;
    uint32_t head = __atomic_load_n(&producer, __ATOMIC_RELAXED);
    uint32_t tail = __atomic_load_n(&consumer, __ATOMIC_ACQUIRE);
    if (head - tail == RING_SIZE) __atomic_fetch_add(&ring_overflow, 1U, __ATOMIC_RELAXED);
    else {
        captures[head & (RING_SIZE - 1U)] = event->cap_value;
        __atomic_store_n(&producer, head + 1U, __ATOMIC_RELEASE);
    }
    return false;
}
static unsigned U16(const uint8_t *p) { return p[0] | ((unsigned)p[1] << 8); }
void app_main(void)
{
    printf("Firmware version: %s\n", esp_app_get_description()->version);
    /* GPIO17 was UART TX in the main application. Here it is strictly an input. */
    ESP_ERROR_CHECK(gpio_reset_pin(CAPTURE_GPIO));
    ESP_ERROR_CHECK(gpio_set_direction(CAPTURE_GPIO, GPIO_MODE_INPUT));
    mcpwm_cap_timer_handle_t timer;
    mcpwm_cap_channel_handle_t channel;
    mcpwm_capture_timer_config_t tc = {.group_id = 0, .clk_src = MCPWM_CAPTURE_CLK_SRC_DEFAULT};
    ESP_ERROR_CHECK(mcpwm_new_capture_timer(&tc, &timer));
    uint32_t hz;
    ESP_ERROR_CHECK(mcpwm_capture_timer_get_resolution(timer, &hz));
    FskDecoder_Init(&decoder, hz);
    mcpwm_capture_channel_config_t cc = {.gpio_num = CAPTURE_GPIO, .prescale = 1,
                                        .flags.pos_edge = true};
    ESP_ERROR_CHECK(mcpwm_new_capture_channel(timer, &cc, &channel));
    mcpwm_capture_event_callbacks_t callbacks = {.on_cap = Capture};
    ESP_ERROR_CHECK(mcpwm_capture_channel_register_event_callbacks(channel, &callbacks, NULL));
    ESP_ERROR_CHECK(mcpwm_capture_timer_enable(timer));
    ESP_ERROR_CHECK(mcpwm_capture_channel_enable(channel));
    ESP_ERROR_CHECK(mcpwm_capture_timer_start(timer));
    printf("FSK BENCH ONLY: PC0 -> GPIO17, GND common; capture=%"PRIu32" Hz; 29940/30060 Hz, 4800 baud\n", hz);
    uint32_t previous[4] = {0};
    int64_t next_log = esp_timer_get_time() + 1000000;
    for (;;) {
        uint32_t tail = __atomic_load_n(&consumer, __ATOMIC_RELAXED);
        uint32_t head = __atomic_load_n(&producer, __ATOMIC_ACQUIRE);
        while (tail != head) {
            uint32_t stamp = captures[tail & (RING_SIZE - 1U)];
            if (have_stamp) {
                uint32_t period = stamp - previous_stamp;
                if (period >= 2645 && period <= 2685) ++period_hist[period - 2645];
                else ++period_outside;
            }
            previous_stamp = stamp;
            have_stamp = true;
            FskDecoder_Edge(&decoder, stamp);
            if (decoder.stats.frames != checked_frames) {
                checked_frames = decoder.stats.frames;
                CheckPayload();
            }
            __atomic_store_n(&consumer, ++tail, __ATOMIC_RELEASE);
        }
        if (esp_timer_get_time() >= next_log) {
            next_log += 1000000;
            FskStats *s = &decoder.stats;
            printf("FSK edges=%"PRIu32" frames=%"PRIu32" cmd/s=%"PRIu32",%"PRIu32",%"PRIu32",%"PRIu32
                   " missing_mod256=%"PRIu32" duplicate=%"PRIu32" crc8=%"PRIu32" crc16=%"PRIu32
                   " format=%"PRIu32" uart_stop=%"PRIu32" period_bad=%"PRIu32" ring_drop=%"PRIu32" seq=%u time_us=%"PRId64" payload_errors=%"PRIu32"\n",
                   s->edges, s->frames, s->command_frames[0]-previous[0], s->command_frames[1]-previous[1],
                   s->command_frames[2]-previous[2], s->command_frames[3]-previous[3], s->sequence_missing,
                   s->duplicates,s->crc8_errors,s->crc16_errors,s->format_errors,s->framing_errors,
                   s->period_errors,__atomic_load_n(&ring_overflow,__ATOMIC_RELAXED),s->last_sequence,
                   esp_timer_get_time(),payload_errors);
            printf("HIST base=2645 outside=%"PRIu32" counts=", period_outside);
            for (unsigned i = 0; i < 41; ++i) printf(i ? ",%"PRIu32 : "%"PRIu32, period_hist[i]);
            printf("\n");
            printf("DATA status=%02x %02x chassis=%u mV/%u mA other=%u mV/%u mA energy=%u W/%u J/%u J period_ticks=%"PRIu32"..%"PRIu32"\n",
                   s->last_payload[0][0],s->last_payload[0][1],U16(s->last_payload[1]),U16(s->last_payload[1]+2),
                   U16(s->last_payload[2]),U16(s->last_payload[2]+2),s->last_payload[3][0],s->last_payload[3][1],
                   s->last_payload[3][2],s->period_min,s->period_max);
            for (unsigned i=0;i<4;++i) previous[i]=s->command_frames[i];
        }
        vTaskDelay(1);
    }
}
