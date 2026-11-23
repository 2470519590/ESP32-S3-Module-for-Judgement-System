/* The current armor firmware owns P04 in its local Flash. This adapter keeps
 * monitor invalidation used by the CAN parser, without periodic writes. */
#include "app_armor_threshold.h"
#include <string.h>
APP_ArmorThresholdMonitor_t armor_threshold_monitor;
void APP_ArmorThreshold_Init(void) { memset(&armor_threshold_monitor, 0, sizeof(armor_threshold_monitor)); }
uint8_t APP_ArmorThreshold_Configure(uint8_t node, uint8_t profile, uint32_t value)
{ (void)node; (void)profile; (void)value; return 1; }
uint8_t APP_ArmorThreshold_SetMotion(uint8_t motion, uint32_t now)
{ (void)now; armor_threshold_monitor.motion = (APP_MotionState_t)motion; return 1; }
void APP_ArmorThreshold_Task(uint32_t now) { (void)now; }
void APP_ArmorThreshold_Invalidate(uint8_t node)
{ if (node && node <= 4) { armor_threshold_monitor.applied[node-1]=0; armor_threshold_monitor.applied_mask &= (uint8_t)~(1U << (node-1)); } }
void APP_ArmorThreshold_OnAck(uint8_t node, const uint8_t data[8])
{
    if (!node || node > 4 || data[0] != 4 || data[1] || data[7]) return;
    armor_threshold_monitor.applied[node-1] = data[2] | (uint32_t)data[3]<<8 | (uint32_t)data[4]<<16 | (uint32_t)data[5]<<24;
}
