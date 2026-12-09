#include <stdbool.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdatomic.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "esp_app_desc.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_random.h"
#include "esp_task_wdt.h"
#include "esp_wifi.h"
#include "esp_wifi_default.h"
#include "psa/crypto.h"
#include "nvs_flash.h"
#include "nvs.h"
#include "driver/rmt_encoder.h"
#include "driver/rmt_tx.h"
#include "driver/uart.h"
#include "driver/gpio.h"
#include "lwip/inet.h"
#include "lwip/sockets.h"

#include "robot_protocol.h"
#include "board_pins.h"
#include "referee/match_config.h"
#include "wifi_feedback.h"
#include "fault_led.h"
#include "l431_link.h"
#include "referee/referee_match.h"
#include "referee/app_referee_can.h"
#include "referee/battery_client.h"
#include "referee/power_client.h"
#include "referee/comm_selftest.h"
#include "controller_motion.h"
#include "xbox_ble.h"
#include "ota/robot_ota.h"
#if CONFIG_ROBOT_OTA_ENABLE
#include <stdio.h>
#include "esp_timer.h"
#include "ota/vehicle_diag.h"
static atomic_uint s_diag_uart_tx, s_diag_uart_errors, s_diag_server_rx, s_diag_server_last;
atomic_bool vehicle_diag_active;
#endif

/* Keep older generated sdkconfig files buildable while configuration is regenerated. */
#ifndef CONFIG_ROBOT_GAME2_WIFI_SSID
#define CONFIG_ROBOT_GAME2_WIFI_SSID "GAME_2"
#endif
#ifndef CONFIG_ROBOT_TEST_MODE
#define CONFIG_ROBOT_TEST_MODE 0
#endif
#ifndef CONFIG_ROBOT_CHECKIN_WIFI_SSID
#define CONFIG_ROBOT_CHECKIN_WIFI_SSID "evil rats crazily squeak"
#endif
static volatile uint8_t s_wifi_profile = 0U;
static atomic_int s_wifi_requested = -1;
static volatile bool s_wifi_switching;
static volatile bool s_wifi_connection_pending;
static volatile bool s_wifi_profile_unconfigured;
static volatile uint8_t s_wifi_previous_profile;
static volatile TickType_t s_wifi_retry_due;
static volatile TickType_t s_wifi_retry_deadline;
static volatile bool s_wifi_stable;
static volatile bool s_local_match_active;
static esp_netif_t *s_wifi_netif;
static volatile bool s_wifi_selecting;
static volatile uint8_t s_wifi_select_down_mod;
static volatile uint8_t s_status_rgb_profile;
static volatile bool s_comm_test_active, s_comm_test_flash;
static volatile uint8_t s_comm_test_result,s_comm_test_seen,s_comm_test_missing;
static volatile uint32_t s_comm_test_runs;
static const char *server_ip_current(void)
{
    return s_wifi_profile == 2U ? CONFIG_ROBOT_CHECKIN_SERVER_IP : CONFIG_ROBOT_SERVER_IP;
}

#define WIFI_CONNECTED_BIT BIT0
#define WIFI_STARTED_BIT BIT1
#define WIFI_STOPPED_BIT BIT2
#define WIFI_DISCONNECTED_BIT BIT3
#define WIFI_GOT_IP_BIT BIT4
#define STATUS_PERIOD_MS 100U
#define EVENT_QUEUE_LENGTH 16U
#define DOWNLINK_BUFFER_SIZE 64U
#define COMPLETED_DOWNLINK_CAPACITY 32U
#define RELIABLE_EVENT_CAPACITY 4U
#define RELIABLE_RETRY_MS 100U
#define RELIABLE_RETRY_BACKOFF_MS 1000U
#define DEVICE_ANNOUNCE_PERIOD_MS 2000U

/* UART0 is the controller-facing port; referee slaves use TWAI CAN. */
#define CONTROLLER_UART_TX_GPIO 43
#define CONTROLLER_UART_RX_GPIO 44
#define UART_RX_BUFFER_SIZE 512
#define STATUS_RGB_GPIO 48
#define STATUS_RGB_BRIGHTNESS 32U

static const char *TAG = "robot_net";
static void board_button_init(void)
{
    const gpio_config_t config = {
        .pin_bit_mask = 1ULL << BOARD_BUTTON_GPIO,
        .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_DISABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE, /* 原理图已有R4外部下拉。 */
        .intr_type = GPIO_INTR_DISABLE,
    };
    esp_err_t err = gpio_config(&config);
    if (err != ESP_OK)
        ESP_LOGE(TAG, "Reserved button GPIO%d init failed: %s", BOARD_BUTTON_GPIO, esp_err_to_name(err));
}
static SemaphoreHandle_t s_status_rgb_mutex;
static SemaphoreHandle_t s_referee_mutex;
static rmt_channel_handle_t s_status_rgb_channel;
static rmt_encoder_handle_t s_status_rgb_encoder;
static bool s_status_rgb_ready;
static bool s_fault_led_active;
static uint8_t s_status_rgb_data[3];
#if !CONFIG_ROBOT_OTA_BENCH_UART
static uint16_t read_u16le(const uint8_t *data);
static int8_t xbox_axis_to_i8(uint16_t value);
#endif

static const uint8_t s_status_rgb_profile_colors[3][3] = {
    {0U, 0U, STATUS_RGB_BRIGHTNESS},
    {STATUS_RGB_BRIGHTNESS, STATUS_RGB_BRIGHTNESS, 0U},
    {0U, STATUS_RGB_BRIGHTNESS, STATUS_RGB_BRIGHTNESS}, /* purple, GRB order */
};

static void status_rgb_init(void)
{
    const rmt_tx_channel_config_t channel_config = {
        .gpio_num = STATUS_RGB_GPIO,
        .clk_src = RMT_CLK_SRC_DEFAULT,
        .resolution_hz = 10000000U,
        .mem_block_symbols = 64U,
        .trans_queue_depth = 1U,
    };
    const rmt_bytes_encoder_config_t encoder_config = {
        .bit0 = {.duration0 = 3U, .level0 = 1U, .duration1 = 9U, .level1 = 0U},
        .bit1 = {.duration0 = 6U, .level0 = 1U, .duration1 = 6U, .level1 = 0U},
        .flags = {.msb_first = 1U},
    };
    esp_err_t error = rmt_new_tx_channel(&channel_config, &s_status_rgb_channel);
    if (error == ESP_OK) error = rmt_new_bytes_encoder(&encoder_config, &s_status_rgb_encoder);
    if (error == ESP_OK) error = rmt_enable(s_status_rgb_channel);
    s_status_rgb_ready = error == ESP_OK;
    if (error != ESP_OK) ESP_LOGE(TAG, "Status LED unavailable: %s; business continues", esp_err_to_name(error));
}

static void status_rgb_set_profile(uint8_t profile)
{
    if (profile > 2U) return;
    if (!s_status_rgb_ready) return;

    /* The onboard LED accepts GRB bytes. Keep the level deliberately modest. */
    s_status_rgb_profile = profile;
    if (s_fault_led_active) return;
    xSemaphoreTake(s_status_rgb_mutex, portMAX_DELAY);
    esp_err_t error = rmt_tx_wait_all_done(s_status_rgb_channel, 0);
    if (error != ESP_OK) { xSemaphoreGive(s_status_rgb_mutex); return; }
    memcpy(s_status_rgb_data, s_status_rgb_profile_colors[profile], sizeof(s_status_rgb_data));
    if(s_comm_test_active || s_comm_test_flash)memset(s_status_rgb_data,0,sizeof(s_status_rgb_data));
    const rmt_transmit_config_t tx_config = {.loop_count = 0};
    if (error == ESP_OK) error = rmt_transmit(s_status_rgb_channel, s_status_rgb_encoder,
                                 s_status_rgb_data, sizeof(s_status_rgb_data), &tx_config);
    if (error != ESP_OK) ESP_LOGE(TAG, "LED TX: %s", esp_err_to_name(error));
    xSemaphoreGive(s_status_rgb_mutex);
}

static bool status_rgb_set_on(bool on)
{
    if (!s_status_rgb_ready) return false;
    xSemaphoreTake(s_status_rgb_mutex, portMAX_DELAY);
    esp_err_t error = rmt_tx_wait_all_done(s_status_rgb_channel, 0);
    if (error != ESP_OK) { xSemaphoreGive(s_status_rgb_mutex); return false; }
    const uint8_t profile = s_wifi_selecting ? s_wifi_select_down_mod : s_status_rgb_profile;
    if (s_fault_led_active) {
        s_status_rgb_data[0] = s_status_rgb_data[2] = 0;
        s_status_rgb_data[1] = on ? STATUS_RGB_BRIGHTNESS : 0U;
    } else if (on) memcpy(s_status_rgb_data, s_status_rgb_profile_colors[profile],
                   sizeof(s_status_rgb_data));
    else memset(s_status_rgb_data, 0, sizeof(s_status_rgb_data));
    if(!s_fault_led_active && s_comm_test_active){
        memset(s_status_rgb_data,0,sizeof(s_status_rgb_data));
    } else if(!s_fault_led_active && s_comm_test_flash){
        memset(s_status_rgb_data,0,sizeof(s_status_rgb_data));
        if(on)s_status_rgb_data[1]=STATUS_RGB_BRIGHTNESS; /* GRB红色 */
    }
    const rmt_transmit_config_t tx_config = {.loop_count = 0};
    if (error == ESP_OK) error = rmt_transmit(s_status_rgb_channel, s_status_rgb_encoder,
                                 s_status_rgb_data, sizeof(s_status_rgb_data), &tx_config);
    if (error != ESP_OK) ESP_LOGE(TAG, "LED TX: %s", esp_err_to_name(error));
    xSemaphoreGive(s_status_rgb_mutex);
    return error == ESP_OK;
}

static void status_rgb_task(void *arg)
{
    bool previous_on = true;
    bool previous_blinking = false;
    bool previous_test_flash=false;
    bool previous_test_active=false;
    TickType_t next_toggle = xTaskGetTickCount();
    (void)arg;
    if (s_fault_led_active) {
        TickType_t phase_start = next_toggle;
        bool was_red = false;
        while (true) {
            const TickType_t elapsed = xTaskGetTickCount() - phase_start;
            const TickType_t cycle = pdMS_TO_TICKS(4000U);
            phase_start += (elapsed / cycle) * cycle;
            const bool red = fault_led_red((uint32_t)((elapsed % cycle) * portTICK_PERIOD_MS));
            if (red != was_red && status_rgb_set_on(red)) was_red = red;
            vTaskDelayUntil(&next_toggle, pdMS_TO_TICKS(50U));
        }
    }
    while (true) {
        const bool test_flash=s_comm_test_flash;
        const bool test_active=s_comm_test_active;
        const bool blinking = test_flash || wifi_feedback_blinking(s_wifi_stable,
            s_wifi_selecting, s_wifi_switching, s_wifi_connection_pending);
        const TickType_t now = xTaskGetTickCount();
        bool on = previous_on;
        if (test_active) {
            on = false;
        } else if (!blinking) {
            on = true;
            next_toggle = now + pdMS_TO_TICKS(test_flash ? 100U : 250U);
        } else if (!previous_blinking || test_flash != previous_test_flash || previous_test_active) {
            on = false;
            next_toggle = now + pdMS_TO_TICKS(test_flash ? 100U : 250U);
        } else if ((int32_t)(now - next_toggle) >= 0) {
            on = !on;
            next_toggle = now + pdMS_TO_TICKS(test_flash ? 100U : 250U);
        }
        if (on != previous_on || blinking != previous_blinking || test_flash!=previous_test_flash || test_active!=previous_test_active) {
            status_rgb_set_on(on);
            previous_on = on;
            previous_blinking = blinking;
            previous_test_flash=test_flash;
            previous_test_active=test_active;
        }
        vTaskDelay(pdMS_TO_TICKS(50U));
    }
}
static EventGroupHandle_t s_events;
static SemaphoreHandle_t s_status_mutex;
static QueueHandle_t s_event_queue;
static QueueHandle_t s_downlink_queue;
static QueueHandle_t s_persist_request, s_persist_ack;
static atomic_bool s_clear_revive_pending;
static SemaphoreHandle_t s_reliable_mutex;
static SemaphoreHandle_t s_completed_mutex;
static SemaphoreHandle_t s_identity_mutex;
static volatile uint8_t s_motion;
static l431_threshold_t s_threshold_state[4];
static TickType_t s_threshold_tick[4];
static bool s_threshold_seen[4];
static volatile bool s_referee_ready;
static volatile bool s_power_online;
/* Death and explicit GAME_END zero control. Preparation and CAN link loss do
 * not gate input or network registration. Keep death across node disconnects. */
