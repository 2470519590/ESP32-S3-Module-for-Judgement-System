#include <assert.h>
#include "match_config.h"
#include <stdio.h>
#include <string.h>
#include "referee_match.h"
#include "app_referee_can.h"
#include "app_armor_threshold.h"
#include "power_client.h"
#include "battery_client.h"

static BSP_CanFrame_t rx[128], sent[4096];
static unsigned rd, wr, tx;
static uint8_t idle = 1;
static l431_status_t status;
static unsigned event_counts[256];
static uint8_t request_seq;
static uint8_t accept_reliable = 1;
uint8_t BSP_Can_Init(void) { return 1; }
void BSP_Can_Task(uint32_t now_ms) { (void)now_ms; }
uint8_t BSP_Can_TxIdle(void) { return idle; }
uint8_t BSP_Can_Read(BSP_CanFrame_t *f) {
    if (rd == wr) return 0;
    *f = rx[rd++ % 128]; return 1;
}
uint8_t BSP_Can_Send(uint16_t id, const uint8_t *data, uint8_t dlc) {
    assert(tx < 4096);
    sent[tx] = (BSP_CanFrame_t){.standard_id = id, .dlc = dlc};
    if (dlc) memcpy(sent[tx].data, data, dlc);
    tx++; return 1;
}
uint8_t APP_ArmorThresholdStore_Load(uint32_t values[4][2]) { (void)values; return 0; }
uint8_t APP_ArmorThresholdStore_Save(const uint32_t values[4][2]) { (void)values; return 1; }
static void publish(const l431_status_t *s, void *ctx) { (void)ctx; status = *s; }
static void event(l431_event_t type, uint8_t seq, void *ctx) {
    (void)ctx;
    event_counts[type]++;
    if (type == L431_EVENT_REVIVE_REQUEST) request_seq = seq;
    if (accept_reliable && (type==L431_EVENT_DEATH || type==L431_EVENT_REVIVE || type==L431_EVENT_REVIVE_REQUEST))
        RefereeMatch_AckEvent(type, seq);
}
static void push(BSP_CanFrame_t f) { assert(wr - rd < 128); rx[wr++ % 128] = f; }
static unsigned count(uint16_t id) { unsigned n=0; for(unsigned i=0;i<tx;i++) n+=sent[i].standard_id==id; return n; }
static void run_match(uint32_t now) { for (unsigned i=0;i<8;i++) RefereeMatch_Task(now); }

static void check_battery(void)
{
    APP_RefereeCan_Init("V1.0.0");
    APP_RefereeCan_Task(0);
    APP_RefereeCan_Task(999);
    assert(count(0x370) == 1 && !BatteryClient_IsOnline(999));
    APP_RefereeCan_Task(1000);
    assert(count(0x370) == 2);

    BSP_CanFrame_t telemetry = {.standard_id=0x371,.dlc=8,.data={0xDC,5,1,0x65,0x32,0xC8,0x50,0x7F}};
    push(telemetry);
    push((BSP_CanFrame_t){.standard_id=0x351,.dlc=1,.data={0x14}});
    APP_RefereeCan_Task(1100);
    assert(BatteryClient_IsOnline(1100) && battery_client.current_ma == 1500);
    assert(battery_client.voltage_mv == 12600 && battery_client.temperature_half_c == 50);
    assert(battery_client.state == 1 && battery_client.soh_half_pct == 200 && battery_client.soc_pct == 80);
    assert(battery_client.quality == 127 && battery_client.fault_seen && battery_client.fault_mask == 0x14);
    assert(!referee_can_monitor.gun_online && !PowerClient_Online(1100));
    APP_RefereeCan_Task(2000);
    assert(count(0x370) == 2);
    telemetry.dlc = 7; push(telemetry);
    APP_RefereeCan_Task(2100);
    assert(!BatteryClient_IsOnline(2100) && count(0x370) == 3 && battery_client.fault_mask == 0x14);

    telemetry = (BSP_CanFrame_t){.standard_id=0x371,.dlc=8,.data={0x18,0xFC,4,0,0xFE,0xFF,24,8}};
    push(telemetry);
    push((BSP_CanFrame_t){.standard_id=0x351,.dlc=1});
    APP_RefereeCan_Task(2200);
    assert(BatteryClient_IsOnline(2200) && battery_client.current_ma == -1000);
    assert(!battery_client.voltage_mv && battery_client.temperature_half_c == -2);
    assert(battery_client.low_soc && !battery_client.fault_mask);
    assert(BatteryClient_ReportControl(BMC_REPORT_STOP, 2200));
    assert(BatteryClient_ReportControl(BMC_REPORT_ONCE, 2200));
    APP_RefereeCan_Task(5000);
    assert(count(0x370) == 5 && !BatteryClient_IsOnline(5000));
    assert(BatteryClient_SendReserved((const uint8_t[]){1,2,3,4}));
    assert(sent[tx-1].standard_id == 0x372 && sent[tx-1].dlc == 4 && sent[tx-1].data[3] == 4);
    tx = 0;
}

