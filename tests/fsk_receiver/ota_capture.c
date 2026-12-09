#include "ota_capture.h"
#include "fsk_decode.h"
#include <inttypes.h>
#include <stdio.h>
#include "driver/gpio.h"
#include "driver/pulse_cnt.h"
#include "driver/rmt_rx.h"
#include "esp_attr.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#define CAPTURE_GPIO 44
#define UNUSED_CONTROLLER_TX_GPIO 43
#define RING_SIZE 8192U
#define DMA_SYMBOLS 3072U
#define CAPTURE_HZ 80000000U
#define HIST_BASE 2630U
#define HIST_BINS 81U
static DMA_ATTR rmt_symbol_word_t dma_symbols[DMA_SYMBOLS] __attribute__((aligned(64)));
static rmt_symbol_word_t captures[RING_SIZE];
static uint32_t producer, consumer, lost, restarts;
static bool rx_ended;
static rmt_channel_handle_t rx_channel;
static const rmt_receive_config_t receive_config = {
    .signal_range_min_ns = 0, .signal_range_max_ns = 100000, .flags.en_partial_rx = true,
};
static pcnt_unit_handle_t pulse_counter;
static FskDecoder decoder;
static portMUX_TYPE snapshot_lock = portMUX_INITIALIZER_UNLOCKED;
typedef struct {
    uint32_t ms, edges, pulses, outside, shortest, longest, ring, restarts;
    uint32_t frames, missing, duplicates, crc8, crc16, format, framing, bad;
    uint32_t commands[4], hist[HIST_BINS];
} Snapshot;
static Snapshot published;

static bool IRAM_ATTR capture_block(rmt_channel_handle_t channel,
                                   const rmt_rx_done_event_data_t *event, void *context)
{
    (void)channel;
    (void)context;
    uint32_t head = __atomic_load_n(&producer, __ATOMIC_RELAXED);
    uint32_t tail = __atomic_load_n(&consumer, __ATOMIC_ACQUIRE);
    uint32_t n = event->num_symbols;
    if (n > RING_SIZE - (head - tail)) {
        __atomic_fetch_add(&lost, n, __ATOMIC_RELAXED);
        // A zero symbol marks a discontinuity in the decoder's input stream.
        if (head - tail < RING_SIZE) captures[head++ & (RING_SIZE - 1U)].val = 0;
    } else {
        for (uint32_t i = 0; i < n; ++i) {
            captures[head++ & (RING_SIZE - 1U)].val = event->received_symbols[i].val;
        }
    }
    __atomic_store_n(&producer, head, __ATOMIC_RELEASE);
    if (event->flags.is_last) __atomic_store_n(&rx_ended, true, __ATOMIC_RELEASE);
    return false;
}

typedef struct {
    uint32_t stamp, previous_rise;
    bool have_rise, saw_low;
} Waveform;

static void capture_run(Snapshot *accum, Waveform *wave, uint32_t duration, bool high)
{
    if (!duration) return;
    if (high && wave->saw_low) {
        uint32_t stamp = wave->stamp;
        if (wave->have_rise) {
            uint32_t period = stamp - wave->previous_rise;
            if (!accum->shortest || period < accum->shortest) accum->shortest = period;
            if (period > accum->longest) accum->longest = period;
            if (period >= HIST_BASE && period < HIST_BASE + HIST_BINS) ++accum->hist[period - HIST_BASE];
            else ++accum->outside;
        }
        wave->previous_rise = stamp;
        wave->have_rise = true;
        FskDecoder_Edge(&decoder, stamp);
    }
    wave->saw_low = !high;
    wave->stamp += duration;
}

static void restart_waveform(Waveform *wave)
{
    FskStats stats = decoder.stats;
    FskDecoder_Init(&decoder, CAPTURE_HZ);
    decoder.stats = stats;
    *wave = (Waveform){0};
}

static void measure(void *arg)
{
    (void)arg;
    Snapshot accum = {0};
    Waveform wave = {0};
    int64_t next = esp_timer_get_time();
    for (;;) {
        const bool ended = __atomic_load_n(&rx_ended, __ATOMIC_ACQUIRE);
        uint32_t tail = __atomic_load_n(&consumer, __ATOMIC_RELAXED);
        const uint32_t head = __atomic_load_n(&producer, __ATOMIC_ACQUIRE);
        while (tail != head) {
            rmt_symbol_word_t symbol = captures[tail & (RING_SIZE - 1U)];
            if (!symbol.val) {
                restart_waveform(&wave);
            } else {
                capture_run(&accum, &wave, symbol.duration0, symbol.level0);
                capture_run(&accum, &wave, symbol.duration1, symbol.level1);
            }
            ++tail;
        }
        __atomic_store_n(&consumer, tail, __ATOMIC_RELEASE);
        if (ended) {
            restart_waveform(&wave);
            __atomic_store_n(&rx_ended, false, __ATOMIC_RELEASE);
            ESP_ERROR_CHECK(rmt_receive(rx_channel, dma_symbols, sizeof(dma_symbols), &receive_config));
            ++restarts;
        }
        int64_t now = esp_timer_get_time();
        if (now >= next) {
            next = now + 1000000;
            const FskStats *s = &decoder.stats;
            accum.ms = (uint32_t)(now / 1000);
            accum.edges = s->edges;
            int pulses;
            ESP_ERROR_CHECK(pcnt_unit_get_count(pulse_counter, &pulses));
            accum.pulses = (uint32_t)pulses;
            accum.ring = __atomic_load_n(&lost, __ATOMIC_RELAXED);
            accum.restarts = restarts;
            accum.frames = s->frames;
            accum.missing = s->sequence_missing;
            accum.duplicates = s->duplicates;
            accum.crc8 = s->crc8_errors;
            accum.crc16 = s->crc16_errors;
            accum.format = s->format_errors;
            accum.framing = s->framing_errors;
            accum.bad = s->period_errors;
            for (unsigned i = 0; i < 4; ++i) accum.commands[i] = s->command_frames[i];
            portENTER_CRITICAL(&snapshot_lock);
            published = accum;
            portEXIT_CRITICAL(&snapshot_lock);
        }
        vTaskDelay(1);
    }
}