static volatile bool s_controller_death_blocked;
static volatile bool s_controller_match_ended;
static uint32_t s_overheat_damage;
static uint8_t s_outputs_pending, s_outputs_result, s_outputs_actual;
static uint8_t s_power_config_pending, s_power_config_failed, s_power_emergency_actual;
/* Server power commands request actual L431 MOS outputs through CAN. */

/* A physical ESP32 is anonymous until the server assigns a robot ID to its
 * factory Wi-Fi MAC.  This prevents two newly flashed boards from both
 * claiming robot 1 on the same test network. */
static uint8_t s_robot_id;
static uint8_t s_device_mac[6];
static volatile uint32_t s_event_queue_drops;
static volatile uint32_t s_udp_send_failures;
/* Set after an NVS assignment commit so the server's current device table is
 * refreshed immediately instead of waiting for the next 2 s heartbeat. */
static volatile bool s_device_announce_pending = true;

static uint8_t robot_id_snapshot(void)
{
    uint8_t robot_id;
    xSemaphoreTake(s_identity_mutex, portMAX_DELAY);
    robot_id = s_robot_id;
    xSemaphoreGive(s_identity_mutex);
    return robot_id;
}

typedef struct {
    l431_event_t event;
    uint8_t sequence;
    robot_frame_type_t frame_type;
} referee_persist_t;

typedef struct {
    uint16_t hp;
    uint16_t heat;
    uint16_t power;
    bool alive;
    bool shoot_enabled;
    bool power_on;
    uint8_t device_online_mask;
} robot_state_t;

typedef struct {
    robot_frame_type_t frame_type;
    uint16_t hp;
} pending_event_t;



typedef struct {
    uint8_t frame_type;
    uint8_t referee_command;
    uint16_t hp;
    uint8_t node, profile;
    uint32_t threshold;
    uint32_t transaction_id;
    struct sockaddr_in peer;
} downlink_command_t;

typedef struct __attribute__((packed)) {
    uint8_t frame_type;
    uint8_t robot_id;
    /* 0xFF means a locally generated test event.  Real referee events retain
     * their UART sequence so a retransmission cannot create another UDP
     * transaction. */
    uint8_t l431_sequence;
    uint32_t transaction_id;
} persisted_reliable_event_t;

typedef struct {
    persisted_reliable_event_t persisted;
    uint8_t attempts;
    TickType_t next_send_tick;
} reliable_event_t;

static reliable_event_t s_reliable_events[RELIABLE_EVENT_CAPACITY];

typedef struct __attribute__((packed)) {
    uint8_t frame_type;
    uint32_t transaction_id;
    uint8_t result;
} completed_downlink_t;

static completed_downlink_t s_completed_downlinks[COMPLETED_DOWNLINK_CAPACITY];
static uint8_t s_completed_downlink_next;

static bool queue_event(robot_frame_type_t frame_type, uint16_t hp);
static void referee_on_threshold(const l431_threshold_t *state, void *context)
{
    (void)context;
    xSemaphoreTake(s_status_mutex, portMAX_DELAY);
    s_threshold_state[state->node - 1U] = *state;
    s_threshold_tick[state->node - 1U] = xTaskGetTickCount();
    s_threshold_seen[state->node - 1U] = true;
    xSemaphoreGive(s_status_mutex);
}
static bool persist_reliable_events(void);
static bool enqueue_reliable_event(robot_frame_type_t frame_type, uint8_t l431_sequence);
static bool find_completed_downlink(uint8_t frame_type, uint32_t transaction_id,
                                    uint8_t *result);
static void remember_completed_downlink(uint8_t frame_type, uint32_t transaction_id,
                                        uint8_t result);
static void send_server_ack(int sock, const struct sockaddr_in *peer,
                            uint8_t acked_type, uint32_t transaction_id,
                            uint8_t result);

static void clear_revive_requests(void)
{
    xSemaphoreTake(s_reliable_mutex, portMAX_DELAY);
    bool changed = false;
    for (uint8_t i = 0; i < RELIABLE_EVENT_CAPACITY; ++i) {
        if (s_reliable_events[i].persisted.frame_type == ROBOT_FRAME_REVIVE_REQUEST) {
            memset(&s_reliable_events[i], 0, sizeof(s_reliable_events[i]));
            changed = true;
        }
    }
    if (changed) (void)persist_reliable_events();
    xSemaphoreGive(s_reliable_mutex);
}

/* No peripheral sample at boot. Network registration/reporting still runs;
 * DEVICE_HEALTH describes availability separately from the cached values. */
static robot_state_t s_state;


static void referee_on_status(const l431_status_t *status, void *context)
{
    (void)context;
    xSemaphoreTake(s_status_mutex, portMAX_DELAY);
    s_state.hp = status->hp;
    s_state.heat = status->heat;
    s_state.power = status->power;
    s_state.alive = status->alive;
    s_state.shoot_enabled = status->shoot_enabled;
    s_state.power_on = status->power_on;
    s_state.device_online_mask = status->device_online_mask;
    xSemaphoreGive(s_status_mutex);
    if (status->alive) s_controller_death_blocked = false;
    else if (s_local_match_active) s_controller_death_blocked = true;
    if (status->alive) atomic_store(&s_clear_revive_pending, true);
    s_referee_ready = true;

}

static void referee_on_event(l431_event_t event, uint8_t sequence, void *context)
{
    robot_frame_type_t reliable = 0;
    (void)context;
    switch (event) {
    /* Persist before acknowledging the native match queue.  This prevents an ESP32 reset in
     * the local-to-UDP handoff window from losing a death/revive event. */
    case L431_EVENT_DEATH:
        /* 事件可能在START后补发；控制权限只跟随当前本地状态。 */
        reliable = ROBOT_FRAME_DEATH;
        break;
    case L431_EVENT_REVIVE:
        reliable = ROBOT_FRAME_REVIVE;
        break;
    case L431_EVENT_REVIVE_REQUEST:
        reliable = ROBOT_FRAME_REVIVE_REQUEST;
        break;
    case L431_EVENT_HIT:
        if (robot_id_snapshot() != 0U) (void)robot_network_publish_hit(0);
        break;
    case L431_EVENT_ATTACK:
        if (robot_id_snapshot() != 0U) (void)robot_network_publish_attack();
        break;
    case L431_EVENT_COMBAT_END:
        if (robot_id_snapshot() != 0U) (void)robot_network_publish_combat_end();
        break;
    case L431_EVENT_SHOOT_ENABLED:
        if (robot_id_snapshot() != 0U) (void)robot_network_publish_shoot_enabled();
        break;
    case L431_EVENT_SHOOT_DISABLED:
        if (robot_id_snapshot() != 0U) (void)robot_network_publish_shoot_disabled();
        break;
    default: break;
    }
    if (reliable) {
        const referee_persist_t work = {event, sequence, reliable};
        xQueueOverwrite(s_persist_request, &work);
    }
}

static bool watch_current_task(void)
{
    const esp_err_t error = esp_task_wdt_add(NULL);
    if (error != ESP_OK)
        ESP_LOGE(TAG, "Task watchdog subscription failed: %s", esp_err_to_name(error));
    return error == ESP_OK;
}

static void referee_can_task(void *arg)
{
    int gun_profile = -1;
    (void)arg;
    const bool watched = watch_current_task();
    while (true) {
        const uint32_t now = (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);
        xSemaphoreTake(s_referee_mutex, portMAX_DELAY);
        referee_persist_t ack;
        if (xQueueReceive(s_persist_ack, &ack, 0) == pdPASS)
            RefereeMatch_AckEvent(ack.event, ack.sequence);
        CommSelftest_Button(now,
            gpio_get_level(BOARD_BUTTON_GPIO)==BOARD_BUTTON_ACTIVE_LEVEL);
        if(comm_selftest.active && !s_comm_test_active){
            s_comm_test_active=true;RefereeMatch_SetPaused(1,now);
            ESP_LOGI(TAG,"Communication self-test started: 3 seconds");
        }
        const uint8_t profile=s_wifi_profile;
        if(gun_profile!=profile){
            APP_RefereeCan_RequestGunNetworkProfile(profile);
            gun_profile=profile;
        }
        APP_RefereeCan_SetMotion(s_motion);
        APP_RefereeCan_Task(now);
        CommSelftest_Tick(now);
        if(!comm_selftest.active && s_comm_test_active){
            RefereeMatch_SetPaused(0,now);s_comm_test_active=false;
            ESP_LOGI(TAG,"Communication self-test result=%u seen=0x%02X missing=0x%02X",
                comm_selftest.result,comm_selftest.seen,comm_selftest.missing);
        }
        s_comm_test_flash=CommSelftest_RedFlash(now);
        s_comm_test_result=comm_selftest.result;s_comm_test_seen=comm_selftest.seen;
        s_comm_test_missing=comm_selftest.missing;s_comm_test_runs=comm_selftest.runs;
        RefereeMatch_Task(now);
        s_controller_death_blocked = !RefereeMatch_IsAlive();
        s_overheat_damage = referee_match_diagnostics.overheat_damage;
        s_outputs_pending = power_client.outputs_pending;
        s_outputs_result = power_client.outputs_result;
        s_outputs_actual = (power_client.status[0] >> 2U) & 3U;
        s_power_config_pending = power_client.config_pending_mask;
        s_power_config_failed = power_client.config_failed_mask;
        s_power_emergency_actual = power_client.status[6];
        const bool power_online = PowerClient_Online(now);
        if (power_online != s_power_online) {
            s_power_online = power_online;
            if (robot_id_snapshot() != 0U)
                (void)queue_event(power_online ? ROBOT_FRAME_REFEREE_LINK_UP : ROBOT_FRAME_REFEREE_LINK_DOWN, 0U);
        }
        xSemaphoreGive(s_referee_mutex);
        RobotOta_TaskProgress(OTA_TASK_CAN);
        if (watched) (void)esp_task_wdt_reset();
        vTaskDelay(1);
    }
}

void robot_network_on_server_datagram(
    const uint8_t *data, size_t length)
{
    if (length == 10U && data[0] == 0x54U && data[1] == 0x52U &&
        data[2] == ROBOT_PROTOCOL_VERSION && data[3] == ROBOT_FRAME_ACK) {
        const robot_ack_v2_frame_t *ack = (const void *)data;
        if (ack->result != 0U) return;
        xSemaphoreTake(s_reliable_mutex, portMAX_DELAY);
        for (uint8_t index = 0; index < RELIABLE_EVENT_CAPACITY; ++index) {
            reliable_event_t *event = &s_reliable_events[index];
            if (event->persisted.frame_type == ack->acked_frame_type &&
                event->persisted.transaction_id == ack->transaction_id) {
                if (ack->acked_frame_type == ROBOT_FRAME_REVIVE_REQUEST) break;
                memset(event, 0, sizeof(*event));
                nvs_handle_t handle;
                if (nvs_open("robot", NVS_READWRITE, &handle) == ESP_OK) {
                    (void)nvs_set_blob(handle, "pending", s_reliable_events,
                                       sizeof(s_reliable_events));
                    (void)nvs_commit(handle);
                    nvs_close(handle);
                }
                break;
            }
        }
        xSemaphoreGive(s_reliable_mutex);
    }
}

void robot_network_set_status(uint16_t hp, bool alive, bool shoot_enabled)
{
    xSemaphoreTake(s_status_mutex, portMAX_DELAY);
    s_state.hp = hp;
    s_state.alive = alive;
    s_state.shoot_enabled = shoot_enabled;
    xSemaphoreGive(s_status_mutex);
}

