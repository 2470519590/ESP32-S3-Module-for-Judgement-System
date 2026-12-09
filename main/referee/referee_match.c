#include "referee_match.h"
#include "app_referee_can.h"
#include "app_armor_threshold.h"
#include "power_client.h"
#include "power_rules.h"
#include "power_config.h"
#include "match_heat.h"
#include "match_config.h"
#include <string.h>

static l431_link_callbacks_t cb;
static uint16_t hp;
static uint8_t started, alive, shoot, combat, sequence;
static uint8_t force_off, ended;
static match_heat_t thermal;
static uint32_t consumed_penalties;
static uint32_t last_start;
static uint8_t paused, warming_up;
static uint32_t startup_at;
static uint32_t paused_at;
referee_match_diagnostics_t referee_match_diagnostics;
static uint32_t last_shot_at, last_shots, status_at;
static uint32_t hits[4];
static uint8_t uids[4][12];
typedef struct { l431_event_t type; uint8_t seq; uint32_t due; uint8_t sent; } match_event_t;
static match_event_t events[8];
static uint8_t head, tail;
static void permission(void);
static void outputs(void)
{
    if (REFEREE_EMERGENCY_MODE) {
        PowerClient_RequestOutputs(3U, alive ? 3U : 0U);
        return;
    }
    /* 死亡/禁射关非底盘；功率瘫痪由L431独立关闭底盘。强制关电两路关闭。 */
    uint8_t value = force_off == 1U ? 0U : force_off == 2U ? 3U :
                    ended || (started && !alive) ? 1U : 3U;
    PowerClient_RequestOutputs(3U, value);
}
void RefereeMatch_ForcePower(uint8_t enabled)
{
    if (REFEREE_EMERGENCY_MODE) return;
    force_off = enabled ? 2U : 1U;
    permission();
    /* 显式重试允许在清除过流之后重新申请，不能把失败ACK当成功。 */
    PowerClient_RetryOutputs();
}
/* Diagnostic only: expose queue saturation instead of hiding lost events. */
uint32_t referee_match_event_drops;

