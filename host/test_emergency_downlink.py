"""Compile the production downlink worker with modeled socket/queue dependencies."""
from pathlib import Path
import subprocess
import tempfile
root=Path(__file__).resolve().parents[1]
s=(root/"main/main.c").read_text(encoding="utf-8")
a=s.index("static void downlink_command_task(")
b=s.index("\nstatic void dispatch_referee_command",a)
fixture = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <setjmp.h>
#include <netinet/in.h>
#include "robot_protocol.h"
#define REFEREE_EMERGENCY_MODE 1
#define REFEREE_COMMAND_IGNORED 3
#define pdMS_TO_TICKS(n) (n)
#define pdPASS 1
#define portMAX_DELAY 0
#define ESP_LOGW(...) ((void)0)
#define RELIABLE_EVENT_CAPACITY 1
#define RobotOta_TaskProgress(task) ((void)0)
static bool s_local_match_active;
static int s_referee_mutex,s_reliable_mutex,s_downlink_queue;
static bool referee_locked;
typedef struct {uint8_t frame_type,referee_command;uint16_t hp;uint8_t node,profile;uint32_t threshold,transaction_id;struct sockaddr_in peer;} downlink_command_t;
static struct {uint8_t outputs_pending,outputs_result,outputs_sequence;} power_client;
static struct {struct {uint8_t frame_type;uint32_t transaction_id;} persisted;} s_reliable_events[1];
static unsigned index_, force_calls, starts, hp, ack_count, end_calls;
static uint8_t results[8], cache[256];static uint32_t last_start;
static jmp_buf finish;
static int fake_socket(int a,int b,int c){(void)a;(void)b;(void)c;return 1;}
#define socket fake_socket
static void xSemaphoreTake(int a,int b){(void)b;if(a==s_referee_mutex){assert(!referee_locked);referee_locked=true;}}
static void xSemaphoreGive(int a){if(a==s_referee_mutex){assert(referee_locked);referee_locked=false;}}
static bool persist_reliable_events(void){assert(!referee_locked);return true;}
static bool RefereeMatch_IsPaused(void){return false;}
static bool RefereeMatch_IsWarmingUp(void){return false;}
static void RefereeMatch_ForcePower(bool on){(void)on;force_calls++;}
static bool find_completed_downlink(uint8_t t,uint32_t tx,uint8_t *r)
{(void)t;if(!cache[tx])return false;*r=cache[tx]-1;return true;}
static void remember_completed_downlink(uint8_t t,uint32_t tx,uint8_t r){(void)t;assert(!referee_locked);cache[tx]=r+1;}
static void send_server_ack(int s,const struct sockaddr_in *p,uint8_t t,uint32_t tx,uint8_t r)
{(void)s;(void)p;(void)t;(void)tx;assert(!referee_locked);results[ack_count++]=r;}
static unsigned now;
static uint8_t execute_referee_command(uint8_t c,uint32_t tx,uint16_t h,uint8_t n,uint8_t p,uint32_t v)
{(void)tx;(void)h;(void)n;(void)p;(void)v;
 if(c==0xC1){if(now-last_start<10000)return 3;last_start=now;starts++;hp=300;return 0;}
 if(c==0xC2)end_calls++;return 3;
}
static int xQueueReceive(int q,downlink_command_t *w,unsigned wait)
{(void)q;(void)wait;
 static const unsigned types[]={0x87,0x88,0x82,0x81,0x81,0x81,0x81};
 static const unsigned txs[]={1,2,3,4,5,6,4};
 static const unsigned times[]={100,200,300,10000,11000,20000,30000};
 if(index_==7)longjmp(finish,1);
 now=times[index_];*w=(downlink_command_t){.frame_type=types[index_],.transaction_id=txs[index_],
 .referee_command=types[index_]==0x81?0xC1:0xC2};index_++;return pdPASS;
}
'''
checks = r'''

int main(void){hp=280;s_local_match_active=true;s_referee_mutex=1;
 if(!setjmp(finish))downlink_command_task(NULL);
 assert(!force_calls && end_calls==1 && starts==2 && hp==300 && s_local_match_active);
 assert(ack_count==7 && results[0]==3 && results[1]==3 && results[2]==3);
 assert(results[3]==0 && results[4]==3 && results[5]==0 && results[6]==0);
 puts("downlink worker: ignored power/END, START interval and transaction dedup PASS");}
'''
with tempfile.TemporaryDirectory() as d:
 p=Path(d)
 (p/"test.c").write_text(fixture+s[a:b]+checks,encoding="utf-8")
 subprocess.run(["gcc","-std=c11","-Wall","-Wextra","-Werror","-Wno-misleading-indentation","-O2","-I",str(root/"main"),str(p/"test.c"),"-o",str(p/"test")],check=True)
 subprocess.run([str(p/"test")],check=True)