static bool queue_event(robot_frame_type_t frame_type, uint16_t hp)
{
    pending_event_t event = {
        .frame_type = frame_type,
        .hp = hp,
    };
    if (xQueueSend(s_event_queue, &event, 0) == pdPASS) return true;
    const uint32_t drops = ++s_event_queue_drops;
    if (drops == 1U || (drops % 16U) == 0U)
        ESP_LOGW(TAG, "Event queue full; %" PRIu32 " frames dropped", drops);
    return false;
}

static bool persist_reliable_events(void)
{
    nvs_handle_t handle;
    if (nvs_open("robot", NVS_READWRITE, &handle) != ESP_OK) return false;
    esp_err_t error = nvs_set_blob(handle, "pending", s_reliable_events,
                                   sizeof(s_reliable_events));
    if (error == ESP_OK) error = nvs_commit(handle);
    nvs_close(handle);
    return error == ESP_OK;
}

static bool enqueue_reliable_event(robot_frame_type_t frame_type, uint8_t l431_sequence)
{
    bool queued = false;
    const uint8_t robot_id = robot_id_snapshot();
    if (robot_id == 0U) return false;
    xSemaphoreTake(s_reliable_mutex, portMAX_DELAY);
    for (uint8_t index = 0; index < RELIABLE_EVENT_CAPACITY; ++index) {
        reliable_event_t *event = &s_reliable_events[index];
        if (l431_sequence != 0xFFU &&
            event->persisted.frame_type == (uint8_t)frame_type &&
            event->persisted.l431_sequence == l431_sequence) {
            xSemaphoreGive(s_reliable_mutex);
            return true;
        }
    }
    for (uint8_t index = 0; index < RELIABLE_EVENT_CAPACITY; ++index) {
        reliable_event_t *event = &s_reliable_events[index];
        if (event->persisted.frame_type == 0U) {
            event->persisted.frame_type = (uint8_t)frame_type;
            event->persisted.robot_id = robot_id;
            event->persisted.l431_sequence = l431_sequence;
            event->persisted.transaction_id = esp_random();
            if (event->persisted.transaction_id == 0U)
                event->persisted.transaction_id = 1U;
            event->next_send_tick = 0;
            queued = persist_reliable_events();
            if (!queued) memset(event, 0, sizeof(*event));
            break;
        }
    }
    xSemaphoreGive(s_reliable_mutex);
    return queued;
}

bool robot_network_publish_death(void)
{
    return queue_event(ROBOT_FRAME_DEATH, 0);
}

bool robot_network_publish_revive(void)
{
    return queue_event(ROBOT_FRAME_REVIVE, 0);
}

bool robot_network_publish_hit(uint16_t hp)
{
    return queue_event(ROBOT_FRAME_HIT, hp);
}

bool robot_network_publish_attack(void)
{
    return queue_event(ROBOT_FRAME_ATTACK, 0);
}

bool robot_network_publish_combat_end(void)
{
    return queue_event(ROBOT_FRAME_COMBAT_END, 0);
}

bool robot_network_publish_shoot_enabled(void)
{
    return queue_event(ROBOT_FRAME_SHOOT_ENABLED, 0);
}

bool robot_network_publish_shoot_disabled(void)
{
    return queue_event(ROBOT_FRAME_SHOOT_DISABLED, 0);
}

#if CONFIG_ROBOT_TEST_MODE
static void robot_test_task(void *arg)
{
    robot_network_set_status(ROBOT_HP_MAX, true, true);
    while (true) {
        const uint32_t delay_ms = 3000U + (esp_random() % 3001U);
        vTaskDelay(pdMS_TO_TICKS(delay_ms));

        robot_state_t state;
        xSemaphoreTake(s_status_mutex, portMAX_DELAY);
        state = s_state;
        xSemaphoreGive(s_status_mutex);

        if (!state.alive) {
            robot_network_set_status(ROBOT_HP_MAX, true, true);
            (void)robot_network_publish_revive();
            ESP_LOGI(TAG, "TEST: revive, hp=%u", (unsigned int)ROBOT_HP_MAX);
            continue;
        }

        switch (esp_random() % 4U) {
        case 0: { /* Hit: reduce HP, then report the updated value. */
            const uint16_t damage = 5U + (esp_random() % 26U);
            const uint16_t hp = (state.hp > damage) ? state.hp - damage : 0U;
            robot_network_set_status(hp, hp != 0U, state.shoot_enabled);
            if (hp == 0U) {
                (void)robot_network_publish_death();
                ESP_LOGI(TAG, "TEST: death");
            } else {
                (void)robot_network_publish_hit(hp);
                ESP_LOGI(TAG, "TEST: hit, hp=%u", hp);
            }
            break;
        }
        case 1:
            if (state.shoot_enabled) {
                (void)robot_network_publish_attack();
                ESP_LOGI(TAG, "TEST: attack");
            } else {
                robot_network_set_status(state.hp, true, true);
                (void)robot_network_publish_shoot_enabled();
                ESP_LOGI(TAG, "TEST: shoot enabled");
            }
            break;
        case 2:
            robot_network_set_status(state.hp, true, false);
            (void)robot_network_publish_shoot_disabled();
            ESP_LOGI(TAG, "TEST: shoot disabled");
            break;
        default:
            robot_network_set_status(state.hp, true, true);
            (void)robot_network_publish_shoot_enabled();
            ESP_LOGI(TAG, "TEST: shoot enabled");
            break;
        }
    }
}
#endif

static bool send_frame(int sock, const struct sockaddr_in *server,
                       const void *frame, size_t frame_size)
{
    const int sent = sendto(sock, frame, frame_size, 0,
                            (const struct sockaddr *)server, sizeof(*server));
    if (sent == (int)frame_size) return true;
    const uint32_t failures = ++s_udp_send_failures;
    if (failures == 1U || (failures % 16U) == 0U)
        ESP_LOGW(TAG, "UDP send failures=%" PRIu32 " (last %d, expected %u)",
                 failures, sent, (unsigned int)frame_size);
    return false;
}

static bool downlink_targets_this_robot(uint8_t target_robot_id)
{
    return target_robot_id != 0U && target_robot_id == robot_id_snapshot();
}

static uint8_t execute_referee_command(uint8_t command, uint32_t transaction_id,
                                    uint16_t hp, uint8_t node, uint8_t profile,
                                    uint32_t threshold)
{
    (void)transaction_id; /* UDP transaction deduplication stays in the caller. */
    xSemaphoreTake(s_referee_mutex, portMAX_DELAY);
    uint8_t result = RefereeMatch_Command(command, hp, node, profile, threshold,
        (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS));
    if (result == 0U && command == 0xC1U) s_controller_match_ended = false;
    if (result == 0U && command == 0xC2U) s_controller_match_ended = true;
    if (result == 0U && command == 0xC1U) {
        s_local_match_active = true;
        s_controller_death_blocked = false;
        robot_network_set_status(ROBOT_HP_MAX, true, true);
        xSemaphoreTake(s_status_mutex, portMAX_DELAY);
        s_state.heat = 0;
        s_overheat_damage = 0;
        xSemaphoreGive(s_status_mutex);
    }
    if (result == 0U && (command == 0xC1U || command == 0xC2U))
        atomic_store(&s_clear_revive_pending, true);
    xSemaphoreGive(s_referee_mutex);
    return result;
}

static void downlink_command_task(void *arg)
{
    downlink_command_t work;
    int sock = -1;
    uint32_t power_tx = 0;
    uint8_t power_type = 0;
    uint8_t power_sequence = 0;
    bool power_waiting = false;
    struct sockaddr_in power_peer = {0};
    (void)arg;
    while (true) {
        RobotOta_TaskProgress(OTA_TASK_DOWNLINK);
        if (sock < 0) sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
        if (power_waiting) {
            xSemaphoreTake(s_referee_mutex, portMAX_DELAY);
            bool pending = power_client.outputs_pending;
            uint8_t applied = power_client.outputs_result;
            bool replaced = power_sequence != power_client.outputs_sequence;
            xSemaphoreGive(s_referee_mutex);
            if (!pending || replaced) {
                uint8_t final = !replaced && applied == 0U ? 0U : 1U;
                remember_completed_downlink(power_type, power_tx, final);
                send_server_ack(sock, &power_peer, power_type, power_tx, final);
                power_waiting = false;
            }
        }
        if (xQueueReceive(s_downlink_queue, &work, pdMS_TO_TICKS(100U)) != pdPASS) {
            continue;
        }
        uint8_t result;
        if (work.frame_type == 0U) {
            result = execute_referee_command(work.referee_command, work.transaction_id, work.hp, 0U, 0U, 0U);
            continue;
        }
        if (!find_completed_downlink(work.frame_type, work.transaction_id, &result)) {
            if (work.frame_type == ROBOT_FRAME_GAME_START) {
                result = execute_referee_command(0xC1U, work.transaction_id, 0U, 0U, 0U, 0U);
            } else if (work.frame_type == ROBOT_FRAME_FORCE_POWER_OFF ||
                work.frame_type == ROBOT_FRAME_FORCE_POWER_ON) {
                bool superseded = false;
                struct sockaddr_in old_peer;
                uint8_t old_type = 0;
                uint32_t old_tx = 0;
                xSemaphoreTake(s_referee_mutex, portMAX_DELAY);
                if (REFEREE_EMERGENCY_MODE || RefereeMatch_IsPaused() || RefereeMatch_IsWarmingUp()) {
                    result = REFEREE_COMMAND_IGNORED;
                    ESP_LOGW(TAG, "Server power command 0x%02X ignored", work.frame_type);
                } else {
                    if (power_tx != work.transaction_id || power_type != work.frame_type) {
                        if (power_waiting) {
                            superseded = true;
                            old_peer = power_peer;
                            old_type = power_type;
                            old_tx = power_tx;
                        }
                        RefereeMatch_ForcePower(work.frame_type == ROBOT_FRAME_FORCE_POWER_ON);
                        power_tx = work.transaction_id; power_type = work.frame_type;
                        power_peer = work.peer;
                        power_waiting = true;
                        power_sequence = power_client.outputs_sequence;
                    }
                    result = power_client.outputs_pending ? 2U :
                             power_client.outputs_result == 0U ? 0U : 1U;
                }
                xSemaphoreGive(s_referee_mutex);
                if (superseded) {
                    remember_completed_downlink(old_type, old_tx, 1U);
                    send_server_ack(sock, &old_peer, old_type, old_tx, 1U);
                }
            } else {
                result = execute_referee_command(work.referee_command, work.transaction_id, work.hp,
                                               work.node, work.profile, work.threshold);
            }
            if (result != 2U)
                remember_completed_downlink(work.frame_type, work.transaction_id, result);
        }
        if (work.frame_type == ROBOT_FRAME_REVIVE_APPROVE && result == 0U) {
            xSemaphoreTake(s_reliable_mutex, portMAX_DELAY);
            for (uint8_t i = 0; i < RELIABLE_EVENT_CAPACITY; ++i)
                if (s_reliable_events[i].persisted.frame_type == ROBOT_FRAME_REVIVE_REQUEST &&
                    s_reliable_events[i].persisted.transaction_id == work.transaction_id)
                    memset(&s_reliable_events[i], 0, sizeof(s_reliable_events[i]));
            (void)persist_reliable_events();
            xSemaphoreGive(s_reliable_mutex);
        }
        if (result == 0U && work.frame_type == ROBOT_FRAME_GAME_END) {
            s_local_match_active = false;
        }
        if (result == REFEREE_COMMAND_IGNORED)
            ESP_LOGW(TAG, "Emergency: command 0x%02X ignored by mode/START interval", work.frame_type);
        send_server_ack(sock, &work.peer, work.frame_type, work.transaction_id, result);
    }
}

static void dispatch_referee_command(int sock, const struct sockaddr_in *peer,
                                  uint8_t frame_type, uint8_t referee_command,
                                  uint32_t transaction_id, uint16_t hp)
{
    uint8_t result;
    if (find_completed_downlink(frame_type, transaction_id, &result)) {
        send_server_ack(sock, peer, frame_type, transaction_id, result);
        return;
    }
    const downlink_command_t work = {
        .frame_type = frame_type,
        .referee_command = referee_command,
        .hp = hp,
        .transaction_id = transaction_id,
        .peer = *peer,
    };
    if (xQueueSend(s_downlink_queue, &work, 0) != pdPASS) {
        ESP_LOGW(TAG, "Downlink command queue full; frame 0x%02X", frame_type);
        send_server_ack(sock, peer, frame_type, transaction_id, 2U);
    }
}

