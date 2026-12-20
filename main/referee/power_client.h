#pragma once
#include "bsp_can.h"

/* Indices match the six periodic queries: probe, fault, status, chassis, accessory, buffer. */
#define POWER_QUERY_COUNT 6U

typedef struct {
    uint32_t last_rx_ms, replies, tx_failed;
    uint32_t query_replies[POWER_QUERY_COUNT], query_last_ms[POWER_QUERY_COUNT];
    uint16_t voltage_mv[2], current_ma[2];
    uint32_t power_mw[2];
    uint16_t limit_w, capacity_dj, energy_dj;
    uint8_t status[8], fault[8], seen;
    uint8_t robot_ack_state, robot_ack_valid;
    uint8_t parameter_pending, parameter_result, parameter_sequence;
    uint32_t parameter_actual;
    uint8_t outputs_mask, outputs_value, outputs_pending, outputs_result;
    uint8_t outputs_actual, outputs_sequence;
    uint32_t reboot_count;
    /* bit0/1电流阈值，bit2/3功率控制使能，bit4动态允许功率，bit5应急模式08。 */
    uint8_t config_pending_mask, config_failed_mask;
    uint32_t query_retries, query_recovered, query_unanswered;
} power_client_state_t;
extern power_client_state_t power_client;
void PowerClient_Init(void);
#ifdef ESP_PLATFORM
void PowerClient_StartUart(void);
#endif
uint8_t PowerClient_OnFrame(const BSP_CanFrame_t *frame, uint32_t now);
void PowerClient_SetBusVoltage(uint16_t millivolts);
void PowerClient_Task(uint32_t now);
void PowerClient_Resume(uint32_t now);
void PowerClient_SetRobotState(uint8_t state);
uint8_t PowerClient_Online(uint32_t now);
/* 配置02/06/07/08保存ESP期望值，首次接入/电管复位后重发；ACK读回实际值。
 * 其他一次性动作仍只允许一个未完成事务，不自动清过流或重置缓冲。 */
uint8_t PowerClient_SetParameter(uint8_t parameter, uint8_t channel, uint32_t value);
/* 最新输出意图替换旧事务；不占用参数写入通道，不等待节点在线。 */
void PowerClient_RequestOutputs(uint8_t mask, uint8_t values);
void PowerClient_RetryOutputs(void);
void PowerClient_SetLimit(uint32_t milliwatts);
