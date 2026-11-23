#include "bsp_can.h"
#include "driver/twai.h"
#include "esp_log.h"
#include <string.h>

#define CAN_RESTART_DELAY_MS 100U

/* IDF 6.0.2's pointer-queue driver can assert after an enqueued frame has
 * already completed in the ISR. The official copy-queue driver shares a
 * spinlock between task/ISR TX transitions. See records/can_wifi_stress. */
static twai_handle_t node;
static uint8_t recovery_pending;
static uint32_t recovery_attempt_ms;
BSP_CanDiagnostics_t bsp_can_diagnostics;
uint8_t BSP_Can_Init(void)
{
    twai_general_config_t general = TWAI_GENERAL_CONFIG_DEFAULT(GPIO_NUM_15, GPIO_NUM_16, TWAI_MODE_NORMAL);
    general.tx_queue_len = 31; /* One hardware frame + 31 queued = 32 total. */
    general.rx_queue_len = BSP_CAN_RX_QUEUE_LEN;
    /* APB 80 MHz / (10 * (1 + 13 + 2)) = 500 kbit/s, 87.5% sample point. */
    const twai_timing_config_t timing = {.brp=10, .tseg_1=13, .tseg_2=2, .sjw=1, .triple_sampling=false};
    const twai_filter_config_t filter = TWAI_FILTER_CONFIG_ACCEPT_ALL();
    esp_err_t err = twai_driver_install_v2(&general, &timing, &filter, &node);
    if (err == ESP_OK) err = twai_start_v2(node);
    bsp_can_diagnostics.ready = err == ESP_OK;
    ESP_LOGI("referee_can", "TWAI copy queue TX=15 RX=16 500 kbit/s: %s", esp_err_to_name(err));
    return bsp_can_diagnostics.ready;
}
void BSP_Can_Task(uint32_t now_ms)
{
    twai_status_info_t status;
    if (!bsp_can_diagnostics.ready || twai_get_status_info_v2(node, &status) != ESP_OK) return;
    bsp_can_diagnostics.error_count = status.bus_error_count;
    bsp_can_diagnostics.rx_drop_count = status.rx_missed_count + status.rx_overrun_count;
    bsp_can_diagnostics.tx_failed_count = status.tx_failed_count;
    bsp_can_diagnostics.arbitration_lost_count = status.arb_lost_count;
    bsp_can_diagnostics.last_error_code = status.state;

    if (status.state == TWAI_STATE_BUS_OFF && !recovery_pending) {
        recovery_pending = 1;
        recovery_attempt_ms = now_ms - CAN_RESTART_DELAY_MS;
        bsp_can_diagnostics.bus_off_count++;
        ESP_LOGW("referee_can", "Bus-Off detected: TEC=%u REC=%u",
                 (unsigned)status.tx_error_counter, (unsigned)status.rx_error_counter);
    }
    if (!recovery_pending || (uint32_t)(now_ms - recovery_attempt_ms) < CAN_RESTART_DELAY_MS) return;

    if (status.state == TWAI_STATE_BUS_OFF) {
        recovery_attempt_ms = now_ms;
        esp_err_t err = twai_initiate_recovery_v2(node);
        if (err == ESP_OK) {
            ESP_LOGI("referee_can", "CAN recovery started; pending TX discarded");
        } else {
            bsp_can_diagnostics.recovery_error_count++;
            ESP_LOGE("referee_can", "Bus-Off recovery failed: %s", esp_err_to_name(err));
        }
    } else if (status.state == TWAI_STATE_STOPPED) {
        esp_err_t err = twai_start_v2(node);
        if (err == ESP_OK) {
            recovery_pending = 0;
            bsp_can_diagnostics.recovery_count++;
            ESP_LOGI("referee_can", "CAN recovery complete; business polling/retries resume");
        } else {
            recovery_attempt_ms = now_ms;
            bsp_can_diagnostics.recovery_error_count++;
            ESP_LOGE("referee_can", "CAN restart failed: %s", esp_err_to_name(err));
        }
    }
}
uint8_t BSP_Can_TxIdle(void)
{
    twai_status_info_t status;
    return bsp_can_diagnostics.ready && twai_get_status_info_v2(node, &status) == ESP_OK &&
           status.state == TWAI_STATE_RUNNING && status.msgs_to_tx == 0;
}
uint8_t BSP_Can_Send(uint16_t id, const uint8_t *data, uint8_t dlc)
{
    twai_status_info_t status;
    if (!bsp_can_diagnostics.ready) return 0;
    if (twai_get_status_info_v2(node, &status) != ESP_OK || status.state != TWAI_STATE_RUNNING) {
        bsp_can_diagnostics.tx_error_count++; return 0;
    }
    /* No peer at startup: an unacknowledged frame must not occupy the hardware
     * forever in error-passive state. Queries repeat periodically; commands
     * retain their existing application ACK/retry and HIT deduplication. */
    twai_message_t message = {.identifier=id, .data_length_code=dlc, .ss=1};
    if (dlc) memcpy(message.data, data, dlc);
    esp_err_t err = twai_transmit_v2(node, &message, 0);
    if (err != ESP_OK) { bsp_can_diagnostics.tx_error_count++; return 0; }
    bsp_can_diagnostics.tx_count++;
    return 1;
}
uint8_t BSP_Can_Read(BSP_CanFrame_t *frame)
{
    if (!bsp_can_diagnostics.ready) return 0;
    twai_message_t message;
    for (unsigned read = 0; read < BSP_CAN_RX_QUEUE_LEN &&
         twai_receive_v2(node, &message, 0) == ESP_OK; read++) {
        if (message.extd || message.rtr || message.data_length_code > 8) continue;
        frame->standard_id = (uint16_t)message.identifier;
        frame->dlc = message.data_length_code;
        memcpy(frame->data, message.data, frame->dlc);
        bsp_can_diagnostics.rx_count++;
        return 1;
    }
    return 0;
}
uint8_t BSP_Can_GetHealth(void)
{
    twai_status_info_t s;
    if (!bsp_can_diagnostics.ready || twai_get_status_info_v2(node, &s) != ESP_OK) return 0;
    return (s.tx_error_counter >= 96 || s.rx_error_counter >= 96 ? 1 : 0) |
           (s.tx_error_counter >= 128 || s.rx_error_counter >= 128 ? 2 : 0) |
           (s.state != TWAI_STATE_RUNNING ? 4 : 0);
}