static void send_server_ack(int sock, const struct sockaddr_in *peer,
                            uint8_t acked_type, uint32_t transaction_id,
                            uint8_t result)
{
    const robot_ack_v2_frame_t ack = {
        .magic = ROBOT_PROTOCOL_MAGIC,
        .version = ROBOT_PROTOCOL_VERSION,
        .frame_type = ROBOT_FRAME_ACK,
        .acked_frame_type = acked_type,
        .transaction_id = transaction_id,
        .result = result,
    };
    send_frame(sock, peer, &ack, sizeof(ack));
}

static void send_current_status(int sock, const struct sockaddr_in *server)
{
    robot_state_t state;
    xSemaphoreTake(s_status_mutex, portMAX_DELAY);
    state = s_state;
    xSemaphoreGive(s_status_mutex);
    const robot_status_v2_frame_t status = {
        .magic = ROBOT_PROTOCOL_MAGIC,
        .version = ROBOT_PROTOCOL_VERSION,
        .frame_type = ROBOT_FRAME_STATUS,
        .robot_id = robot_id_snapshot(),
        .hp = state.hp,
        .heat = state.heat,
        .power = state.power,
        .alive = state.alive ? 1U : 0U,
        .shoot_enabled = state.shoot_enabled ? 1U : 0U,
        .power_on = state.power_on ? 1U : 0U,
    };
    send_frame(sock, server, &status, sizeof(status));
}

static void send_device_health(int sock, const struct sockaddr_in *server)
{
    robot_state_t state;
    uint8_t component_online = 0U;
    xSemaphoreTake(s_status_mutex, portMAX_DELAY);
    state = s_state;
    xSemaphoreGive(s_status_mutex);
    component_online = (uint8_t)((s_power_online ? 0x01U : 0U) |
                                 ((state.device_online_mask & 0x1FU) << 1U));
    const robot_device_health_v2_frame_t health = {
        .magic = ROBOT_PROTOCOL_MAGIC,
        .version = ROBOT_PROTOCOL_VERSION,
        .frame_type = ROBOT_FRAME_DEVICE_HEALTH,
        .robot_id = robot_id_snapshot(),
        .component_online = component_online,
    };
    send_frame(sock, server, &health, sizeof(health));
}

static void send_penalty_status(int sock, const struct sockaddr_in *server)
{
    /* 与命中事件分开记录超热扣血；不为处罚生成HIT。 */
    struct __attribute__((packed)) {
        uint16_t magic;
        uint8_t version, type, robot;
        uint32_t damage;
        uint8_t outputs, pending, result;
    } frame = {ROBOT_PROTOCOL_MAGIC, ROBOT_PROTOCOL_VERSION, ROBOT_FRAME_PENALTY_STATUS,
        robot_id_snapshot(), s_overheat_damage, s_outputs_actual,
        s_outputs_pending, s_outputs_result};
    send_frame(sock, server, &frame, sizeof(frame));
    const uint8_t mode[9] = {0x54,0x52,ROBOT_PROTOCOL_VERSION,0x11,robot_id_snapshot(),
        REFEREE_EMERGENCY_MODE,s_power_emergency_actual,s_power_config_pending,s_power_config_failed};
    send_frame(sock, server, mode, sizeof(mode));
    const uint8_t selftest[10]={0x54,0x52,ROBOT_PROTOCOL_VERSION,0x12,robot_id_snapshot(),
        s_comm_test_active,s_comm_test_result,s_comm_test_seen,s_comm_test_missing,(uint8_t)s_comm_test_runs};
    send_frame(sock,server,selftest,sizeof(selftest));
}

static bool send_device_announce(int sock, const struct sockaddr_in *server)
{
    robot_device_announce_v2_frame_t announce = {
        .magic = ROBOT_PROTOCOL_MAGIC,
        .version = ROBOT_PROTOCOL_VERSION,
        .frame_type = ROBOT_FRAME_DEVICE_ANNOUNCE,
    };
    xSemaphoreTake(s_identity_mutex, portMAX_DELAY);
    announce.robot_id = s_robot_id;
    xSemaphoreGive(s_identity_mutex);
    xbox_ble_get_connected_address(announce.controller_mac);
    memcpy(announce.device_mac, s_device_mac, sizeof(announce.device_mac));
    announce.event_queue_drops = s_event_queue_drops;
    announce.udp_send_failures = s_udp_send_failures;
    return send_frame(sock, server, &announce, sizeof(announce));
}


static uint8_t save_assignment(uint8_t robot_id, const uint8_t mac[6])
{
    /* Wire compatibility only: controller MAC is device telemetry, never a binding. */
    (void)mac;
    nvs_handle_t handle;
    if (robot_id == 0U) return 1U;
    if (nvs_open("robot", NVS_READWRITE, &handle) != ESP_OK) return 2U;
    esp_err_t error = nvs_set_u8(handle, "robot_id", robot_id);
    if (error == ESP_OK) error = nvs_commit(handle);
    nvs_close(handle);
    if (error != ESP_OK) return 2U;
    xSemaphoreTake(s_identity_mutex, portMAX_DELAY);
    s_robot_id = robot_id;
    s_device_announce_pending = true;
    xSemaphoreGive(s_identity_mutex);
    return 0U;
}

static bool find_completed_downlink(uint8_t frame_type, uint32_t transaction_id,
                                    uint8_t *result)
{
    xSemaphoreTake(s_completed_mutex, portMAX_DELAY);
    for (uint8_t index = 0; index < COMPLETED_DOWNLINK_CAPACITY; ++index) {
        const completed_downlink_t *entry = &s_completed_downlinks[index];
        if (entry->frame_type == frame_type && entry->transaction_id == transaction_id) {
            *result = entry->result;
            xSemaphoreGive(s_completed_mutex);
            return true;
        }
    }
    xSemaphoreGive(s_completed_mutex);
    return false;
}

static void remember_completed_downlink(uint8_t frame_type, uint32_t transaction_id,
                                        uint8_t result)
{
    xSemaphoreTake(s_completed_mutex, portMAX_DELAY);
    const uint8_t index = s_completed_downlink_next;
    s_completed_downlinks[index] = (completed_downlink_t){frame_type, transaction_id, result};
    s_completed_downlink_next = (uint8_t)((index + 1U) % COMPLETED_DOWNLINK_CAPACITY);
    nvs_handle_t handle;
    if (nvs_open("robot", NVS_READWRITE, &handle) == ESP_OK) {
        (void)nvs_set_blob(handle, "down_ack", s_completed_downlinks,
                           sizeof(s_completed_downlinks));
        (void)nvs_commit(handle);
        nvs_close(handle);
    }
    xSemaphoreGive(s_completed_mutex);
}

static void load_assignment(void)
{
    nvs_handle_t handle;
    uint8_t stored_robot_id;
    if (nvs_open("robot", NVS_READONLY, &handle) != ESP_OK) return;
    if (nvs_get_u8(handle, "robot_id", &stored_robot_id) == ESP_OK)
        s_robot_id = stored_robot_id;
    size_t pending_length = sizeof(s_reliable_events);
    if (nvs_get_blob(handle, "pending", s_reliable_events, &pending_length) == ESP_OK &&
        pending_length == sizeof(s_reliable_events)) {
        for (uint8_t index = 0; index < RELIABLE_EVENT_CAPACITY; ++index) {
            s_reliable_events[index].attempts = 0U;
            s_reliable_events[index].next_send_tick = 0;
        }
    } else {
        memset(s_reliable_events, 0, sizeof(s_reliable_events));
    }
    size_t completed_length = sizeof(s_completed_downlinks);
    if (nvs_get_blob(handle, "down_ack", s_completed_downlinks, &completed_length) != ESP_OK ||
        completed_length != sizeof(s_completed_downlinks))
        memset(s_completed_downlinks, 0, sizeof(s_completed_downlinks));
    /* Native match state and controller soft blocking are RAM-only. A cached
     * ACK must not claim a pre-reset state-changing command ran in this boot.
     * Preserve only assignment ACKs: assignment itself was restored from NVS. */
    for (uint8_t i = 0U; i < COMPLETED_DOWNLINK_CAPACITY; ++i)
        if (s_completed_downlinks[i].frame_type != ROBOT_FRAME_ASSIGNMENT)
            memset(&s_completed_downlinks[i], 0, sizeof(s_completed_downlinks[i]));
    s_completed_downlink_next = 0U;
    nvs_close(handle);
}

static void handle_server_datagram(int sock, const uint8_t *data, size_t length,
                                   const struct sockaddr_in *peer)
{
    const in_addr_t expected_server_ip = inet_addr(server_ip_current());
    if (peer->sin_addr.s_addr != expected_server_ip ||
        peer->sin_port != htons(CONFIG_ROBOT_SERVER_PORT)) return;
    if (length < 4U || data[0] != 0x54U || data[1] != 0x52U ||
        data[2] != ROBOT_PROTOCOL_VERSION) return;

#if CONFIG_ROBOT_OTA_ENABLE
    if (VehicleDiag_Active()) {
        atomic_store_explicit(&s_diag_server_last, (unsigned)(esp_timer_get_time() / 1000), memory_order_relaxed);
        atomic_fetch_add_explicit(&s_diag_server_rx, 1U, memory_order_relaxed);
    }
#endif

    if (data[3] == ROBOT_FRAME_ACK) {
        robot_network_on_server_datagram(data, length);
        return;
    }
    if (data[3] == ROBOT_FRAME_ARMOR_THRESHOLD_SET && length == sizeof(robot_threshold_set_v2_frame_t)) {
        robot_threshold_set_v2_frame_t command;
        memcpy(&command, data, sizeof(command));
        if (!downlink_targets_this_robot(command.robot_id)) return;
        uint8_t result;
        if (find_completed_downlink(command.frame_type, command.transaction_id, &result)) {
            send_server_ack(sock, peer, command.frame_type, command.transaction_id, result);
            return;
        }
        const downlink_command_t work = {.frame_type = command.frame_type, .referee_command = 0xC9U,
            .transaction_id = command.transaction_id, .node = command.node,
            .profile = command.profile, .threshold = command.value, .peer = *peer};
        if (xQueueSend(s_downlink_queue, &work, 0) != pdPASS)
            send_server_ack(sock, peer, command.frame_type, command.transaction_id, 2U);
        return;
    }

    /* Approval includes the outstanding request's UART sequence and UDP tx.
     * Match it before forwarding, so a delayed approval cannot revive a new death. */
    if (data[3] == ROBOT_FRAME_REVIVE_APPROVE && length == 10U) {
        if (!downlink_targets_this_robot(data[4])) return;
        uint32_t request_tx;
        memcpy(&request_tx, &data[6], sizeof(request_tx));
        bool matched = false;
        xSemaphoreTake(s_reliable_mutex, portMAX_DELAY);
        for (uint8_t i = 0; i < RELIABLE_EVENT_CAPACITY; ++i) {
            persisted_reliable_event_t *request = &s_reliable_events[i].persisted;
            if (request->frame_type == ROBOT_FRAME_REVIVE_REQUEST &&
                request->l431_sequence == data[5] && request->transaction_id == request_tx)
                matched = true;
        }
        xSemaphoreGive(s_reliable_mutex);
        uint8_t completed;
        if (matched || find_completed_downlink(ROBOT_FRAME_REVIVE_APPROVE, request_tx, &completed))
            dispatch_referee_command(sock, peer, ROBOT_FRAME_REVIVE_APPROVE, 0xC7U, request_tx, data[5]);
        else send_server_ack(sock, peer, ROBOT_FRAME_REVIVE_APPROVE, request_tx, 1U);
        return;
    }

    if (data[3] == ROBOT_FRAME_STATUS_REQUEST && length == sizeof(robot_status_request_v2_frame_t)) {
        const robot_status_request_v2_frame_t *request = (const void *)data;
        if (downlink_targets_this_robot(request->target_robot_id))
            send_current_status(sock, peer);
        return;
    }

    if (data[3] == ROBOT_FRAME_ASSIGNMENT && length == sizeof(robot_assignment_v2_frame_t)) {
        const robot_assignment_v2_frame_t *assignment = (const void *)data;
        uint8_t result;
        if (memcmp(assignment->target_device_mac, s_device_mac,
                   sizeof(s_device_mac)) != 0) return;
        if (!find_completed_downlink(assignment->frame_type, assignment->transaction_id, &result)) {
            result = save_assignment(assignment->robot_id, assignment->controller_mac);
            if (result != 2U) remember_completed_downlink(assignment->frame_type, assignment->transaction_id, result);
        }
        send_server_ack(sock, peer, assignment->frame_type, assignment->transaction_id, result);
        return;
    }

    if ((data[3] == ROBOT_FRAME_GAME_START || data[3] == ROBOT_FRAME_GAME_END) &&
        length == sizeof(robot_game_control_v2_frame_t)) {
        const robot_game_control_v2_frame_t *command = (const void *)data;
        if (!downlink_targets_this_robot(command->target_robot_id)) return;
        const uint8_t referee_command = (command->frame_type == ROBOT_FRAME_GAME_START) ? 0xC1U : 0xC2U;
        dispatch_referee_command(sock, peer, command->frame_type, referee_command,
                              command->transaction_id, 0U);
        return;
    }

    if (data[3] == ROBOT_FRAME_YELLOW_CARD &&
        length == sizeof(robot_yellow_card_v2_frame_t)) {
        const robot_yellow_card_v2_frame_t *command = (const void *)data;
        /* A penalty is always for one explicitly identified robot. */
        if (command->target_robot_id == 0U ||
            !downlink_targets_this_robot(command->target_robot_id)) return;
        dispatch_referee_command(sock, peer, command->frame_type, 0xC4U,
                              command->transaction_id, 0U);
        return;
    }

    if (data[3] == ROBOT_FRAME_FORCE_POWER_OFF &&
        length == sizeof(robot_force_power_off_v2_frame_t)) {
        const robot_force_power_off_v2_frame_t *command = (const void *)data;
        if (command->target_robot_id == 0U ||
            !downlink_targets_this_robot(command->target_robot_id)) return;
        dispatch_referee_command(sock, peer, command->frame_type, 0U,
                              command->transaction_id, 0U);
        return;
    }

    if (data[3] == ROBOT_FRAME_FORCE_POWER_ON &&
        length == sizeof(robot_force_power_on_v2_frame_t)) {
        const robot_force_power_on_v2_frame_t *command = (const void *)data;
        if (command->target_robot_id == 0U ||
            !downlink_targets_this_robot(command->target_robot_id)) return;
        dispatch_referee_command(sock, peer, command->frame_type, 0U,
                              command->transaction_id, 0U);
        return;
    }

    if (data[3] == ROBOT_FRAME_SET_HP && length == sizeof(robot_set_hp_v2_frame_t)) {
        const robot_set_hp_v2_frame_t *command = (const void *)data;
        if (!downlink_targets_this_robot(command->target_robot_id) || command->hp > ROBOT_HP_MAX) return;
        dispatch_referee_command(sock, peer, command->frame_type, 0xC3U,
                              command->transaction_id, command->hp);
    }
}