int main(void) {
    check_battery();
    APP_RefereeCan_Init("V1.0.0");
    APP_RefereeCan_SendFirmwareVersion();
    const uint8_t version[8] = {'V','1','.','0','.','0',0,0};
    assert(tx == 1 && sent[0].standard_id == 0x4E1 && sent[0].dlc == 8);
    assert(memcmp(sent[0].data, version, sizeof(version)) == 0);
    push((BSP_CanFrame_t){.standard_id=0x4E0,.dlc=1});
    push((BSP_CanFrame_t){.standard_id=0x4E0,.dlc=0});
    APP_RefereeCan_Task(0);
    assert(count(0x4E1) == 2 && sent[1].standard_id == 0x4E1 && sent[1].dlc == 8);
    assert(memcmp(sent[1].data, version, sizeof(version)) == 0);
    const uint8_t serial[8] = {0x17, 0xEF, 0x99, 0x53, 0x68, 0xB6, 0xEC, 0xB2};
    APP_RefereeCan_SetHashedSerial(serial);
    push((BSP_CanFrame_t){.standard_id=0x4E2,.dlc=1});
    push((BSP_CanFrame_t){.standard_id=0x4E2,.dlc=0});
    const unsigned serial_pos = tx;
    APP_RefereeCan_Task(1);
    assert(count(0x4E3) == 1 && sent[serial_pos].standard_id == 0x4E3 && sent[serial_pos].dlc == 8);
    assert(memcmp(sent[serial_pos].data, serial, sizeof(serial)) == 0);
    const BSP_CanFrame_t identity_query = {.standard_id=0x4E4,.dlc=8,.data={0,1,2,3,4,5,6,7}};
    BSP_CanFrame_t short_query = identity_query;
    short_query.dlc = 7;
    push(short_query);
    push(identity_query);
    const unsigned identity_pos = tx;
    APP_RefereeCan_Task(2);
    const uint8_t identity_reply[8] = {0xeb,0xa1,0xc3,0x14,0xc8,0xaf,0xb9,0xcc};
    assert(count(0x4E5) == 1 && sent[identity_pos].standard_id == 0x4E5 && sent[identity_pos].dlc == 8);
    assert(memcmp(sent[identity_pos].data, identity_reply, sizeof(identity_reply)) == 0);
    APP_RefereeCan_Init("V1.0.0"); tx=0;
    RefereeMatch_Init(&(l431_link_callbacks_t){.on_status=publish,.on_event=event});
    RefereeMatch_PowerOn(0); /* no server/network prerequisite */
    run_match(100); assert(status.hp==300 && status.alive);
    assert(RefereeMatch_Command(0xC9,0,1,0,700000,100)==1);
    assert(count(0x13B)==0);
    /* First hit from a newly discovered UID must not disappear. */
    referee_can_monitor.armor_nodes[0].uid[0]=1;
    referee_can_monitor.armor_nodes[0].hit_event_count=1;
    run_match(200); assert(status.hp==280 && event_counts[L431_EVENT_HIT]==1);
    run_match(300); assert(status.hp==280);
    referee_can_monitor.armor_nodes[1].uid[0]=2;
    referee_can_monitor.armor_nodes[1].hit_event_count=1;
    run_match(400); assert(status.hp==260);
    APP_ArmorNodeMonitor_t swapped=referee_can_monitor.armor_nodes[0];
    referee_can_monitor.armor_nodes[0]=referee_can_monitor.armor_nodes[1];
    referee_can_monitor.armor_nodes[1]=swapped;
    run_match(500); assert(status.hp==260); /* UID slot exchange must not replay old hits. */
    referee_can_monitor.shot_count=1; run_match(400);
    assert(event_counts[L431_EVENT_ATTACK]==1);
    run_match(1200); assert(event_counts[L431_EVENT_COMBAT_END]==1);
    assert(!RefereeMatch_Command(0xC3,0,0,0,0,1300));
    run_match(1300); assert(!status.alive);
    assert(RefereeMatch_Command(0xC3,300,0,0,0,1400)==1);
    RefereeMatch_ForcePower(0);
    run_match(6299); assert(!status.alive && power_client.outputs_value==0);
    run_match(6300); run_match(6400);
    assert(status.alive && status.hp==300 && status.heat==0 && power_client.outputs_value==3);
    assert(event_counts[L431_EVENT_REVIVE]==1 && !event_counts[L431_EVENT_REVIVE_REQUEST]);
    assert(RefereeMatch_Command(0xC7,0,0,0,0,6400)==1);
    assert(RefereeMatch_Command(0xC4,0,0,0,0,6400)==1);
    assert(!RefereeMatch_Command(0xC1,0,0,0,0,6500));
    run_match(6500); assert(status.hp==300 && status.alive);
    /* Latest intent supersedes an offline previous round's OFF. */
    RefereeMatch_ForcePower(0); PowerClient_Task(6500);
    uint8_t old_seq=power_client.outputs_sequence;
    RefereeMatch_ForcePower(1); PowerClient_Task(6600);
    assert(power_client.outputs_value==3);
    assert(!PowerClient_OnFrame(&(BSP_CanFrame_t){.standard_id=0x33B,.dlc=8,
        .data={3,0,old_seq,0,0}},6600));
    assert(PowerClient_OnFrame(&(BSP_CanFrame_t){.standard_id=0x33B,.dlc=8,
        .data={3,3,power_client.outputs_sequence,0,3}},6600));
    assert(!power_client.outputs_pending && !power_client.outputs_result);
    /* Power reboot restores desired output/state without resetting match HP. */
    PowerClient_OnFrame(&(BSP_CanFrame_t){.standard_id=0x301,.dlc=8,.data={1,3,3,0,0x10,0x27}},6601);
    PowerClient_OnFrame(&(BSP_CanFrame_t){.standard_id=0x301,.dlc=8,.data={1,3,3,0,10}},6602);
    assert(power_client.reboot_count==1 && power_client.outputs_pending);
    referee_can_monitor.shot_count+=30;
    run_match(6700); assert(status.hp==300 && status.heat==300);
    run_match(7700); assert(status.hp==290 && status.heat==290);
    run_match(7700); assert(status.hp==290); /* 同一任务时刻不能重复扣血 */
    run_match(8700); assert(status.hp==280);
    uint16_t heat_before_end = status.heat;
    assert(!RefereeMatch_Command(0xC2,0,0,0,0,8700));
    assert(power_client.outputs_value==3);
    run_match(8800);
    assert(status.alive && status.hp==280 && status.heat==heat_before_end-1);
    referee_can_monitor.armor_nodes[0].hit_event_count++;
    run_match(8900); assert(status.hp==260);
    assert(!RefereeMatch_Command(0xC3,0,0,0,0,9000));
    run_match(9000); assert(!status.alive && power_client.outputs_value==1);
    assert(!RefereeMatch_Command(0xC2,0,0,0,0,11000));
    run_match(13999); assert(!status.alive && status.hp==0);
    run_match(14000); assert(RefereeMatch_IsAlive() && power_client.outputs_value==3);
    run_match(14100); assert(status.alive && status.hp==300 && status.heat==0);
    referee_can_monitor.armor_nodes[0].hit_event_count++;
    run_match(14200); assert(status.hp==280);
    assert(!RefereeMatch_Command(0xC1,0,0,0,0,14300));
    run_match(14300); assert(status.hp==300 && status.alive);
    /* Silent ACK must wait for prior TX, and no business TX while silent. */
    APP_RefereeCan_SetHashedSerial(serial);
    push((BSP_CanFrame_t){.standard_id=0x110,.dlc=8,.data={0xA5,7,1}});
    idle=0; unsigned before=tx;
    APP_RefereeCan_Task(7000); assert(tx==before && APP_RefereeCan_IsMaintenanceSilent());
    push((BSP_CanFrame_t){.standard_id=0x133,.dlc=8,.data={1}});
    push((BSP_CanFrame_t){.standard_id=0x4E0,.dlc=0});
    push((BSP_CanFrame_t){.standard_id=0x4E2,.dlc=0});
    push(identity_query);
    idle=1; APP_RefereeCan_Task(7001);
    assert(tx==before+2 && sent[before].standard_id==0x370 && sent[before].data[0]==0);
    assert(sent[before+1].standard_id==0x111);
    APP_RefereeCan_Task(17000); assert(tx==before+2);
    push((BSP_CanFrame_t){.standard_id=0x110,.dlc=8,.data={0xA5,8,0}});
    APP_RefereeCan_Task(17001);
    assert(sent[before+2].standard_id==0x111 && !APP_RefereeCan_IsMaintenanceSilent());
    assert(sent[before+3].standard_id==0x370 && sent[before+3].data[0]==1);
    unsigned gun=count(0x231); APP_RefereeCan_Task(17002); assert(count(0x231)==gun);
    /* Run the production frame parser, not a copy, for HIT deduplication. */
    APP_RefereeCan_Init("V1.0.0"); tx=0; rd=wr=0;
    armor_enum_diag.nodes[0].node_id=1;
    armor_enum_diag.nodes[0].acked=1;
    armor_enum_diag.active_count=1;
    APP_RefereeCan_Task(1);
    BSP_CanFrame_t hit={.standard_id=0x133,.dlc=8,.data={22,0xFF,0}};
    push(hit); push(hit); APP_RefereeCan_Task(2);
    assert(referee_can_monitor.armor_nodes[0].hit_event_count==1);
    assert(count(0x13A)==2);
    assert(count(0x13B)==0); /* Never write persistent P04 at startup. */
    /* Polling at actual 10 ms RTOS resolution: 10 Hz per measurement. */
    PowerClient_Init(); tx=0;
    for(unsigned ms=0;ms<1000;ms+=10) {
        unsigned first=tx;PowerClient_Task(ms);
        for(unsigned i=first;i<tx;i++) {
            uint16_t id=sent[i].standard_id;
            if(id!=0x300 && id!=0x310 && id!=0x330 && id!=0x332 && id!=0x334 && id!=0x336)continue;
            BSP_CanFrame_t reply={.standard_id=id+1U,.dlc=8};
            if(id==0x300){reply.data[0]=1;reply.data[2]=3;}
            assert(PowerClient_OnFrame(&reply,ms));
        }
    }
    assert(count(0x332)==10 && count(0x334)==10 && count(0x336)==10);
    assert(count(0x330)==1 && count(0x310)==1 && count(0x300)==1);
    assert(PowerClient_Online(1000));
    assert(PowerClient_OnFrame(&(BSP_CanFrame_t){.standard_id=0x333,.dlc=8,
        .data={0xCC,0x2E,0xE8,0x03,0x98,0x2E,0,0}},1000));
    assert(power_client.current_ma[0]==1000 && power_client.power_mw[0]==11928);
    assert(PowerClient_Online(2999) && !PowerClient_Online(3000));
    /* Old gun works unchanged. Ignore its display heat; duplicate/status/old
     * queued events cannot duplicate physical shots. */
    APP_RefereeCan_Init("V1.0.0"); tx=0; rd=wr=0;
    push((BSP_CanFrame_t){.standard_id=0x232,.dlc=8,.data={100,0,0,0,120,0,0,200}});
    APP_RefereeCan_Task(1); assert(referee_can_monitor.shot_count==0);
    push((BSP_CanFrame_t){.standard_id=0x230,.dlc=8,.data={101,0,0,0,120,0,0,200}});
    push((BSP_CanFrame_t){.standard_id=0x232,.dlc=8,.data={103,0,0,0,120,0,0,200}});
    push((BSP_CanFrame_t){.standard_id=0x230,.dlc=8,.data={102,0,0,0,120,0,0,200}});
    APP_RefereeCan_Task(101); assert(referee_can_monitor.shot_count==3);
    assert(count(0x235)==0);
    for(unsigned i=0;i<tx;i++)assert(sent[i].standard_id!=0x233 || sent[i].data[0]!=3);
    push((BSP_CanFrame_t){.standard_id=0x212,.dlc=0});
    push((BSP_CanFrame_t){.standard_id=0x232,.dlc=8,.data={2}});
    APP_RefereeCan_Task(201); assert(referee_can_monitor.shot_count==5);
    /* A missed boot frame: lower query counter resets its raw baseline only. */
    push((BSP_CanFrame_t){.standard_id=0x232,.dlc=8,.data={1}});
    APP_RefereeCan_Task(301); assert(referee_can_monitor.shot_count==6);
    assert(referee_can_monitor.gun_counter_resets==1);
    /* Same-count responses and old gun Byte7 never drive match heat. */
    RefereeMatch_Init(&(l431_link_callbacks_t){.on_status=publish,.on_event=event});
    assert(!RefereeMatch_Command(0xC1,0,0,0,0,301));
    run_match(401); assert(status.heat==0);
    push((BSP_CanFrame_t){.standard_id=0x232,.dlc=8,.data={31,0,0,0,0,0,0,200}});
    APP_RefereeCan_Task(402); run_match(502); assert(status.heat==300);
    uint16_t before_reset_heat=status.heat;
    push((BSP_CanFrame_t){.standard_id=0x212,.dlc=0});
    push((BSP_CanFrame_t){.standard_id=0x232,.dlc=8,.data={0}});
    APP_RefereeCan_Task(503);run_match(602);
    assert(status.heat==before_reset_heat-1 && status.hp==300);
    /* A fresh event at uptime > INT32_MAX must dispatch immediately. */
    RefereeMatch_Init(&(l431_link_callbacks_t){.on_status=publish,.on_event=event});
    memset(event_counts,0,sizeof(event_counts));
    assert(!RefereeMatch_Command(0xC1,0,0,0,0,0x80000001U));
    run_match(0x80000001U);
    assert(event_counts[L431_EVENT_SHOOT_ENABLED]==1);
    /* Neither END nor START may produce an obsolete approval request. */
    for(unsigned end=0;end<2;end++) {
        RefereeMatch_Init(&(l431_link_callbacks_t){.on_status=publish,.on_event=event});
        memset(event_counts,0,sizeof(event_counts)); accept_reliable=1;
        assert(!RefereeMatch_Command(0xC1,0,0,0,0,0)); run_match(100);
        assert(!RefereeMatch_Command(0xC3,0,0,0,0,200)); run_match(200);
        accept_reliable=0; run_match(5200);
        assert(event_counts[L431_EVENT_REVIVE_REQUEST]==0);
        assert(!RefereeMatch_Command(end ? 0xC2 : 0xC1,0,0,0,0,5300));
        unsigned requests=event_counts[L431_EVENT_REVIVE_REQUEST];
        accept_reliable=1; run_match(5400);
        assert(event_counts[L431_EVENT_REVIVE_REQUEST]==requests);
    }
    RefereeMatch_Init(&(l431_link_callbacks_t){.on_status=publish,.on_event=event});
    RefereeMatch_PowerOn(10000);run_match(10000);
    assert(!RefereeMatch_Command(0xC3,240,0,0,0,10001));
    referee_can_monitor.shot_count++;run_match(10010);
    unsigned frozen_heat=referee_match_diagnostics.heat;
    RefereeMatch_SetPaused(1,10020);
    referee_can_monitor.shot_count+=10;
    referee_can_monitor.armor_nodes[0].hit_event_count+=5;
    run_match(14000);assert(RefereeMatch_IsPaused());
    assert(RefereeMatch_Command(0xC1,0,0,0,0,14000)==3);
    assert(referee_match_diagnostics.heat==frozen_heat);
    RefereeMatch_SetPaused(0,15020);run_match(15020);
    assert(status.hp==240 && status.heat==frozen_heat);
    referee_can_monitor.armor_nodes[0].hit_event_count++;
    run_match(15030);assert(status.hp==240); /* 状态回调仍按100ms */
    run_match(15130);assert(status.hp==220); /* 新事件照常消费，旧事件未补算 */
    APP_RefereeCan_Init("V1.0.0");
    RefereeMatch_Init(&(l431_link_callbacks_t){.on_status=publish,.on_event=event});
    RefereeMatch_BeginStartup(0);
    referee_can_monitor.armor_nodes[0].uid[0]=9;
    referee_can_monitor.armor_nodes[0].hit_event_count=40;
    referee_can_monitor.shot_count=50;
    assert(RefereeMatch_Command(0xC1,0,0,0,0,9999)==REFEREE_COMMAND_IGNORED);
    assert(RefereeMatch_Command(0xC3,0,0,0,0,9999)==REFEREE_COMMAND_IGNORED);
    run_match(9999);
    assert(RefereeMatch_IsWarmingUp() && status.hp==300 && status.heat==0 && !status.shoot_enabled);
    run_match(10000); run_match(10100);
    assert(!PowerClient_Online(10100)); /* Cold start without a power module reply. */
    assert(!RefereeMatch_IsWarmingUp() && status.hp==300 && status.heat==0 && status.shoot_enabled);
    referee_can_monitor.armor_nodes[0].hit_event_count++;
    referee_can_monitor.shot_count++;
    run_match(10200); assert(status.hp==280 && status.heat>0);
    BSP_CanFrame_t power_ping = {.standard_id=0x301, .dlc=8, .data={1,5,3}};
    assert(PowerClient_OnFrame(&power_ping, 10300) && PowerClient_Online(10300));
    assert(!PowerClient_Online(12300)); /* Link loss does not reset or pause the match. */
    referee_can_monitor.armor_nodes[0].hit_event_count++;
    referee_can_monitor.shot_count++;
    run_match(12300); assert(status.hp==260 && status.heat>0 && status.shoot_enabled);
    puts("CAN master: match/hit/overheat/auto revive, pause preserves HP/heat without replay, output ACK, poll cadence: PASS");
}
