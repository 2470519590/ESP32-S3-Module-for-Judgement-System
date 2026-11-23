#include "match_heat.h"

enum {HEAT_LIMIT = 200, HEAT_PER_SHOT = 10, COOL_PERIOD_MS = 100};

void MatchHeat_Reset(match_heat_t *s, uint32_t now)
{
    *s = (match_heat_t){.cool_at=now};
}
static void AccountOverheat(match_heat_t *s, uint32_t now)
{
    if (!s->overheat) return;
    uint32_t seconds = (uint32_t)(now - s->overheat_since) / 1000U;
    s->penalties += seconds;
    s->overheat_since += seconds * 1000U;
}
void MatchHeat_Update(match_heat_t *s, uint32_t now)
{
    uint32_t ticks = (uint32_t)(now - s->cool_at) / COOL_PERIOD_MS;
    /* 延迟调度时按原100ms时基补算，不用当前任务循环次数代替时间。 */
    if (s->overheat && ticks > s->heat - HEAT_LIMIT) {
        uint32_t below_at = s->cool_at + (s->heat - HEAT_LIMIT + 1U) * COOL_PERIOD_MS;
        AccountOverheat(s, below_at);
        s->overheat = 0; /* 不足一秒丢弃，不跨两段超热拼接。 */
    }
    s->heat = ticks < s->heat ? s->heat - ticks : 0U;
    s->cool_at += ticks * COOL_PERIOD_MS;
    AccountOverheat(s, now);
}
void MatchHeat_AddShots(match_heat_t *s, uint32_t shots, uint32_t now)
{
    MatchHeat_Update(s, now);
    s->heat += shots * HEAT_PER_SHOT;
    if (!s->overheat && s->heat >= HEAT_LIMIT) {
        s->overheat = 1;
        s->overheat_since = now;
    }
}