static void service_reliable_events(int sock, const struct sockaddr_in *server)
{
    const TickType_t now = xTaskGetTickCount();
    xSemaphoreTake(s_reliable_mutex, portMAX_DELAY);
    for (uint8_t index = 0; index < RELIABLE_EVENT_CAPACITY; ++index) {
        reliable_event_t *event = &s_reliable_events[index];
        if (event->persisted.frame_type == 0U ||
            (event->attempts != 0U && (int32_t)(now - event->next_send_tick) < 0)) continue;
        const robot_reliable_event_v2_frame_t frame = {
            .magic = ROBOT_PROTOCOL_MAGIC,
            .version = ROBOT_PROTOCOL_VERSION,
            .frame_type = event->persisted.frame_type,
            .robot_id = event->persisted.robot_id,
            .transaction_id = event->persisted.transaction_id,
        };
        if (event->persisted.frame_type == ROBOT_FRAME_REVIVE_REQUEST) {
            uint8_t request[10] = {0x54, 0x52, ROBOT_PROTOCOL_VERSION,
                ROBOT_FRAME_REVIVE_REQUEST, event->persisted.robot_id,
                event->persisted.l431_sequence};
            memcpy(&request[6], &event->persisted.transaction_id, 4U);
            send_frame(sock, server, request, sizeof(request));
        } else send_frame(sock, server, &frame, sizeof(frame));
        if (event->attempts < UINT8_MAX) ++event->attempts;
        event->next_send_tick = now + pdMS_TO_TICKS(
            event->attempts < 3U ? RELIABLE_RETRY_MS : RELIABLE_RETRY_BACKOFF_MS);
        if (event->attempts == 3U)
            ESP_LOGW(TAG, "V2 event 0x%02X tx=%" PRIu32 " unacknowledged; retaining it",
                     event->persisted.frame_type, event->persisted.transaction_id);
    }
    xSemaphoreGive(s_reliable_mutex);
}

static void robot_send_task(void *arg)
{
    (void)arg;
    struct sockaddr_in server = {
        .sin_family = AF_INET,
        .sin_port = htons(CONFIG_ROBOT_SERVER_PORT),
        .sin_addr.s_addr = 0,
    };
    int sock = -1;
    TickType_t last_status_tick = xTaskGetTickCount();
    TickType_t last_announce_tick = last_status_tick - pdMS_TO_TICKS(DEVICE_ANNOUNCE_PERIOD_MS);
    TickType_t last_motion_tick = last_status_tick - pdMS_TO_TICKS(500U);
    uint8_t last_motion = 0xFFU, motion_sequence = 0U, threshold_slot = 0U;

    while (true) {
        RobotOta_TaskProgress(OTA_TASK_UDP_TX);
        if (atomic_exchange(&s_clear_revive_pending, false)) clear_revive_requests();
        referee_persist_t work;
        if (xQueueReceive(s_persist_request, &work, 0) == pdPASS &&
            enqueue_reliable_event(work.frame_type, work.sequence))
            xQueueOverwrite(s_persist_ack, &work);
        server.sin_addr.s_addr = inet_addr(server_ip_current());
        if (!(xEventGroupGetBits(s_events) & WIFI_CONNECTED_BIT)) {
            if (sock >= 0) {
                close(sock);
                sock = -1;
            }
            vTaskDelay(pdMS_TO_TICKS(100));
            continue;
        }

        /* Recreate the uplink socket after a Wi-Fi reconnect or a failed
         * allocation.  A permanent invalid descriptor used to make uplink
         * silently stop until a reset. */
        if (sock < 0) {
            sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
            if (sock < 0) {
                ESP_LOGW(TAG, "Cannot create UDP uplink socket");
                vTaskDelay(pdMS_TO_TICKS(1000));
                continue;
            }
            /* New IP/socket must announce immediately, even without L431. */
            s_device_announce_pending = true;
        }

        if (s_device_announce_pending ||
            (xTaskGetTickCount() - last_announce_tick) >=
            pdMS_TO_TICKS(DEVICE_ANNOUNCE_PERIOD_MS)) {
            if (send_device_announce(sock, &server))
                s_device_announce_pending = false;
            last_announce_tick = xTaskGetTickCount();
        }

        /* Do not make events depend on a current L431 status snapshot.  In
         * particular, LINK_DOWN is produced precisely when that snapshot has
         * timed out.  An identity is still mandatory because a server cannot
         * attribute an event from robot 0. */
        const uint8_t robot_id = robot_id_snapshot();
        if (robot_id != 0U) {
            const uint8_t motion = s_motion;
            const TickType_t now = xTaskGetTickCount();
            if (motion != last_motion || now - last_motion_tick >= pdMS_TO_TICKS(500U)) {
                const robot_motion_v2_frame_t frame = {ROBOT_PROTOCOL_MAGIC, ROBOT_PROTOCOL_VERSION,
                    ROBOT_FRAME_MOTION, robot_id, motion, motion_sequence++};
                if (send_frame(sock, &server, &frame, sizeof(frame))) {
                    last_motion = motion; last_motion_tick = now;
                }
            }
            xSemaphoreTake(s_status_mutex, portMAX_DELAY);
            const l431_threshold_t state = s_threshold_state[threshold_slot];
            const bool valid = s_threshold_seen[threshold_slot] &&
                now - s_threshold_tick[threshold_slot] < pdMS_TO_TICKS(700U);
            xSemaphoreGive(s_status_mutex);
            if (valid) {
                const robot_threshold_state_v2_frame_t frame = {ROBOT_PROTOCOL_MAGIC, ROBOT_PROTOCOL_VERSION,
                    ROBOT_FRAME_ARMOR_THRESHOLD_STATE, robot_id, state.node, state.motion,
                    state.applied_mask, state.failed_mask, state.storage_status,
                    state.still, state.moving, state.applied};
                send_frame(sock, &server, &frame, sizeof(frame));
            }
            threshold_slot = (uint8_t)((threshold_slot + 1U) % 4U);
            pending_event_t event;
            while (xQueueReceive(s_event_queue, &event, 0) == pdPASS) {
                switch (event.frame_type) {
                case ROBOT_FRAME_DEATH:
                case ROBOT_FRAME_REVIVE:
                    (void)enqueue_reliable_event(event.frame_type, 0xFFU);
                    break;
                case ROBOT_FRAME_HIT:
                case ROBOT_FRAME_ATTACK:
                case ROBOT_FRAME_COMBAT_END:
                case ROBOT_FRAME_SHOOT_ENABLED:
                case ROBOT_FRAME_SHOOT_DISABLED:
                case ROBOT_FRAME_REFEREE_LINK_DOWN:
                case ROBOT_FRAME_REFEREE_LINK_UP: {
                    robot_event_v2_frame_t frame = {ROBOT_PROTOCOL_MAGIC, ROBOT_PROTOCOL_VERSION,
                        event.frame_type, robot_id};
                    /* UDP send failure does not mean the server received the
                     * frame. Put the event back so a transient Wi-Fi/socket
                     * failure can be retried; the existing queue-drop counter
                     * records the only remaining bounded-queue loss case. */
                    if (!send_frame(sock, &server, &frame, sizeof(frame))) {
                        /* Keep the failed event at the head and leave the
                         * remaining events queued for the next network pass.
                         * Do not spin on a permanently failed socket. */
                        if (xQueueSendToFront(s_event_queue, &event, 0) != pdPASS) {
                            const uint32_t drops = ++s_event_queue_drops;
                            if (drops == 1U || (drops % 16U) == 0U)
                                ESP_LOGW(TAG, "Event retry queue full; %" PRIu32 " frames dropped", drops);
                        }
                        goto events_done;
                    }
                    break;
                }
                default:
                    break;
                }
            }
events_done:
            service_reliable_events(sock, &server);
        }

        if (robot_id != 0U) {
            /* This remains available before L431 starts and after it drops,
             * so the server can distinguish an ESP32 network heartbeat from
             * a healthy referee chain. */
            send_device_health(sock, &server);
            send_penalty_status(sock, &server);
        }

        /* ESP32 owns the server connection. Peripheral availability never
         * gates its status heartbeat or immediate status requests. */
        if (robot_id_snapshot() != 0U) {
            send_current_status(sock, &server);
        }
        vTaskDelayUntil(&last_status_tick, pdMS_TO_TICKS(STATUS_PERIOD_MS));
    }
}

