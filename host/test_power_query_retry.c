#include <assert.h>
#include <stdio.h>
#include "power_client.h"
static unsigned counts[0x400];
static uint8_t reject;
uint8_t BSP_Can_Send(uint16_t id,const uint8_t*d,uint8_t n)
{(void)d;(void)n;counts[id]++;return !reject;}
static void reply(uint16_t id,uint32_t now)
{
 BSP_CanFrame_t f={.standard_id=id,.dlc=8};
 if(id==0x301){f.data[0]=1;f.data[2]=3;}
 assert(PowerClient_OnFrame(&f,now));
}
int main(void)
{
 PowerClient_Init();PowerClient_Task(0);
 assert(counts[0x332]==1 && counts[0x330]==1);
 reply(0x331,1);PowerClient_Task(19);assert(counts[0x332]==1);
 PowerClient_Task(20);assert(counts[0x332]==2 && counts[0x330]==1);
 assert(power_client.query_retries==1);reply(0x333,21);
 assert(power_client.query_recovered==1);
 PowerClient_Task(33);reply(0x335,34);
 PowerClient_Task(66);reply(0x337,67);
 PowerClient_Task(100);assert(counts[0x332]==3);reply(0x333,101);
 assert(power_client.query_retries==1); /* 正常下一周期不额外重发 */
 reject=1;PowerClient_Task(133);reject=0;
 assert(counts[0x334]==2);PowerClient_Task(153);assert(counts[0x334]==3);
 reply(0x335,154);assert(power_client.query_recovered==2);
 PowerClient_Init();PowerClient_Task(0);PowerClient_Task(20);PowerClient_Task(40);
 assert(power_client.query_unanswered==2);unsigned before=counts[0x330];
 PowerClient_Task(60);assert(counts[0x330]==before); /* 离线不无限重发 */
 PowerClient_Resume(100);PowerClient_Task(100);before=counts[0x330];
 PowerClient_Resume(110);PowerClient_Task(110);assert(counts[0x330]==before);
 PowerClient_Init();PowerClient_Resume(UINT32_MAX-10U);PowerClient_Task(UINT32_MAX-10U);
 before=counts[0x332];PowerClient_Task(8);assert(counts[0x332]==before);
 PowerClient_Task(9);assert(counts[0x332]==before+1);reply(0x333,10);
 assert(power_client.query_recovered==1); /* 查询重试时基跨UINT32_MAX */
 puts("Power queries: reply recovery, no blocking, one retry, enqueue rejection and resume PASS");
}
