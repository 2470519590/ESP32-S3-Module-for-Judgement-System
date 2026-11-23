#include "app_armor_enum.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static BSP_CanFrame_t sent;
static uint8_t send_ok = 1;
uint8_t BSP_Can_Send(uint16_t id, const uint8_t *data, uint8_t dlc)
{
  sent = (BSP_CanFrame_t){.standard_id = id, .dlc = dlc};
  if (dlc) memcpy(sent.data, data, dlc);
  return send_ok;
}
static void announce(unsigned board, unsigned fragments, uint32_t now)
{
  uint8_t uid[12]; uint32_t token = 2166136261u;
  for (unsigned i = 0; i < 12; i++) {
    uid[i] = (uint8_t)(board * 17 + i); token = (token ^ uid[i]) * 16777619u;
  }
  for (unsigned i = 0; i < fragments; i++) {
    BSP_CanFrame_t f = {.standard_id = 0x121, .dlc = 8};
    f.data[0] = armor_enum_diag.session; f.data[1] = (uint8_t)i;
    memcpy(f.data + 2, uid + i * 3, 3);
    f.data[5] = (uint8_t)token; f.data[6] = (uint8_t)(token >> 8); f.data[7] = (uint8_t)(token >> 16);
    APP_ArmorEnum_OnFrame(&f, now);
  }
}
static unsigned assign(unsigned board, uint32_t now)
{
  announce(board, 4, now); APP_ArmorEnum_Task(now);
  assert(sent.standard_id == 0x122);
  BSP_CanFrame_t ack = sent; ack.standard_id = 0x123; ack.data[7] = 0xA5;
  APP_ArmorEnum_OnFrame(&ack, now + 1);
  assert(APP_ArmorEnum_IsNodeAssigned(ack.data[1]));
  return ack.data[1];
}
int main(void)
{
  for (unsigned n = 0; n <= 4; n++) {
    APP_ArmorEnum_Init(0); APP_ArmorEnum_Task(1000);
    for (unsigned i = 1; i <= n; i++) {
      assign(i, 1100 + i * 10);
      assert(APP_ArmorEnum_ActiveNodeCount() == i);
    }
    APP_ArmorEnum_Task(3500); assert(APP_ArmorEnum_IsReady());
    assert(APP_ArmorEnum_ActiveNodeCount() == n);
  }
  /* The installed pair is complete: no discovery broadcast during steady operation. */
  APP_ArmorEnum_Init(0); APP_ArmorEnum_Task(1000);
  unsigned a = assign(1, 1100), b = assign(2, 1120);
  APP_ArmorEnum_Task(3500);
  unsigned rounds=armor_enum_diag.round_count;
  APP_ArmorEnum_Task(8500); APP_ArmorEnum_Task(240000);
  assert(APP_ArmorEnum_IsReady() && armor_enum_diag.round_count==rounds);
  assert(APP_ArmorEnum_ActiveNodeCount()==2);
  /* Missing installed board still permits discovery and preserves its UID slot. */
  APP_ArmorEnum_MarkOffline(b,240001); APP_ArmorEnum_Task(240001);
  assert(sent.standard_id==0x120 && armor_enum_diag.round_count==rounds+1);
  assert(assign(1,240100)==a); assert(APP_ArmorEnum_ActiveNodeCount()==1);
  APP_ArmorEnum_Task(242501); APP_ArmorEnum_Task(247501);
  assert(assign(2,247600)==b); assert(APP_ArmorEnum_ActiveNodeCount()==2);
  APP_ArmorEnum_Task(250001); rounds=armor_enum_diag.round_count;
  APP_ArmorEnum_Task(500000);assert(armor_enum_diag.round_count==rounds);
  /* Explicit maintenance restart still reassigns the installed pair. */
  APP_ArmorEnum_ForceRestart(500001); APP_ArmorEnum_Task(500001);
  assert(sent.standard_id==0x120);
  assert(assign(1,500100)==a);assert(assign(2,500120)==b);
  APP_ArmorEnum_Task(502501);assert(APP_ArmorEnum_ActiveNodeCount()==2);
  /* A lone board is usable immediately; a second joins on a later scan. */
  APP_ArmorEnum_Init(0);APP_ArmorEnum_Task(1000);
  a=assign(1,1100);APP_ArmorEnum_Task(3500);
  assert(APP_ArmorEnum_IsNodeAssigned(a) && APP_ArmorEnum_ActiveNodeCount()==1);
  APP_ArmorEnum_Task(8500);b=assign(2,8600);
  APP_ArmorEnum_Task(11000);rounds=armor_enum_diag.round_count;
  APP_ArmorEnum_Task(100000);assert(armor_enum_diag.round_count==rounds);
  /* Lost candidate ACK never commits a second board or clears the first. */
  APP_ArmorEnum_MarkOffline(b,100001);APP_ArmorEnum_ForceRestart(100001);APP_ArmorEnum_Task(100001);
  announce(2,4,100100);APP_ArmorEnum_Task(100100);
  APP_ArmorEnum_Task(100200);APP_ArmorEnum_Task(100300);APP_ArmorEnum_Task(100400);
  assert(APP_ArmorEnum_ActiveNodeCount()==1 && APP_ArmorEnum_IsNodeAssigned(a));
  assert(armor_enum_diag.timeout_count==1);
  APP_ArmorEnum_Task(102501);APP_ArmorEnum_Task(107501);
  assert(assign(2,107600)==b);APP_ArmorEnum_Task(110001);
  assert(APP_ArmorEnum_ActiveNodeCount()==2);
  send_ok = 0; APP_ArmorEnum_Init(0); APP_ArmorEnum_Task(1000); APP_ArmorEnum_Task(1020);
  assert(armor_enum_diag.start_tx_fail_count == 2);
  puts("incremental enumeration and hot-plug scheduler tests passed");
}