static void robot_receive_task(void *arg)
{
    const struct sockaddr_in listen_addr = {
        .sin_family = AF_INET,
        .sin_port = htons(CONFIG_ROBOT_LISTEN_PORT),
        .sin_addr.s_addr = htonl(INADDR_ANY),
    };

    while (true) {
        RobotOta_TaskProgress(OTA_TASK_UDP_RX);
        if (!(xEventGroupGetBits(s_events) & WIFI_CONNECTED_BIT)) {
            vTaskDelay(pdMS_TO_TICKS(100));
            continue;
        }

        int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
        if (sock < 0) {
            ESP_LOGW(TAG, "Cannot create UDP downlink socket");
            vTaskDelay(pdMS_TO_TICKS(1000));
            continue;
        }

        int reuse = 1;
        struct timeval receive_timeout = {.tv_sec = 1, .tv_usec = 0};
        (void)setsockopt(sock, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse));
        (void)setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO,
                         &receive_timeout, sizeof(receive_timeout));
        if (bind(sock, (const struct sockaddr *)&listen_addr, sizeof(listen_addr)) < 0) {
            ESP_LOGW(TAG, "Cannot listen for UDP downlink on port %d",
                     CONFIG_ROBOT_LISTEN_PORT);
            close(sock);
            vTaskDelay(pdMS_TO_TICKS(1000));
            continue;
        }

        ESP_LOGI(TAG, "Listening for server UDP downlink on port %d",
                 CONFIG_ROBOT_LISTEN_PORT);
        while (xEventGroupGetBits(s_events) & WIFI_CONNECTED_BIT) {
            RobotOta_TaskProgress(OTA_TASK_UDP_RX);
            uint8_t data[DOWNLINK_BUFFER_SIZE];
            struct sockaddr_in peer = {0};
            socklen_t peer_length = sizeof(peer);
            const int received = recvfrom(sock, data, sizeof(data), 0,
                                          (struct sockaddr *)&peer, &peer_length);
            const char *server_ip = server_ip_current();
            if (received > 0 && peer.sin_addr.s_addr == inet_addr(server_ip)) {
                handle_server_datagram(sock, data, (size_t)received, &peer);
            }
        }
        close(sock);
    }
}

static void wifi_event_handler(void *arg, esp_event_base_t base,
                               int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        xEventGroupSetBits(s_events, WIFI_STARTED_BIT);
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_STOP) {
        s_wifi_stable = false;
        xEventGroupClearBits(s_events, WIFI_STARTED_BIT | WIFI_CONNECTED_BIT | WIFI_GOT_IP_BIT);
        xEventGroupSetBits(s_events, WIFI_STOPPED_BIT);
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        const wifi_event_sta_disconnected_t *event = data;
        s_wifi_stable = false;
        xEventGroupClearBits(s_events, WIFI_CONNECTED_BIT | WIFI_GOT_IP_BIT);
        xEventGroupSetBits(s_events, WIFI_DISCONNECTED_BIT);
        ESP_LOGW(TAG, "Wi-Fi disconnected reason=%u", event->reason);
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        xEventGroupSetBits(s_events, WIFI_GOT_IP_BIT);
    } else if (base == IP_EVENT && id == IP_EVENT_STA_LOST_IP) {
        s_wifi_stable = false;
        xEventGroupClearBits(s_events, WIFI_CONNECTED_BIT | WIFI_GOT_IP_BIT);
        ESP_LOGW(TAG, "Wi-Fi lost IP; waiting for DHCP recovery");
    }
}

static bool wifi_target_connected(const char *ssid)
{
    wifi_ap_record_t ap;
    esp_netif_ip_info_t ip;
    return (xEventGroupGetBits(s_events) & WIFI_GOT_IP_BIT) &&
        esp_wifi_sta_get_ap_info(&ap) == ESP_OK &&
        strncmp((const char *)ap.ssid, ssid, sizeof(ap.ssid)) == 0 &&
        esp_netif_get_ip_info(s_wifi_netif, &ip) == ESP_OK && ip.ip.addr != 0U;
}

static const char *const wifi_profile_ssids[] = {
    CONFIG_ROBOT_WIFI_SSID, CONFIG_ROBOT_GAME2_WIFI_SSID, CONFIG_ROBOT_CHECKIN_WIFI_SSID,
};

static esp_err_t wifi_set_station_config(const char *ssid, const char *password)
{
    wifi_config_t wifi = {0};
    strlcpy((char *)wifi.sta.ssid, ssid, sizeof(wifi.sta.ssid));
    strlcpy((char *)wifi.sta.password, password, sizeof(wifi.sta.password));
    wifi.sta.scan_method = WIFI_FAST_SCAN;
    wifi.sta.sort_method = WIFI_CONNECT_AP_BY_SIGNAL;
    return esp_wifi_set_config(WIFI_IF_STA, &wifi);
}

static esp_err_t wifi_start(void)
{
    esp_netif_config_t netif_config = ESP_NETIF_DEFAULT_WIFI_STA();
    s_wifi_netif = esp_netif_new(&netif_config);
    if (!s_wifi_netif) return ESP_ERR_NO_MEM;
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    esp_err_t err = esp_netif_attach_wifi_station(s_wifi_netif);
    if (err == ESP_OK) err = esp_wifi_set_default_wifi_sta_handlers();
    if (err == ESP_OK) err = esp_wifi_init(&cfg);
    if (err == ESP_OK) err = esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_event_handler, NULL);
    if (err == ESP_OK) err = esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_event_handler, NULL);
    if (err == ESP_OK) err = esp_event_handler_register(IP_EVENT, IP_EVENT_STA_LOST_IP, wifi_event_handler, NULL);
    if (err == ESP_OK) err = esp_wifi_set_mode(WIFI_MODE_STA);
    if (err == ESP_OK) err = esp_wifi_set_storage(WIFI_STORAGE_RAM);
    if (err == ESP_OK) {
        const bool checkin = s_wifi_profile == 2U;
        err = wifi_set_station_config(wifi_profile_ssids[s_wifi_profile],
                                      checkin ? CONFIG_ROBOT_CHECKIN_WIFI_PASSWORD : CONFIG_ROBOT_WIFI_PASSWORD);
    }
    if (err == ESP_OK) err = esp_wifi_set_ps(WIFI_PS_NONE);
    return err;
}

static bool wifi_switch_station(const char *ssid, const char *password)
{
    s_wifi_switching = true;
    s_wifi_stable = false;
    xEventGroupClearBits(s_events, WIFI_STOPPED_BIT);
    esp_err_t error = esp_wifi_stop();
    if (error == ESP_OK && !(xEventGroupWaitBits(s_events, WIFI_STOPPED_BIT,
            pdTRUE, pdFALSE, pdMS_TO_TICKS(2000U)) & WIFI_STOPPED_BIT)) error = ESP_ERR_TIMEOUT;
    if (error != ESP_OK && error != ESP_ERR_WIFI_NOT_STARTED) {
        ESP_LOGE(TAG, "Wi-Fi stop failed: %s", esp_err_to_name(error));
        s_wifi_switching = false;
        return false;
    }
    /* STOP is the barrier for the old association's queued events. */
    xEventGroupClearBits(s_events, WIFI_STARTED_BIT | WIFI_DISCONNECTED_BIT |
                                  WIFI_GOT_IP_BIT | WIFI_CONNECTED_BIT);
    error = wifi_set_station_config(ssid, password);
    if (error != ESP_OK) {
        ESP_LOGE(TAG, "Wi-Fi profile config rejected: %s", esp_err_to_name(error));
        s_wifi_switching = false;
        return false;
    }
    error = esp_wifi_start();
    s_wifi_switching = false;
    if (error != ESP_OK) ESP_LOGE(TAG, "Wi-Fi start failed: %s", esp_err_to_name(error));
    /* Configuration was installed; the worker retries a failed start. */
    return true;
}

static void wifi_profile_task(void *arg)
{
    bool connecting = false;
    bool started = false;
    (void)arg;
    esp_err_t initial = esp_wifi_start();
    s_wifi_retry_due = xTaskGetTickCount() + pdMS_TO_TICKS(1000U);
    if (initial != ESP_OK) ESP_LOGE(TAG, "Wi-Fi start: %s; worker retries", esp_err_to_name(initial));
    while (true) {
        const char *const *ssids = wifi_profile_ssids;
        int requested = atomic_exchange(&s_wifi_requested, -1);
        if (requested >= 0) {
            if (requested < 3 && ssids[requested][0] != '\0' && requested != s_wifi_profile) {
                /* Publish the selected color before changing the network. */
                s_wifi_stable = false;
                s_wifi_connection_pending = true;
                status_rgb_set_profile((uint8_t)requested);
                s_wifi_previous_profile = s_wifi_profile;
                const char *password = requested == 2 ? CONFIG_ROBOT_CHECKIN_WIFI_PASSWORD
                                                      : CONFIG_ROBOT_WIFI_PASSWORD;
                if (!wifi_switch_station(ssids[requested], password)) {
                    /* Profile index has not changed. If the driver stopped before set_config
                     * failed, the worker restarts the previously configured profile. */
                    s_wifi_connection_pending = false;
                    s_wifi_profile_unconfigured = false;
                    status_rgb_set_profile(s_wifi_profile);
                    vTaskDelay(pdMS_TO_TICKS(50U));
                    continue;
                }
                started = false;
                connecting = false;
                s_wifi_profile = (uint8_t)requested;
                s_wifi_profile_unconfigured = false;
                s_device_announce_pending = true;
                s_wifi_connection_pending = true;
                s_wifi_retry_due = xTaskGetTickCount();
                s_wifi_retry_deadline = s_wifi_retry_due + pdMS_TO_TICKS(10000U);
                ESP_LOGI(TAG, "Wi-Fi profile=%u SSID=%s", s_wifi_profile, ssids[requested]);
            } else if (requested == 2 && ssids[2][0] == '\0') {
                s_wifi_previous_profile = s_wifi_profile;
                s_wifi_profile_unconfigured = true;
                s_wifi_connection_pending = true;
                s_wifi_retry_deadline = xTaskGetTickCount() + pdMS_TO_TICKS(10000U);
                status_rgb_set_profile((uint8_t)requested);
                ESP_LOGW(TAG, "CHECKIN Wi-Fi profile has no SSID; keeping selection feedback for 10s without switching");
            }
        }
        TickType_t now = xTaskGetTickCount();
        const bool driver_started = (xEventGroupGetBits(s_events) & WIFI_STARTED_BIT) != 0;
        EventBits_t events = xEventGroupWaitBits(s_events, WIFI_DISCONNECTED_BIT,
                                                pdTRUE, pdFALSE, 0);
        if (started != driver_started) {
            started = driver_started;
            connecting = false;
            s_wifi_retry_due = now;
        }
        if (events & WIFI_DISCONNECTED_BIT) {
            connecting = false;
            s_wifi_retry_due = now + pdMS_TO_TICKS(1000U);
        }
        if (!started && (int32_t)(now - s_wifi_retry_due) >= 0) {
            esp_err_t error = esp_wifi_start();
            s_wifi_retry_due = now + pdMS_TO_TICKS(1000U);
            if (error != ESP_OK)
                ESP_LOGW(TAG, "Wi-Fi restart: %s", esp_err_to_name(error));
        }
        if (started) RobotOta_TaskProgress(OTA_TASK_WIFI);
        bool connected = wifi_target_connected(ssids[s_wifi_profile]);
        if (connected && !s_wifi_profile_unconfigured) {
            if (!s_wifi_stable) {
                RobotOta_SetConnectedWifiProfile(s_wifi_profile);
                ESP_LOGI(TAG, "Wi-Fi ready profile=%u SSID=%s", s_wifi_profile, ssids[s_wifi_profile]);
            }
            s_wifi_connection_pending = false;
            s_wifi_stable = true;
            xEventGroupSetBits(s_events, WIFI_CONNECTED_BIT);
        } else {
            s_wifi_stable = false;
            xEventGroupClearBits(s_events, WIFI_CONNECTED_BIT);
        }
        if (!connected && started && !connecting && !s_wifi_profile_unconfigured &&
            (int32_t)(now - s_wifi_retry_due) >= 0) {
            esp_err_t error = esp_wifi_connect();
            connecting = error == ESP_OK;
            s_wifi_retry_due = now + pdMS_TO_TICKS(1000U);
            if (error != ESP_OK)
                ESP_LOGW(TAG, "Wi-Fi connect profile=%u: %s", s_wifi_profile, esp_err_to_name(error));
        }
        if (s_wifi_connection_pending) {
            const bool target_not_connected = s_wifi_profile_unconfigured ||
                !wifi_target_connected(ssids[s_wifi_profile]);
            if ((int32_t)(now - s_wifi_retry_deadline) >= 0 && target_not_connected) {
                const uint8_t fallback = s_wifi_previous_profile;
                if (s_wifi_profile_unconfigured)
                    ESP_LOGW(TAG, "Wi-Fi profile=%u is unconfigured; restoring profile=%u indicator",
                             s_wifi_profile, fallback);
                else
                    ESP_LOGW(TAG, "Wi-Fi profile=%u failed for 10s; reverting to profile=%u",
                             s_wifi_profile, fallback);
                s_wifi_connection_pending = false;
                const bool unconfigured = s_wifi_profile_unconfigured;
                s_wifi_profile_unconfigured = false;
                if (unconfigured) {
                    status_rgb_set_profile(fallback);
                    s_wifi_profile = fallback;
                    s_device_announce_pending = true;
                    continue;
                }
                status_rgb_set_profile(fallback);
                const char *password = fallback == 2 ? CONFIG_ROBOT_CHECKIN_WIFI_PASSWORD
                                                     : CONFIG_ROBOT_WIFI_PASSWORD;
                if (!wifi_switch_station(ssids[fallback], password)) {
                    s_wifi_connection_pending = true;
                    s_wifi_retry_deadline = xTaskGetTickCount() + pdMS_TO_TICKS(1000U);
                    status_rgb_set_profile(s_wifi_profile);
                    continue;
                }
                started = false;
                connecting = false;
                s_wifi_profile = fallback;
                s_device_announce_pending = true;
            }
        }
        vTaskDelay(pdMS_TO_TICKS(50));
    }
}

