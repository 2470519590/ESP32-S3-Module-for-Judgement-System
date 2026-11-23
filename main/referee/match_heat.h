#pragma once
#include <stdint.h>

/* 比赛热量只属于ESP主控；枪管不参与这些规则。时间单位ms。 */
typedef struct {
    uint32_t heat, penalties;
    uint32_t cool_at, overheat_since;
    uint8_t overheat;
} match_heat_t;
void MatchHeat_Reset(match_heat_t *state, uint32_t now);
void MatchHeat_Update(match_heat_t *state, uint32_t now);
void MatchHeat_AddShots(match_heat_t *state, uint32_t shots, uint32_t now);