static uint8_t emit(l431_event_t type)
{
    uint8_t next = (head + 1) % 8;
    uint8_t reliable = type == L431_EVENT_DEATH || type == L431_EVENT_REVIVE ||
                       type == L431_EVENT_REVIVE_REQUEST;
    if (next == tail || (!reliable && (next + 1) % 8 == tail)) {
        referee_match_event_drops++; return 0;
    }
    events[head] = (match_event_t){.type = type, .seq = sequence++};
    if (sequence == 0xFFU) sequence = 0; /* 0xFF is reserved by UDP test events. */
    head = next;
    return 1;
}
void RefereeMatch_AckEvent(l431_event_t type, uint8_t seq)
{
    if (tail != head && events[tail].type == type && events[tail].seq == seq)
        tail = (tail + 1) % 8;
}
static void cancel_revive_request(void)
{
    /* A request belongs to the current death, not to the next round. Keep
     * queued historical death/revive notifications, remove only approvals
     * that can no longer be acted on. Compact in FIFO order, including wrap. */
    uint8_t write = tail;
    for (uint8_t read = tail; read != head; read = (read + 1U) % 8U) {
        if (events[read].type == L431_EVENT_REVIVE_REQUEST) continue;
        events[write] = events[read];
        write = (write + 1U) % 8U;
    }
    head = write;
}
static void permission(void)
{
    uint8_t desired = started && alive && force_off != 1U;
    if (shoot != desired) {
        shoot = desired;
        (void)emit(shoot ? L431_EVENT_SHOOT_ENABLED : L431_EVENT_SHOOT_DISABLED);
    }
    PowerClient_SetRobotState(!started ? 0 : alive ? 1 : 2);
    referee_match_diagnostics.shooting_allowed = desired;
    outputs();
}
static void stop_combat(void)
{
    if (combat) { combat = 0; (void)emit(L431_EVENT_COMBAT_END); }
}
static void dead(uint32_t now)
{
    if (!alive) return;
    if (force_off == 2U) force_off = 0U;
    stop_combat();
    (void)now; hp = 0; alive = 0;
    (void)emit(L431_EVENT_DEATH);
    permission();
}
void RefereeMatch_Init(const l431_link_callbacks_t *callbacks)
{
    cb = *callbacks;
    hp = 0;
    started = alive = shoot = combat = sequence = 0;
    head = tail = 0;
    force_off = ended = 0;
    MatchHeat_Reset(&thermal, 0); consumed_penalties = 0;
    last_start = 0;
    paused=0;paused_at=0;warming_up=0;
    referee_match_diagnostics = (referee_match_diagnostics_t){0};
    last_shot_at = last_shots = status_at = 0;
    referee_match_event_drops = 0;
    memset(hits, 0, sizeof(hits)); memset(uids, 0, sizeof(uids));
}
static void Start(uint32_t now)
{
    cancel_revive_request();
    ended = 0; started = alive = 1; hp = 300;
    if (force_off == 2U) force_off = 0U;
    MatchHeat_Reset(&thermal, now); consumed_penalties = 0;
    referee_match_diagnostics.overheat_damage = 0;
    combat = 0; last_shots = referee_can_monitor.shot_count;
    /* 刷新本局基线，不把尚未消费的上局HIT留到新局扣血。 */
    for (unsigned i=0; i<4; i++) {
        memcpy(uids[i], referee_can_monitor.armor_nodes[i].uid, 12);
        hits[i] = referee_can_monitor.armor_nodes[i].hit_event_count;
    }
    last_start = now;
    permission();
}
void RefereeMatch_PowerOn(uint32_t now)
{
    Start(now);
}
void RefereeMatch_BeginStartup(uint32_t now)
{
    startup_at = now;
    warming_up = 1;
    hp = 300;
    alive = 1;
    permission();
    (void)PowerClient_SetParameter(6U, 0U, 0U);
}
uint8_t RefereeMatch_IsWarmingUp(void) { return warming_up; }
uint8_t RefereeMatch_IsAlive(void) { return alive; }
uint8_t RefereeMatch_IsPaused(void){return paused;}
void RefereeMatch_SetPaused(uint8_t value,uint32_t now)
{
    if(!!value==paused)return;
    if(value){paused=1;paused_at=now;return;}
    uint32_t delta=now-paused_at;
    thermal.cool_at+=delta;
    if(thermal.overheat)thermal.overheat_since+=delta;
    last_shot_at+=delta;last_start+=delta;
    for(unsigned i=tail;i!=head;i=(i+1U)%8U)if(events[i].sent)events[i].due+=delta;
    last_shots=referee_can_monitor.shot_count;
    for(unsigned i=0;i<4;i++){
        memcpy(uids[i],referee_can_monitor.armor_nodes[i].uid,12);
        hits[i]=referee_can_monitor.armor_nodes[i].hit_event_count;
    }
    paused=0;
}
uint8_t RefereeMatch_Command(uint8_t command, uint16_t value, uint8_t node,
                             uint8_t profile, uint32_t threshold, uint32_t now)
{
    if((paused || warming_up) && command!=0xC8)return REFEREE_COMMAND_IGNORED;
    switch (command) {
    case 0xC1:
        if (REFEREE_EMERGENCY_MODE && (uint32_t)(now-last_start)<REFEREE_START_INTERVAL_MS)
            return REFEREE_COMMAND_IGNORED;
        Start(now);
        return 0;
    case 0xC2:
        if (REFEREE_EMERGENCY_MODE) return REFEREE_COMMAND_IGNORED;
        cancel_revive_request(); stop_combat(); started = 0; ended = 1;
        if (force_off == 2U) force_off = 0U;
        break;
    case 0xC3:
        if (REFEREE_EMERGENCY_MODE) return REFEREE_COMMAND_IGNORED;
        if (value > 300 || (!alive && value != 0)) return 1;
        if (!value) dead(now); else hp = value;
        break;
    case 0xC4:
        /* 第8章不采用黄牌扣血及三次自动判负。 */
        return 1;
    case 0xC7:
        /* 赛事规则5.4：无局内复活，保留旧命令码并明确拒绝。 */
        return 1;
    case 0xC8:
        if (value > 2) return 1;
        APP_RefereeCan_RequestGunNetworkProfile((uint8_t)value); break;
    case 0xC9:
        /* Current armor owns persistent P04; old dynamic profile writes are retired. */
        (void)node; (void)profile; (void)threshold; return 1;
    default: return 1;
    }
    permission();
    return 0;
}
void RefereeMatch_Task(uint32_t now)
{
    if (warming_up) {
        if ((uint32_t)(now - startup_at) < 10000U || paused) goto status_only;
        warming_up = 0;
        Start(now); /* Snapshot the warm-up counters; never replay them. */
        (void)PowerClient_SetParameter(6U, 0U, REFEREE_CHASSIS_POWER_CONTROL);
    }
    if (paused) return;
    if (referee_can_monitor.shot_count != last_shots) {
        uint32_t shots = referee_can_monitor.shot_count - last_shots;
        last_shots = referee_can_monitor.shot_count;
        if (started && alive) {
            MatchHeat_AddShots(&thermal, shots, now);
            last_shot_at = now;
            if (!combat) { combat = 1; (void)emit(L431_EVENT_ATTACK); }
        }
    }
    if (started && alive) {
        MatchHeat_Update(&thermal, now);
        uint32_t delta = thermal.penalties - consumed_penalties;
        consumed_penalties = thermal.penalties;
        uint32_t damage = REFEREE_EMERGENCY_MODE ? 0U : delta * 10U;
        if (damage) {
            referee_match_diagnostics.overheat_damage += damage < hp ? damage : hp;
            if (damage >= hp) dead(now); else hp -= (uint16_t)damage;
        }
        if (alive && !REFEREE_EMERGENCY_MODE) PowerClient_SetLimit(PowerRules_Limit(hp, (uint16_t)thermal.heat));
    }
    referee_match_diagnostics.heat = (uint16_t)thermal.heat;
    if (combat && (uint32_t)(now - last_shot_at) >= 800U) stop_combat();
    uint8_t previous_uids[4][12];
    uint32_t previous_hits[4];
    memcpy(previous_uids, uids, sizeof(uids));
    memcpy(previous_hits, hits, sizeof(hits));
    for (unsigned i = 0; i < 4; i++) {
        APP_ArmorNodeMonitor_t *m = &referee_can_monitor.armor_nodes[i];
        if (memcmp(uids[i], m->uid, 12)) {
            /* A UID can move to another NodeID. Keep its consumed counter,
             * otherwise its historical hits are deducted again in the new slot. */
            uint32_t consumed = 0;
            for (unsigned j = 0; j < 4; j++)
                if (!memcmp(previous_uids[j], m->uid, 12)) { consumed = previous_hits[j]; break; }
            memcpy(uids[i], m->uid, 12); hits[i] = consumed;
        }
        if (m->hit_event_count < hits[i]) hits[i] = m->hit_event_count;
        while (hits[i] != m->hit_event_count) {
            hits[i]++;
            if (started && alive) {
                (void)emit(L431_EVENT_HIT);
                if (hp <= 20) dead(now); else hp -= 20;
            }
        }
    }
    if (tail != head && (!events[tail].sent || (int32_t)(now - events[tail].due) >= 0)) {
        match_event_t e = events[tail];
        /* 未确认的事件按原有周期重发，直到上报任务确认已保存。 */
        events[tail].due = now + 100U;
        events[tail].sent = 1;
        if (cb.on_event) cb.on_event(e.type, e.seq, cb.context);
        if (e.type != L431_EVENT_DEATH && e.type != L431_EVENT_REVIVE &&
            e.type != L431_EVENT_REVIVE_REQUEST) tail = (tail + 1) % 8;
    }
status_only:
    if ((uint32_t)(now - status_at) < 100U) return;
    status_at = now;
    uint8_t mask = referee_can_monitor.gun_online ? 1 : 0;
    for (unsigned i = 0; i < 4; i++) {
        APP_ArmorNodeMonitor_t *m = &referee_can_monitor.armor_nodes[i];
        if (APP_ArmorEnum_IsNodeAssigned(i + 1) && m->online && (m->state == 1 || m->state == 2))
            mask |= (uint8_t)(2U << i);
    }
    l431_status_t status = {.hp = hp, .heat = (uint16_t)thermal.heat,
        .power = (uint16_t)(power_client.power_mw[0] / 1000U), .alive = alive,
        .shoot_enabled = shoot, .power_on = !!(power_client.status[0] & 4),
        .device_online_mask = mask};
    if (cb.on_status) cb.on_status(&status, cb.context);
}