#if !CONFIG_ROBOT_OTA_BENCH_UART
static bool controller_selection_safe(const uint8_t report[16])
{
    /* A Wi-Fi gesture is accepted only while the controller has no movement,
     * trigger, or button output that could be mistaken for a live command. */
    return (report[12] == 0U || report[12] == 1U || report[12] == 5U) &&
           xbox_axis_to_i8(read_u16le(&report[0])) == 0 &&
           xbox_axis_to_i8(read_u16le(&report[2])) == 0 &&
           xbox_axis_to_i8(read_u16le(&report[4])) == 0 &&
           xbox_axis_to_i8(read_u16le(&report[6])) == 0 &&
           (read_u16le(&report[8]) >> 2U) == 0U &&
           (read_u16le(&report[10]) >> 2U) == 0U &&
           report[13] == 0U && report[14] == 0U;
}

static void wifi_gesture(uint8_t dpad, bool fresh, bool controller_safe)
{
    static uint8_t previous, up_count, down_mod;
    static bool selecting;
    static TickType_t commit_due;
    static bool commit_armed;
    TickType_t now = xTaskGetTickCount();
    if (!fresh) {
        previous = 0; up_count = 0; selecting = false; commit_armed = false;
        s_wifi_selecting = false;
        s_wifi_select_down_mod = 0U;
        return;
    }
    if (!controller_safe) {
        previous = dpad;
        up_count = 0U;
        selecting = false;
        commit_armed = false;
        s_wifi_selecting = false;
        s_wifi_select_down_mod = 0U;
        return;
    }
    if (selecting && !commit_armed && dpad == 0U && previous != 0U) {
        /* Keep the feedback pattern active for two complete 1.5 s cycles. */
        commit_due = now + pdMS_TO_TICKS(3000U);
        commit_armed = true;
    }
    if (selecting && commit_armed && (int32_t)(now - commit_due) >= 0) {
        s_status_rgb_profile = down_mod;
        s_wifi_stable = false;
        atomic_store(&s_wifi_requested, down_mod);
        s_wifi_selecting = false;
        up_count = 0U;
        selecting = false;
        commit_armed = false;
    }
    if (dpad != previous) {
        if (!selecting && dpad == 1U) {
            if (++up_count == 3U) {
                selecting = true; down_mod = 0U;
                commit_armed = false;
                s_wifi_selecting = true;
                s_wifi_select_down_mod = down_mod;
            }
        } else if (selecting && dpad == 5U) {
            down_mod = (uint8_t)((down_mod + 1U) % 3U);
            commit_armed = false;
            s_wifi_select_down_mod = down_mod;
        }
        else if (!selecting && dpad != 0U) up_count = 0;
    }
    previous = dpad;
}

static bool uart_start(uart_port_t uart_num, int tx_gpio, int rx_gpio, int baud_rate)
{
    const uart_config_t config = {
        .baud_rate = baud_rate,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };

    esp_err_t error = uart_driver_install(uart_num, UART_RX_BUFFER_SIZE, 0, 0, NULL, 0);
    if (error == ESP_OK) error = uart_param_config(uart_num, &config);
    if (error == ESP_OK) error = uart_set_pin(uart_num, tx_gpio, rx_gpio,
                                 UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
    if (error != ESP_OK) ESP_LOGE(TAG, "Controller UART unavailable: %s; network/CAN continue", esp_err_to_name(error));
    return error == ESP_OK;
}

typedef struct __attribute__((packed)) {
    uint8_t magic0, magic1, sequence, flags;
    int8_t left_x, left_y, right_x, right_y;
    uint8_t left_trigger, right_trigger, dpad, buttons_1, buttons_2, crc8;
} controller_state_frame_t;

static uint8_t crc8_atm(const uint8_t *data, size_t length)
{
    uint8_t crc = 0;
    while (length-- != 0U) {
        crc ^= *data++;
        for (uint8_t bit = 0; bit < 8U; ++bit)
            crc = (crc & 0x80U) ? (uint8_t)((crc << 1U) ^ 0x07U) : (uint8_t)(crc << 1U);
    }
    return crc;
}

static uint16_t read_u16le(const uint8_t *data)
{
    return (uint16_t)data[0] | ((uint16_t)data[1] << 8U);
}

static int8_t xbox_axis_to_i8(uint16_t value)
{
    int32_t scaled = ((int32_t)value - 32768) * 127 / 32767;
    if (scaled > 127) scaled = 127;
    if (scaled < -127) scaled = -127;
    return (scaled > -8 && scaled < 8) ? 0 : (int8_t)scaled;
}

static void controller_uart_task(void *arg)
{
    uint8_t sequence = 0;
    TickType_t last = xTaskGetTickCount();
    controller_motion_t motion = {.last_active_ms = (uint32_t)(last * portTICK_PERIOD_MS)};
    (void)arg;
    const bool watched = watch_current_task();
    while (true) {
        uint8_t report[16] = {0}; uint32_t age_ms = UINT32_MAX; bool connected = false;
        const bool report_fresh = xbox_ble_get_latest_report(report, &connected, &age_ms) && age_ms <= 100U;
        wifi_gesture(report[12], report_fresh, controller_selection_safe(report));
        /* 赛事规则R26：END后零控制量，仍保持100Hz有效帧；START解除。
         * 上电准备和从设备离线不因此阻断手柄或联网。 */
        const bool control_allowed = report_fresh && !s_controller_death_blocked && !s_controller_match_ended && !s_comm_test_active;
        s_motion = controller_motion_update(&motion,
            (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS), report_fresh,
            connected, control_allowed, xbox_axis_to_i8(read_u16le(&report[0])),
            xbox_axis_to_i8(read_u16le(&report[2])), report[13]);
        controller_state_frame_t frame = {.magic0 = 0xC3U, .magic1 = 0x3CU,
            .sequence = sequence++,
            .flags = (uint8_t)((connected ? 0x01U : 0U) |
                               (report_fresh ? 0x02U : 0U))};
        if (control_allowed) {
            frame.left_x = xbox_axis_to_i8(read_u16le(&report[0]));
            frame.left_y = xbox_axis_to_i8(read_u16le(&report[2]));
            frame.right_x = xbox_axis_to_i8(read_u16le(&report[4]));
            frame.right_y = xbox_axis_to_i8(read_u16le(&report[6]));
            frame.left_trigger = (uint8_t)(read_u16le(&report[8]) >> 2U);
            frame.right_trigger = (uint8_t)(read_u16le(&report[10]) >> 2U);
            frame.dpad = report[12]; frame.buttons_1 = report[13]; frame.buttons_2 = report[14];
        }
        frame.crc8 = crc8_atm((const uint8_t *)&frame, sizeof(frame) - 1U);
#if CONFIG_ROBOT_OTA_ENABLE
        const int written = uart_write_bytes(UART_NUM_0, &frame, sizeof(frame));
        if (written == (int)sizeof(frame)) RobotOta_TaskProgress(OTA_TASK_UART);
        if (VehicleDiag_Active()) {
            if (written == (int)sizeof(frame))
                atomic_fetch_add_explicit(&s_diag_uart_tx, 1U, memory_order_relaxed);
            else
                atomic_fetch_add_explicit(&s_diag_uart_errors, 1U, memory_order_relaxed);
        }
#else
        (void)uart_write_bytes(UART_NUM_0, &frame, sizeof(frame));
#endif
        if (watched) (void)esp_task_wdt_reset();
        vTaskDelayUntil(&last, pdMS_TO_TICKS(10));
    }
}

static bool uart_reservation_start(void)
{
    bool ready = uart_start(UART_NUM_0, CONTROLLER_UART_TX_GPIO, CONTROLLER_UART_RX_GPIO,
               CONFIG_ROBOT_REFEREE_UART_BAUD);
    ESP_LOGI(TAG, "UART0 controller TX=%d RX=%d; CAN TX=15 RX=16",
             CONTROLLER_UART_TX_GPIO, CONTROLLER_UART_RX_GPIO);
    return ready;
}
#endif

#if CONFIG_ROBOT_OTA_ENABLE
void VehicleDiag_Stop(void)
{
    atomic_store_explicit(&vehicle_diag_active, false, memory_order_relaxed);
}

void VehicleDiag_Start(void)
{
    xSemaphoreTake(s_referee_mutex, portMAX_DELAY);
    referee_can_monitor.gun_status_replies = 0;
    for (unsigned i = 0; i < APP_ARMOR_ENUM_NODE_COUNT; ++i)
        referee_can_monitor.armor_nodes[i].status_replies = 0;
    memset(power_client.query_replies, 0, sizeof(power_client.query_replies));
    atomic_store_explicit(&s_diag_uart_tx, 0, memory_order_relaxed);
    atomic_store_explicit(&s_diag_uart_errors, 0, memory_order_relaxed);
    atomic_store_explicit(&s_diag_server_rx, 0, memory_order_relaxed);
    atomic_store_explicit(&vehicle_diag_active, true, memory_order_relaxed);
    xSemaphoreGive(s_referee_mutex);
}

static uint32_t observed_age(uint32_t now, uint32_t stamp, uint32_t count)
{
    return count ? now - stamp : UINT32_MAX;
}

#ifdef REFEREE_FSK_OTA_BENCH
#include "ota_capture.h"
#endif
int VehicleDiag_Format(char *json, size_t capacity)
{
#ifdef REFEREE_FSK_OTA_BENCH
    return FskOta_Format(json, capacity);
#endif
    APP_RefereeCanMonitor_t can;
    power_client_state_t power;
    BatteryClientState battery;
    comm_selftest_t selftest;
    uint8_t assigned = 0;

    xSemaphoreTake(s_referee_mutex, portMAX_DELAY);
    const uint32_t now = (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);
    can = referee_can_monitor;
    power = power_client;
    battery = battery_client;
    const unsigned battery_online = BatteryClient_IsOnline(now);
    selftest = comm_selftest;
    for (unsigned i = 0; i < APP_ARMOR_ENUM_NODE_COUNT; ++i)
        if (APP_ArmorEnum_IsNodeAssigned(i + 1U)) assigned |= 1U << i;
    const unsigned can_ready = bsp_can_diagnostics.ready;
    const unsigned can_state = bsp_can_diagnostics.last_error_code;
    const unsigned can_health = BSP_Can_GetHealth();
    const uint32_t can_rx = bsp_can_diagnostics.rx_count;
    const uint32_t can_drop = bsp_can_diagnostics.rx_drop_count;
    const uint32_t can_error = bsp_can_diagnostics.error_count;
    const uint32_t bus_off = bsp_can_diagnostics.bus_off_count;
    const uint32_t recover = bsp_can_diagnostics.recovery_count;
    const unsigned silent = APP_RefereeCan_IsMaintenanceSilent();
    xSemaphoreGive(s_referee_mutex);

    const char *mac_format = "%02X%02X%02X%02X%02X%02X";
    char mac[13];
    uint8_t address[6];
    bool connected;
    uint32_t report_age;
    xbox_ble_get_link(address, &connected, &report_age);
    snprintf(mac, sizeof(mac), mac_format, address[0], address[1], address[2], address[3], address[4], address[5]);
    wifi_ap_record_t ap;
    const int rssi = esp_wifi_sta_get_ap_info(&ap) == ESP_OK ? ap.rssi : 0;
    const uint32_t server_count = atomic_load_explicit(&s_diag_server_rx, memory_order_relaxed);
    const uint32_t server_time = atomic_load_explicit(&s_diag_server_last, memory_order_relaxed);
    const uint32_t uptime = (uint32_t)(esp_timer_get_time() / 1000);
    const unsigned control = (s_controller_death_blocked ? 1U : 0U) |
        (s_controller_match_ended ? 2U : 0U) | (s_comm_test_active ? 4U : 0U);

    int len = snprintf(json, capacity,
        "{\"v\":1,\"id\":%u,\"up\":%" PRIu32 ",\"wifi\":[%u,%d],"
        "\"srv\":[%" PRIu32 ",%" PRIu32 ",%" PRIu32 "],"
        "\"ble\":[%u,\"%s\",%" PRIu32 "],\"uart\":[%u,%u,%u,%u],"
        "\"can\":[%u,%u,%u,%u,%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 "],"
        "\"gun\":[%" PRIu32 ",%" PRIu32 ",%u,%u,%" PRIu32 ",%u],"
        "\"power\":[%u,%u,%u,%u,%u,%u,%u,%" PRIu32 ",%" PRIu32 ",%u,%u,%u],"
        "\"test\":[%u,%u,%u,%" PRIu32 "],\"need\":%u,\"enum\":%u,\"arm\":[",
        (unsigned)robot_id_snapshot(), uptime, s_wifi_profile + 1U, rssi,
        observed_age(uptime, server_time, server_count), server_count, s_udp_send_failures,
        (unsigned)connected, mac, report_age,
        (unsigned)CONFIG_ROBOT_REFEREE_UART_BAUD, atomic_load_explicit(&s_diag_uart_tx, memory_order_relaxed),
        atomic_load_explicit(&s_diag_uart_errors, memory_order_relaxed), control,
        can_ready, can_state, can_health, silent, can_rx, can_drop, can_error, bus_off, recover,
        observed_age(now, can.gun_last_status_ms, can.gun_status_replies), can.gun_status_replies,
        (unsigned)can.strong_fault_mask, (unsigned)can.weak_fault_mask,
        can.shot_count, (unsigned)can.last_speed_deci_mps,
        (unsigned)power.status[0], (unsigned)power.status[1], (unsigned)power.status[6],
        (unsigned)power.voltage_mv[0], (unsigned)power.current_ma[0], (unsigned)power.voltage_mv[1],
        (unsigned)power.current_ma[1], power.power_mw[0], power.power_mw[1],
        (unsigned)power.limit_w, (unsigned)power.energy_dj, (unsigned)power.capacity_dj,
        (unsigned)selftest.active, (unsigned)selftest.result, (unsigned)selftest.missing, selftest.runs,
        APP_ARMOR_EXPECTED_COUNT, (unsigned)can.armor_enum_ready);
    if (len < 0 || (size_t)len >= capacity) return -1;
    for (unsigned i = 0; i < APP_ARMOR_ENUM_NODE_COUNT; ++i) {
        const APP_ArmorNodeMonitor_t *node = &can.armor_nodes[i];
        const uint8_t *u = node->uid;
        const int n = snprintf(json + len, capacity - len,
            "%s[%u,%u,\"%02X%02X%02X%02X%02X%02X%02X%02X%02X%02X%02X%02X\",%" PRIu32
            ",%" PRIu32 ",%u,%u,%u,%" PRIu32 "]", i ? "," : "", i + 1U, (assigned >> i) & 1U,
            u[0], u[1], u[2], u[3], u[4], u[5], u[6], u[7], u[8], u[9], u[10], u[11],
            observed_age(now, node->last_status_ms, node->status_replies), node->status_replies,
            (unsigned)node->fault_flags, (unsigned)node->temperature_fault_flags, (unsigned)node->can_health,
            node->hit_event_count);
        if (n < 0 || (size_t)n >= capacity - len) return -1;
        len += n;
    }
    int n = snprintf(json + len, capacity - len, "],\"p\":[");
    if (n < 0 || (size_t)n >= capacity - len) return -1;
    len += n;
    for (unsigned i = 0; i < POWER_QUERY_COUNT; ++i) {
        n = snprintf(json + len, capacity - len, "%s[%" PRIu32 ",%" PRIu32 "]", i ? "," : "",
            observed_age(now, power.query_last_ms[i], power.query_replies[i]), power.query_replies[i]);
        if (n < 0 || (size_t)n >= capacity - len) return -1;
        len += n;
    }
    n = snprintf(json + len, capacity - len,
        "],\"bmc\":[%u,%" PRIu32 ",%d,%u,%d,%u,%u,%u,%u,%u,%u,%u]}",
        battery_online, observed_age(now, battery.last_data_ms, battery.data_seen),
        (int)battery.current_ma, (unsigned)battery.voltage_mv, (int)battery.temperature_half_c,
        (unsigned)battery.soh_half_pct, (unsigned)battery.soc_pct, (unsigned)battery.state,
        (unsigned)battery.low_soc, (unsigned)battery.quality, (unsigned)battery.fault_seen,
        (unsigned)battery.fault_mask);
    return n < 0 || (size_t)n >= capacity - len ? -1 : len + n;
}
#endif

