#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "power_client.h"
#include "power_config.h"
#include "match_config.h"
static BSP_CanFrame_t request;
static unsigned writes, energy_writes, fault_clears;
static unsigned output_writes;
static BSP_CanFrame_t output_request;
uint8_t BSP_Can_Send(uint16_t id,const uint8_t *data,uint8_t dlc)
{
    if(id==0x33A) {output_writes++;output_request=(BSP_CanFrame_t){.standard_id=id,.dlc=dlc};memcpy(output_request.data,data,dlc);}
    if(id==0x322) {
        request=(BSP_CanFrame_t){.standard_id=id,.dlc=dlc};
        memcpy(request.data,data,8);writes++;
        energy_writes+=data[0]==3;fault_clears+=data[0]==5;
    }
    return 1;
}
static uint32_t value(void)
{ return request.data[2] | (uint32_t)request.data[3]<<8 | (uint32_t)request.data[4]<<16 | (uint32_t)request.data[5]<<24; }
static void ack(uint32_t now)
{
    BSP_CanFrame_t reply=request;reply.standard_id=0x323;
    assert(PowerClient_OnFrame(&reply,now));
}
static void ping(uint32_t uptime,uint32_t now)
{
    BSP_CanFrame_t f={.standard_id=0x301,.dlc=8,.data={1,3,3,0}};
    for(unsigned i=0;i<4;i++)f.data[4+i]=(uint8_t)(uptime>>(8*i));
    assert(PowerClient_OnFrame(&f,now));
}
static void drain(unsigned base)
{
    static const unsigned ids[]={8,2,2,6,6,7}, channels[]={0,0,1,0,1,0};
    for(unsigned i=0;i<6;i++) {
    PowerClient_Task(base+i*10);
        assert(request.data[0]==ids[i] && request.data[1]==channels[i]);
        if(i==0) assert(value()==REFEREE_EMERGENCY_MODE);
        if(i==1) assert(value()==5500);
        if(i==2) assert(value()==REFEREE_OTHER_CURRENT_MA);
        if(i==5) assert(value()==17500);
        ack(base+i*10);
    }
    assert(!power_client.config_pending_mask && !power_client.config_failed_mask);
}
int main(void)
{
    PowerClient_Init();PowerClient_RequestOutputs(3,0);
    /* OFF never waits; only emergency ON waits for confirmed mode08. */
    PowerClient_SetParameter(2,0,5500);PowerClient_SetLimit(17500);
    drain(0);assert(writes==6);
    /* First ping synchronizes even when reboot happened before first discovery. */
    ping(9000,100);drain(100);
    BSP_CanFrame_t on={.standard_id=0x33B,.dlc=8,.data={3,0,power_client.outputs_sequence,0,0}};
    assert(PowerClient_OnFrame(&on,200));
    uint8_t sequence=power_client.outputs_sequence;
    ping(10,300);assert(power_client.reboot_count==1 && power_client.outputs_pending);
    assert(power_client.outputs_sequence!=sequence);sequence=power_client.outputs_sequence;
    /* Another reboot while waiting does not replace the logical output command. */
    ping(1,310);assert(power_client.outputs_sequence==sequence);
    drain(320);
    assert(!energy_writes && !fault_clears);
    unsigned before=writes;PowerClient_SetLimit(17500);PowerClient_Task(400);
    assert(writes==before); /* no repeated same limit / buffer recalculation */
    PowerClient_SetLimit(12500);PowerClient_Task(410);
    BSP_CanFrame_t old=request;old.standard_id=0x323;
    PowerClient_SetLimit(10000);PowerClient_Task(420);
    assert(!PowerClient_OnFrame(&old,421));ack(422);
    PowerClient_SetParameter(2,0,5400);PowerClient_Task(430);
    BSP_CanFrame_t mismatch=request;mismatch.standard_id=0x323;mismatch.data[2]^=1;
    assert(PowerClient_OnFrame(&mismatch,431));
    assert(power_client.config_failed_mask==1 && power_client.parameter_result==2);
    before=writes;PowerClient_Task(600);assert(writes==before); /* rejected setting stays visible */
    PowerClient_Init();PowerClient_RequestOutputs(3,3);output_writes=0;
    PowerClient_Task(0);assert(output_writes==(REFEREE_EMERGENCY_MODE ? 0U : 1U) && request.data[0]==8);
    unsigned output_before=output_writes;
    ack(1);PowerClient_Task(100);assert(output_writes==output_before+1);
    /* Death while restoring config: OFF always goes through; reboot keeps OFF. */
    PowerClient_RequestOutputs(3,0);ping(1000,20);PowerClient_Task(20);
    assert(output_writes==output_before+2 && power_client.outputs_value==0);
    ping(1,21);assert(power_client.outputs_value==0);
    /* Mixed OFF/ON: shutdown executes before mode ACK, partial ACK is not completion. */
    PowerClient_Init();PowerClient_RequestOutputs(3,1);output_writes=0;
    PowerClient_Task(0);assert(output_writes==1);
    assert(output_request.data[0]==(REFEREE_EMERGENCY_MODE ? 2U : 3U));
    assert(output_request.data[1]==(REFEREE_EMERGENCY_MODE ? 0U : 1U));
    BSP_CanFrame_t partial=output_request;partial.standard_id=0x33B;
    partial.data[4]=1;assert(PowerClient_OnFrame(&partial,1));
    assert(power_client.outputs_pending==!!REFEREE_EMERGENCY_MODE);
    ack(2);PowerClient_Task(100);
    assert(output_request.data[0]==3 && output_request.data[1]==1);
    if(REFEREE_EMERGENCY_MODE) assert(!PowerClient_OnFrame(&partial,101));
    /* 1.5 boot sync marker detects a reset even when uptime increases. */
    PowerClient_Init();PowerClient_SetParameter(2,0,5500);PowerClient_SetLimit(17500);
    PowerClient_RequestOutputs(3,0);
    BSP_CanFrame_t v15={.standard_id=0x301,.dlc=8,.data={1,5,3,0,100}};
    assert(PowerClient_OnFrame(&v15,100));drain(100);
    BSP_CanFrame_t off={.standard_id=0x33B,.dlc=8,.data={3,0,0}};
    off.data[2]=power_client.outputs_sequence;assert(PowerClient_OnFrame(&off,160));
    v15.data[4]=0x52;v15.data[5]=3; /* 850ms after reboot > old100ms */
    assert(PowerClient_OnFrame(&v15,1000));assert(!power_client.outputs_pending);
    BSP_CanFrame_t reset_status={.standard_id=0x331,.dlc=8,.data={13,0,0,0,3,1,0,0}};
    assert(PowerClient_OnFrame(&reset_status,1001));
    assert(power_client.outputs_pending && power_client.outputs_value==0 && power_client.config_pending_mask==0x3f);
    output_before=output_writes;PowerClient_Task(1001);assert(output_writes==output_before+1);
    drain(1010);
    reset_status.data[6]=REFEREE_EMERGENCY_MODE;reset_status.data[7]=1;
    assert(PowerClient_OnFrame(&reset_status,1100));assert(!power_client.config_pending_mask);
    off.data[2]=power_client.outputs_sequence;
    assert(PowerClient_OnFrame(&off,1101) && !power_client.outputs_pending);
    assert(!PowerClient_Online(3101));
    PowerClient_SetParameter(8,0,!REFEREE_EMERGENCY_MODE);
    PowerClient_SetParameter(8,0,REFEREE_EMERGENCY_MODE);PowerClient_Task(3100);
    assert(request.data[0]==8);
    BSP_CanFrame_t rejected=request;rejected.standard_id=0x323;rejected.data[7]=2;
    assert(PowerClient_OnFrame(&rejected,3101));assert(power_client.config_failed_mask==0x20);
    reset_status.data[7]=0;sequence=power_client.outputs_sequence;
    assert(PowerClient_OnFrame(&reset_status,3102));
    assert(PowerClient_Online(3102) && power_client.outputs_pending && power_client.outputs_value==0);
    assert(power_client.config_pending_mask==0x3f && !power_client.config_failed_mask);
    assert(power_client.outputs_sequence!=sequence);
    sequence=power_client.outputs_sequence;
    assert(PowerClient_OnFrame(&reset_status,3103));assert(power_client.outputs_sequence==sequence);
    /* Normal output may precede08 and receive a stale/failed completion.
     * Successful mode sync makes one fresh request, not a periodic force-ON. */
    PowerClient_Init();PowerClient_RequestOutputs(3,3);PowerClient_Task(0);
    if(!REFEREE_EMERGENCY_MODE) {
        BSP_CanFrame_t stale=output_request;stale.standard_id=0x33B;stale.data[4]=0;
        assert(PowerClient_OnFrame(&stale,1) && !power_client.outputs_pending);
        uint8_t old_sequence=power_client.outputs_sequence;
        ack(2);assert(power_client.outputs_pending && power_client.outputs_sequence!=old_sequence);
        PowerClient_Task(3);assert(output_request.data[1]==3);
        PowerClient_Init();PowerClient_RequestOutputs(3,3);PowerClient_Task(0);
        stale=output_request;stale.standard_id=0x33B;stale.data[4]=0;
        old_sequence=power_client.outputs_sequence;
        ack(1); /* higher-priority323 may arrive before stale33B */
        assert(PowerClient_OnFrame(&stale,2));
        assert(power_client.outputs_pending && power_client.outputs_sequence!=old_sequence);
        PowerClient_Task(3);
        stale=output_request;stale.standard_id=0x33B;stale.data[4]=0;
        assert(PowerClient_OnFrame(&stale,4) && !power_client.outputs_pending); /* one retry only */
    }
    /* A missing mode ACK must not starve later parameters. */
    PowerClient_Init();
    PowerClient_Task(0); assert(request.data[0]==8);
    PowerClient_Task(100); PowerClient_Task(200);
    PowerClient_Task(300); assert(request.data[0]==2 && request.data[1]==0);
    assert(power_client.config_pending_mask & 0x20U);
    PowerClient_SetBusVoltage(12300);
    PowerClient_Task(310); assert(request.data[0]==9 && value()==12300);
    PowerClient_SetBusVoltage(0);
    PowerClient_Task(320); assert(request.data[0]==9 && value()==0);
    puts("power config: ESP-owned desired settings, first discovery/reboot resync, no buffer refill/fault clear PASS");
}
