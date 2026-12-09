#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "referee_match.h"
#include "app_referee_can.h"
#include "power_client.h"
#include "match_config.h"
APP_RefereeCanMonitor_t referee_can_monitor;
power_client_state_t power_client;
static l431_status_t status;
static unsigned limit_writes;
void PowerClient_RequestOutputs(uint8_t m,uint8_t v) {power_client.outputs_mask=m;power_client.outputs_value=v;}
void PowerClient_RetryOutputs(void) {}
void PowerClient_SetRobotState(uint8_t s) {(void)s;}
uint8_t PowerClient_SetParameter(uint8_t id,uint8_t ch,uint32_t value) {(void)id;(void)ch;(void)value;return 1;}
void PowerClient_SetLimit(uint32_t w) {(void)w;limit_writes++;}
void APP_RefereeCan_RequestGunNetworkProfile(uint8_t p) {(void)p;}
uint8_t APP_ArmorEnum_IsNodeAssigned(uint8_t n) {(void)n;return 1;}
static void publish(const l431_status_t *s,void *ctx) {(void)ctx;status=*s;}
static void event(l431_event_t e,uint8_t seq,void *ctx) {(void)ctx;RefereeMatch_AckEvent(e,seq);}
static void run(unsigned now) {for(unsigned i=0;i<8;i++)RefereeMatch_Task(now);}
int main(void)
{
    assert(REFEREE_EMERGENCY_MODE);
    RefereeMatch_Init(&(l431_link_callbacks_t){.on_status=publish,.on_event=event});
    RefereeMatch_PowerOn(0);run(100);
    assert(status.hp==300 && status.alive && status.shoot_enabled && power_client.outputs_value==3);
    referee_can_monitor.shot_count=50;run(200);run(5200);
    assert(status.heat==450 && status.hp==300 && !limit_writes);
    assert(RefereeMatch_Command(0xC2,0,0,0,0,5300)==3); /* END does nothing */
    assert(RefereeMatch_Command(0xC3,0,0,0,0,5400)==3);
    RefereeMatch_ForcePower(0);run(5500);assert(status.hp==300 && power_client.outputs_value==3);
    referee_can_monitor.armor_nodes[0].uid[0]=1;
    referee_can_monitor.armor_nodes[0].hit_event_count=1;run(5600);assert(status.hp==280);
    assert(RefereeMatch_Command(0xC1,0,0,0,0,9999)==3);run(9999);assert(status.hp==280);
    assert(!RefereeMatch_Command(0xC1,0,0,0,0,10000));run(10100);
    assert(status.hp==300 && status.heat==0); /* ignored requests did not move timer */
    referee_can_monitor.armor_nodes[0].hit_event_count+=15;run(10200);
    assert(!status.hp && !status.alive && !status.shoot_enabled && power_client.outputs_value==0);
    assert(RefereeMatch_Command(0xC1,0,0,0,0,19999)==3);run(19999);
    assert(!status.alive && power_client.outputs_value==0);
    assert(!RefereeMatch_Command(0xC1,0,0,0,0,20000));run(20100);
    assert(status.hp==300 && status.alive && power_client.outputs_value==3);
    RefereeMatch_Init(&(l431_link_callbacks_t){.on_status=publish,.on_event=event});
    RefereeMatch_PowerOn(0xFFFFF000U);
    assert(RefereeMatch_Command(0xC1,0,0,0,0,5903U)==3);
    assert(!RefereeMatch_Command(0xC1,0,0,0,0,5904U));
    puts("emergency match: power-on start, thermal telemetry/no penalty, END/HP/power ignored, 0HP off, 10s START/wrap PASS");
}
