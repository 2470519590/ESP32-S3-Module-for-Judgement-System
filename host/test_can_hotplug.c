/* Exercise the production CAN scheduler against boards obeying the existing
 * reset-on-0x120 protocol. No armor firmware modifications are required. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../main/referee/app_referee_can.c"
#include "../main/referee/app_armor_threshold.c"
uint8_t APP_ArmorThresholdStore_Load(uint32_t values[4][2]) { (void)values; return 0; }
uint8_t APP_ArmorThresholdStore_Save(const uint32_t values[4][2]) { (void)values; return 1; }
static uint32_t Token(const uint8_t *uid);
static uint16_t Crc(const uint8_t *uid);

typedef struct { uint8_t present, id, session, fragment, uid[12]; uint32_t due, last_query; } Board;
static Board boards[4];
static uint32_t tick;
static BSP_CanFrame_t queue[128];
static unsigned rd, wr;
static unsigned armor_queries[4];
static unsigned gun_queries, gun_led_queries, gun_present;
static uint32_t gun_shots;
static void push(BSP_CanFrame_t f) { assert(wr - rd < 128); queue[wr++ % 128] = f; }
uint8_t BSP_Can_Init(void) { return 1; }
void BSP_Can_Task(uint32_t now_ms) { (void)now_ms; }
uint8_t BSP_Can_TxIdle(void) { return 1; }
uint8_t BSP_Can_Read(BSP_CanFrame_t *f) { if (rd == wr) return 0; *f = queue[rd++ % 128]; return 1; }
uint8_t BSP_Can_Send(uint16_t id, const uint8_t *data, uint8_t dlc)
{
  if(id==0x231){
    gun_queries++;
    if (gun_present) {
      BSP_CanFrame_t reply = {.standard_id=0x232,.dlc=8};
      for (unsigned index = 0; index < 4; index++) reply.data[index] = (uint8_t)(gun_shots >> (8U * index));
      push(reply);
    }
  }
  if(id==0x233){
    gun_led_queries++;
    assert(dlc==8);
    for(unsigned i=0;i<8;i++)assert(data[i]==0);
    if (gun_present) push((BSP_CanFrame_t){.standard_id=0x234,.dlc=8});
  }
  for (unsigned i = 0; i < 4; i++) {
    Board *b = &boards[i]; if (!b->present) continue;
    if (id == 0x120) {
      b->id = 0; b->session = data[0]; b->fragment = 0; b->due = tick + 5 + i * 20;
    } else if (id == 0x122 && b->session == data[0] && Token(b->uid) == APP_RefereeCan_ReadLe24(data + 2) && Crc(b->uid) == APP_RefereeCan_ReadLe16(data + 5)) {
      b->id = data[1]; b->fragment = 4;
      BSP_CanFrame_t ack = {.standard_id = 0x123, .dlc = 8}; memcpy(ack.data, data, 8); ack.data[7] = 0xA5; push(ack);
    } else if (b->id && id == APP_ArmorEnum_BusinessId(b->id, 4)) {
      uint32_t gap = tick - b->last_query;
      if (armor_queries[i]) assert(gap >= 100U);
      b->last_query = tick;
      armor_queries[i]++;
      BSP_CanFrame_t reply = {.standard_id = APP_ArmorEnum_BusinessId(b->id, 5), .dlc = 8};
      reply.data[0] = 1; push(reply);
    }
  }
  (void)dlc; return 1;
}
/* Test uses the production token/CRC helpers, not a second enumeration engine. */
#include "../main/referee/app_armor_enum.c"
static void run_at_tick(unsigned duration, unsigned task_period)
{
  unsigned end = tick + duration;
  while (tick < end) {
    tick++; referee_elapsed_ms = tick;
    for (unsigned i = 0; i < 4; i++) {
      Board *b = &boards[i];
      if (!b->present || b->fragment >= 4 || tick < b->due) continue;
      uint32_t token = Token(b->uid);
      BSP_CanFrame_t f = {.standard_id = 0x121, .dlc = 8};
      f.data[0] = b->session; f.data[1] = b->fragment;
      memcpy(f.data + 2, b->uid + b->fragment * 3, 3);
      f.data[5] = (uint8_t)token; f.data[6] = (uint8_t)(token >> 8); f.data[7] = (uint8_t)(token >> 16);
      push(f); b->fragment++; b->due = tick + 2;
    }
    if (tick % task_period == 0U) APP_RefereeCan_Task(tick);
  }
}
static void run(unsigned duration) { run_at_tick(duration, 1U); }
int main(void)
{
  for (unsigned i=0;i<4;i++) {
    for(unsigned j=0;j<12;j++)boards[i].uid[j]=(uint8_t)(i*17+j);
    boards[i].fragment=4;
  }
  APP_RefereeCan_Init("V1.0.0");run(4000);
  assert(APP_ArmorEnum_ActiveNodeCount()==0 && !referee_can_monitor.gun_online && gun_queries>=38);
  boards[0].present=1;run(5500);
  assert(APP_ArmorEnum_ActiveNodeCount()==1 && referee_can_monitor.armor_nodes[0].online);
  const uint8_t first_id=boards[0].id;
  unsigned single_before=armor_queries[0];
  run(1000);assert(armor_queries[0]-single_before==10 && armor_queries[1]==0);
  gun_present=1;gun_shots=513;run(200);
  assert(referee_can_monitor.gun_online && referee_can_monitor.shot_count==0);
  boards[1].present=1;run(8000);
  assert(boards[0].id==first_id);
  assert(APP_ArmorEnum_ActiveNodeCount()==2);
  uint8_t old[2]={boards[0].id,boards[1].id};
  unsigned rounds=armor_enum_diag.round_count;
  const uint8_t profiles[]={0,1,2,0};
  for(unsigned i=0;i<4;i++){
    unsigned before=gun_queries;
    APP_RefereeCan_RequestGunNetworkProfile(profiles[i]);run(1000);
    assert(gun_queries-before==10 && referee_can_monitor.gun_online);
    assert(APP_ArmorEnum_ActiveNodeCount()==2);
  }
  run_at_tick(1000, 10);
  unsigned before_first=armor_queries[0], before_second=armor_queries[1];
  run_at_tick(240000, 10);
  assert(armor_enum_diag.round_count==rounds); /* no scan for imaginary board3/4 */
  assert(armor_queries[0]-before_first==2400 && armor_queries[1]-before_second==2400);
  BSP_CanFrame_t ack = {.standard_id=0x123,.dlc=8,.data={armor_enum_diag.session,old[1],0,0,0,0,0,0xA5}};
  APP_ArmorEnumNode_t previous = armor_enum_diag.nodes[old[1]-1U];
  ack.data[2]=(uint8_t)previous.token;ack.data[3]=(uint8_t)(previous.token>>8);ack.data[4]=(uint8_t)(previous.token>>16);
  ack.data[5]=(uint8_t)previous.uid_crc16;ack.data[6]=(uint8_t)(previous.uid_crc16>>8);
  uint32_t last_rx = referee_can_monitor.armor_nodes[old[1]-1U].last_rx_tick;
  uint32_t invalid = armor_enum_diag.invalid_frame_count;
  push(ack);run(1);
  assert(armor_enum_diag.invalid_frame_count==invalid+1 && referee_can_monitor.armor_nodes[old[1]-1U].last_rx_tick==last_rx);
  gun_shots++;run(100);assert(referee_can_monitor.shot_count==1);
  gun_present=0;boards[1].present=0;run(1500);
  assert(APP_ArmorEnum_ActiveNodeCount()==1 && !referee_can_monitor.gun_online);
  unsigned led_before = gun_led_queries;
  gun_shots=3;gun_present=1;run(200);
  assert(referee_can_monitor.gun_online && referee_can_monitor.shot_count==1 && gun_led_queries>led_before);
  gun_shots++;run(100);assert(referee_can_monitor.shot_count==2);
  run(8000);assert(boards[0].id==old[0]);
  single_before=armor_queries[0];before_second=armor_queries[1];
  run(1000);assert(armor_queries[0]-single_before==10 && armor_queries[1]==before_second);
  boards[1].present=1;boards[1].id=0;boards[1].fragment=4;run(8000);
  assert(APP_ArmorEnum_ActiveNodeCount()==2 && boards[1].id==old[1]);
  run(4000);rounds=armor_enum_diag.round_count;
  before_first=armor_queries[0];before_second=armor_queries[1];run(20000);
  assert(armor_enum_diag.round_count==rounds);
  assert(armor_queries[0]-before_first==200 && armor_queries[1]-before_second==200);
  for (unsigned index=0;index<BSP_CAN_RX_QUEUE_LEN+8U;index++)
    push((BSP_CanFrame_t){.standard_id=0x700,.dlc=0});
  const unsigned queued = wr-rd;
  const unsigned before = gun_queries;
  referee_next_gun_query_ms = tick+1U;
  run(1);
  assert(wr-rd == queued-BSP_CAN_RX_QUEUE_LEN+1U && gun_queries == before+1U);
  run(1);
  assert(rd == wr);
  tick += 450U;
  before_first=armor_queries[0];before_second=armor_queries[1];
  APP_RefereeCan_Task(tick);run(99);
  assert(armor_queries[0]-before_first==1 && armor_queries[1]-before_second==1);
  puts("CAN hotplug: 10 Hz per board, stable IDs, stale ACK, gun rebase, no redundant scans or catch-up PASS");
}