bool FskOta_Start(void)
{
    rmt_rx_channel_config_t rmt_cfg = {.gpio_num = CAPTURE_GPIO, .clk_src = RMT_CLK_SRC_APB,
        .resolution_hz = CAPTURE_HZ, .mem_block_symbols = DMA_SYMBOLS, .flags.with_dma = true};
    const rmt_rx_event_callbacks_t callbacks = {.on_recv_done = capture_block};
    ESP_ERROR_CHECK(gpio_reset_pin(UNUSED_CONTROLLER_TX_GPIO));
    ESP_ERROR_CHECK(gpio_set_direction(UNUSED_CONTROLLER_TX_GPIO, GPIO_MODE_INPUT));
    ESP_ERROR_CHECK(gpio_set_pull_mode(UNUSED_CONTROLLER_TX_GPIO, GPIO_FLOATING));
    ESP_ERROR_CHECK(gpio_reset_pin(CAPTURE_GPIO));
    ESP_ERROR_CHECK(gpio_set_direction(CAPTURE_GPIO, GPIO_MODE_INPUT));
    pcnt_unit_config_t pcfg = {.high_limit = 30000, .low_limit = -30000, .flags.accum_count = 1};
    pcnt_chan_config_t pchan = {.edge_gpio_num = CAPTURE_GPIO, .level_gpio_num = -1};
    pcnt_channel_handle_t pc;
    ESP_ERROR_CHECK(pcnt_new_unit(&pcfg, &pulse_counter));
    ESP_ERROR_CHECK(pcnt_new_channel(pulse_counter, &pchan, &pc));
    ESP_ERROR_CHECK(pcnt_channel_set_edge_action(pc, PCNT_CHANNEL_EDGE_ACTION_INCREASE, PCNT_CHANNEL_EDGE_ACTION_HOLD));
    ESP_ERROR_CHECK(pcnt_unit_add_watch_point(pulse_counter, pcfg.high_limit));
    ESP_ERROR_CHECK(pcnt_unit_add_watch_point(pulse_counter, pcfg.low_limit));
    ESP_ERROR_CHECK(pcnt_unit_enable(pulse_counter));
    ESP_ERROR_CHECK(pcnt_unit_clear_count(pulse_counter));
    ESP_ERROR_CHECK(pcnt_unit_start(pulse_counter));
    FskDecoder_Init(&decoder, CAPTURE_HZ);
    ESP_ERROR_CHECK(rmt_new_rx_channel(&rmt_cfg, &rx_channel));
    ESP_ERROR_CHECK(rmt_rx_register_event_callbacks(rx_channel, &callbacks, NULL));
    ESP_ERROR_CHECK(rmt_enable(rx_channel));
    ESP_ERROR_CHECK(rmt_receive(rx_channel, dma_symbols, sizeof(dma_symbols), &receive_config));
    return xTaskCreate(measure, "fsk_capture", 4096, NULL, 5, NULL) == pdPASS;
}

int FskOta_Format(char *json, size_t capacity)
{
    Snapshot s;
    portENTER_CRITICAL(&snapshot_lock);
    s = published;
    portEXIT_CRITICAL(&snapshot_lock);
    int n = snprintf(json, capacity, "{\"v\":1,\"fsk\":{\"ms\":%lu,\"hz\":%lu,\"edges\":%lu,\"pulses\":%lu,\"frames\":%lu,"
        "\"outside\":%lu,\"min\":%lu,\"max\":%lu,\"ring\":%lu,\"restarts\":%lu,\"missing\":%lu,\"dups\":%lu,"
        "\"crc8\":%lu,\"crc16\":%lu,\"format\":%lu,\"framing\":%lu,\"bad\":%lu,\"cmd\":[%lu,%lu,%lu,%lu],"
        "\"base\":%u,\"hist\":[", (unsigned long)s.ms, (unsigned long)CAPTURE_HZ, (unsigned long)s.edges,
        (unsigned long)s.pulses, (unsigned long)s.frames, (unsigned long)s.outside, (unsigned long)s.shortest, (unsigned long)s.longest,
        (unsigned long)s.ring, (unsigned long)s.restarts, (unsigned long)s.missing, (unsigned long)s.duplicates, (unsigned long)s.crc8,
        (unsigned long)s.crc16, (unsigned long)s.format, (unsigned long)s.framing, (unsigned long)s.bad,
        (unsigned long)s.commands[0], (unsigned long)s.commands[1], (unsigned long)s.commands[2],
        (unsigned long)s.commands[3], HIST_BASE);
    if (n < 0 || (size_t)n >= capacity) return -1;
    size_t len = (size_t)n;
    for (unsigned i = 0; i < HIST_BINS; ++i) {
        n = snprintf(json + len, capacity - len, "%s%lu", i ? "," : "", (unsigned long)s.hist[i]);
        if (n < 0 || (size_t)n >= capacity - len) return -1;
        len += (size_t)n;
    }
    n = snprintf(json + len, capacity - len, "]}}");
    return n < 0 || (size_t)n >= capacity - len ? -1 : (int)len + n;
}
