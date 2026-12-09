#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "sdkconfig.h"

typedef enum {
    OTA_TASK_CAN, OTA_TASK_WIFI, OTA_TASK_UART, OTA_TASK_UDP_TX,
    OTA_TASK_UDP_RX, OTA_TASK_DOWNLINK, OTA_TASK_COUNT
} robot_ota_task_t;

#if CONFIG_ROBOT_OTA_ENABLE
bool RobotOta_PrepareTrial(void);
uint8_t RobotOta_BootWifiProfile(uint8_t power_on_profile);
void RobotOta_SetConnectedWifiProfile(uint8_t profile);
void RobotOta_TaskProgress(robot_ota_task_t task);
void RobotOta_SetSerial(const uint8_t serial[8]);
void RobotOta_Start(bool storage_ok, bool startup_ok, uint32_t expected_tasks);
#else
static inline bool RobotOta_PrepareTrial(void) { return false; }
static inline uint8_t RobotOta_BootWifiProfile(uint8_t power_on_profile) { return power_on_profile; }
static inline void RobotOta_SetConnectedWifiProfile(uint8_t profile) { (void)profile; }
static inline void RobotOta_TaskProgress(robot_ota_task_t task) { (void)task; }
static inline void RobotOta_SetSerial(const uint8_t serial[8]) { (void)serial; }
static inline void RobotOta_Start(bool storage_ok, bool startup_ok, uint32_t expected_tasks)
{
    (void)storage_ok; (void)startup_ok; (void)expected_tasks;
}
#endif
