#pragma once

#include "bsp_can.h"

enum {
    BMC_FAULT_ID = 0x351,
    BMC_REPORT_CONTROL_ID = 0x370,
    BMC_TELEMETRY_ID = 0x371,
    BMC_RESERVED_CONTROL_ID = 0x372,
    BMC_REPORT_STOP = 0,
    BMC_REPORT_START = 1,
    BMC_REPORT_ONCE = 2,
};

typedef struct {
    uint32_t last_data_ms;
    int16_t current_ma;           /* INT16_MIN: invalid; discharge is positive. */
    uint16_t voltage_mv;          /* Zero: invalid. */
    int8_t temperature_half_c;    /* INT8_MIN: invalid. */
    uint8_t state, low_soc;
    uint8_t soh_half_pct, soc_pct; /* 0xFF: invalid. */
    uint8_t quality, fault_mask;
    uint8_t data_seen, fault_seen;
} BatteryClientState;

extern BatteryClientState battery_client;

/* Called within the CAN task / referee mutex. */
void BatteryClient_Init(void);
uint8_t BatteryClient_OnFrame(const BSP_CanFrame_t *frame, uint32_t now);
uint8_t BatteryClient_IsOnline(uint32_t now);
void BatteryClient_Task(uint32_t now);
void BatteryClient_Resume(uint32_t now);
void BatteryClient_Pause(void);
uint8_t BatteryClient_ReportControl(uint8_t mode, uint32_t now);
uint8_t BatteryClient_SendReserved(const uint8_t payload[4]);
