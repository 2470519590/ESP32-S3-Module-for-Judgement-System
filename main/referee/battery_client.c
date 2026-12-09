#include "battery_client.h"

#define BMC_DATA_TIMEOUT_MS 1000U
#define BMC_START_RETRY_MS 1000U

BatteryClientState battery_client;
static uint8_t want_reports;
static uint32_t next_start_ms;

void BatteryClient_Init(void)
{
    battery_client = (BatteryClientState){
        .current_ma = INT16_MIN, .temperature_half_c = INT8_MIN,
        .soh_half_pct = UINT8_MAX, .soc_pct = UINT8_MAX,
    };
    want_reports = 1;
    next_start_ms = 0;
}

uint8_t BatteryClient_OnFrame(const BSP_CanFrame_t *frame, uint32_t now)
{
    const uint8_t *d = frame->data;
    if (frame->standard_id == BMC_FAULT_ID) {
        if (frame->dlc == 1U) {
            battery_client.fault_mask = d[0];
            battery_client.fault_seen = 1U;
        }
        return 1U;
    }
    if (frame->standard_id != BMC_TELEMETRY_ID) return 0U;
    if (frame->dlc == 8U) {
        const int32_t current = (int32_t)d[0] + ((int32_t)d[1] << 8);
        battery_client.current_ma = (int16_t)(current >= 32768 ? current - 65536 : current);
        battery_client.state = d[2] & 3U;
        battery_client.low_soc = (d[2] >> 2) & 1U;
        battery_client.voltage_mv = d[3] ? (uint16_t)(2500U + 100U * d[3]) : 0U;
        battery_client.temperature_half_c = (int8_t)(d[4] >= 128U ? (int)d[4] - 256 : d[4]);
        battery_client.soh_half_pct = d[5];
        battery_client.soc_pct = d[6];
        battery_client.quality = d[7];
        battery_client.data_seen = 1U;
        battery_client.last_data_ms = now;
    }
    return 1U;
}

uint8_t BatteryClient_IsOnline(uint32_t now)
{
    return battery_client.data_seen && (uint32_t)(now - battery_client.last_data_ms) < BMC_DATA_TIMEOUT_MS;
}

uint8_t BatteryClient_ReportControl(uint8_t mode, uint32_t now)
{
    if (mode > BMC_REPORT_ONCE) return 0U;
    const uint8_t queued = BSP_Can_Send(BMC_REPORT_CONTROL_ID, &mode, 1U);
    if (mode == BMC_REPORT_START || (mode == BMC_REPORT_STOP && queued)) {
        want_reports = mode == BMC_REPORT_START;
        next_start_ms = now + BMC_START_RETRY_MS;
    }
    return queued;
}

uint8_t BatteryClient_SendReserved(const uint8_t payload[4])
{
    return BSP_Can_Send(BMC_RESERVED_CONTROL_ID, payload, 4U);
}

void BatteryClient_Task(uint32_t now)
{
    if (want_reports && !BatteryClient_IsOnline(now) && (int32_t)(now - next_start_ms) >= 0)
        (void)BatteryClient_ReportControl(BMC_REPORT_START, now);
}

void BatteryClient_Pause(void)
{
    if (want_reports) {
        const uint8_t mode = BMC_REPORT_STOP;
        (void)BSP_Can_Send(BMC_REPORT_CONTROL_ID, &mode, 1U);
    }
}

void BatteryClient_Resume(uint32_t now)
{
    if (want_reports) {
        (void)BatteryClient_ReportControl(BMC_REPORT_START, now);
    }
}
