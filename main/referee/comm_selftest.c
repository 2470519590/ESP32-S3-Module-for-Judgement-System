#include "comm_selftest.h"
#include <string.h>
comm_selftest_t comm_selftest;
void CommSelftest_Init(void){comm_selftest=(comm_selftest_t){0};}
void CommSelftest_Button(uint32_t now,uint8_t pressed)
{
    comm_selftest_t *s=&comm_selftest;
    if(!pressed){s->pressing=s->latched=0;return;}
    if(s->latched || s->active)return;
    if(!s->pressing){s->pressing=1;s->press_at=now;return;}
    if((uint32_t)(now-s->press_at)<2000U)return;
    s->latched=1;s->active=1;s->started=now;s->seen=s->armor_count=0;
    s->missing=0;s->result=0;s->runs++;
    memset(s->armor_uid,0,sizeof(s->armor_uid));
}
void CommSelftest_Observe(uint16_t id,const uint8_t *uid)
{
    comm_selftest_t *s=&comm_selftest;
    if(!s->active)return;
    if(id==0x232)s->seen|=4U;
    else if(id==0x331)s->seen|=8U;
    else if(uid){
        for(unsigned i=0;i<s->armor_count;i++)if(!memcmp(s->armor_uid[i],uid,12))return;
        if(s->armor_count<4)memcpy(s->armor_uid[s->armor_count++],uid,12);
        if(s->armor_count>=1)s->seen|=1U;
        if(s->armor_count>=2)s->seen|=2U;
    }
}
void CommSelftest_Tick(uint32_t now)
{
    comm_selftest_t *s=&comm_selftest;
    if(!s->active)return;
    if((uint32_t)(now-s->started)<3000U)return;
    s->missing|=(uint8_t)(15U & ~s->seen);
    s->result=s->missing ? 2 : 1;s->active=0;s->completed=now;
}
uint8_t CommSelftest_RedFlash(uint32_t now)
{
    return !comm_selftest.active && comm_selftest.result==2 &&
           (uint32_t)(now-comm_selftest.completed)<3000U;
}
