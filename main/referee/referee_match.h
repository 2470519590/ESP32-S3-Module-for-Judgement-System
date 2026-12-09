#pragma once
#include "l431_link.h"

/* DTO/callback types retain their old names for UDP compatibility. No UART. */
void RefereeMatch_Init(const l431_link_callbacks_t *callbacks);
/* 初始化后立即执行一次，不依赖网络；服务器START另受应急10秒限制。 */
void RefereeMatch_PowerOn(uint32_t now);
void RefereeMatch_BeginStartup(uint32_t now);
uint8_t RefereeMatch_IsWarmingUp(void);
uint8_t RefereeMatch_IsAlive(void);
void RefereeMatch_SetPaused(uint8_t paused,uint32_t now);
uint8_t RefereeMatch_IsPaused(void);
void RefereeMatch_Task(uint32_t now);
uint8_t RefereeMatch_Command(uint8_t command, uint16_t value, uint8_t node,
                             uint8_t profile, uint32_t threshold, uint32_t now);
void RefereeMatch_AckEvent(l431_event_t event, uint8_t sequence);
void RefereeMatch_ForcePower(uint8_t enabled);
typedef struct {
    uint32_t overheat_damage;
    uint16_t heat;
    uint8_t shooting_allowed;
} referee_match_diagnostics_t;
extern referee_match_diagnostics_t referee_match_diagnostics;