static void init_can_serial(void)
{
    uint8_t factory_mac[6];
    uint8_t hash[32];
    size_t hash_len;
    /* ESP-IDF initializes PSA Crypto before app_main. */
    if (esp_efuse_mac_get_default(factory_mac) == ESP_OK &&
        psa_hash_compute(PSA_ALG_SHA_256, factory_mac, sizeof(factory_mac), hash,
                         sizeof(hash), &hash_len) == PSA_SUCCESS) {
        APP_RefereeCan_SetHashedSerial(hash);
        RobotOta_SetSerial(hash);
    } else {
        ESP_LOGE(TAG, "Cannot compute ESP32 hashed serial");
    }
}

void app_main(void)
{
    const char *firmware_version = esp_app_get_description()->version;
    ESP_LOGI(TAG, "Firmware version: %s", firmware_version);
    const esp_reset_reason_t reset_reason = esp_reset_reason();
    RobotOta_PrepareTrial();
    board_button_init();
    const bool button_held = gpio_get_level(BOARD_BUTTON_GPIO) == BOARD_BUTTON_ACTIVE_LEVEL;
    esp_err_t storage = nvs_flash_init();
    if (storage != ESP_OK)
        ESP_LOGE(TAG, "NVS unavailable: %s; RAM business/network continue, persistence cannot be guaranteed",
                 esp_err_to_name(storage));
    s_wifi_profile = RobotOta_BootWifiProfile(button_held ? 2U : 0U);
    s_fault_led_active = fault_led_for_reset(reset_reason);
    s_status_rgb_mutex = xSemaphoreCreateMutex();
    configASSERT(s_status_rgb_mutex != NULL);
    status_rgb_init();
    status_rgb_set_profile(s_wifi_profile);
    xTaskCreate(status_rgb_task, "status_rgb", 2048, NULL, 2, NULL);
    if (s_fault_led_active) ESP_LOGE(TAG, "Previous boot fault: reset reason=%d", (int)reset_reason);

    esp_err_t network = esp_netif_init();
    if (network == ESP_OK) network = esp_event_loop_create_default();

    load_assignment();
    esp_err_t mac = esp_read_mac(s_device_mac, ESP_MAC_WIFI_STA);
    if (network == ESP_OK) network = mac;

    s_status_mutex = xSemaphoreCreateMutex();
    s_referee_mutex = xSemaphoreCreateMutex();
    s_event_queue = xQueueCreate(EVENT_QUEUE_LENGTH, sizeof(pending_event_t));
    s_downlink_queue = xQueueCreate(4, sizeof(downlink_command_t));
    s_persist_request = xQueueCreate(1, sizeof(referee_persist_t));
    s_persist_ack = xQueueCreate(1, sizeof(referee_persist_t));
    s_events = xEventGroupCreate();
    s_reliable_mutex = xSemaphoreCreateMutex();
    s_completed_mutex = xSemaphoreCreateMutex();
    s_identity_mutex = xSemaphoreCreateMutex();
    configASSERT(s_status_mutex != NULL && s_referee_mutex != NULL && s_event_queue != NULL &&
                 s_downlink_queue != NULL && s_events != NULL &&
                 s_persist_request != NULL && s_persist_ack != NULL &&
                 s_reliable_mutex != NULL && s_completed_mutex != NULL &&
                 s_identity_mutex != NULL);

    bool startup_ok = true;
    uint32_t expected_tasks = (1U << OTA_TASK_WIFI) | (1U << OTA_TASK_UDP_TX) |
                              (1U << OTA_TASK_UDP_RX) | (1U << OTA_TASK_DOWNLINK);
#if !CONFIG_ROBOT_OTA_BENCH_UART && !defined(REFEREE_FSK_OTA_BENCH)
    const bool uart_ready = uart_reservation_start();
#endif
    APP_RefereeCan_Init(firmware_version);
    PowerClient_StartUart();
    init_can_serial();
    RefereeMatch_Init(&(l431_link_callbacks_t){
        .on_status = referee_on_status,
        .on_event = referee_on_event,
        .on_threshold = referee_on_threshold,
    });
    RefereeMatch_BeginStartup(0U);
    s_local_match_active = true;
    robot_network_set_status(ROBOT_HP_MAX, true, true);
    ESP_LOGW(TAG, "Match starts after 10 s boot warm-up; emergency=%u; START interval=%u ms",
             (unsigned)REFEREE_EMERGENCY_MODE,
             REFEREE_EMERGENCY_MODE ? (unsigned)REFEREE_START_INTERVAL_MS : 0U);
#if !CONFIG_ROBOT_TEST_MODE
    expected_tasks |= 1U << OTA_TASK_CAN;
    CommSelftest_Init();
    const bool can_ready = BSP_Can_Init();
    if (can_ready) APP_RefereeCan_SendFirmwareVersion();
    startup_ok = xTaskCreate(referee_can_task, "referee_can", 6144, NULL, 5, NULL) == pdPASS && can_ready;
#endif
#ifdef REFEREE_FSK_OTA_BENCH
    startup_ok = FskOta_Start() && startup_ok;
#elif !CONFIG_ROBOT_OTA_BENCH_UART
    expected_tasks |= 1U << OTA_TASK_UART;
    startup_ok = uart_ready &&
        xTaskCreate(controller_uart_task, "controller_uart", 2048, NULL, 5, NULL) == pdPASS && startup_ok;
#endif
    xbox_ble_start();
    /* Local CAN/button/LED/control paths run before Wi-Fi initialization. */
    if (network == ESP_OK) network = wifi_start();
    if (network == ESP_OK)
        startup_ok = xTaskCreate(wifi_profile_task, "wifi_profile", 3072, NULL, 4, NULL) == pdPASS && startup_ok;
    else
        ESP_LOGE(TAG, "Wi-Fi unavailable: %s; local tasks continue", esp_err_to_name(network));
    startup_ok = xTaskCreate(robot_send_task, "robot_udp", 3072, NULL, 4, NULL) == pdPASS && startup_ok;
    startup_ok = xTaskCreate(robot_receive_task, "robot_udp_rx", 3072, NULL, 4, NULL) == pdPASS && startup_ok;
    startup_ok = xTaskCreate(downlink_command_task, "robot_downlink", 3072, NULL, 4, NULL) == pdPASS && startup_ok;
    RobotOta_Start(storage == ESP_OK, startup_ok && network == ESP_OK, expected_tasks);
#if CONFIG_ROBOT_TEST_MODE
    xTaskCreate(robot_test_task, "robot_test", 3072, NULL, 4, NULL);
    ESP_LOGI(TAG, "Simulated match-data test mode enabled");
#endif
}
