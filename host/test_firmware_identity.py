"""Compile production assignment and reliable-event functions against NVS/RTOS stubs."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
source = (root / "main/main.c").read_text(encoding="utf-8")


def function(signature):
    start = source.index(signature + "\n{")
    opening = source.index("{", start)
    depth, end = 1, opening + 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[start:end]


fixture = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <inttypes.h>
#include <netinet/in.h>
#include "robot_protocol.h"
#define RELIABLE_EVENT_CAPACITY 4
#define portMAX_DELAY 0
#define NVS_READWRITE 0
#define ESP_OK 0
#define pdMS_TO_TICKS(n) (n)
#define RELIABLE_RETRY_MS 100
#define RELIABLE_RETRY_BACKOFF_MS 1000
#define ESP_LOGW(...) ((void)0)
typedef uint32_t TickType_t;
typedef int nvs_handle_t;
typedef int esp_err_t;
static int s_identity_mutex, s_reliable_mutex;
static uint8_t s_robot_id, saved_id;
static bool s_device_announce_pending;
static unsigned writes, commits, persists;
static uint32_t tick;
static unsigned send_count;
static TickType_t xTaskGetTickCount(void) {return tick;}
static bool send_frame(int sock,const struct sockaddr_in *server,const void *frame,size_t n)
{(void)sock;(void)server;(void)frame;(void)n;send_count++;return true;}
typedef struct {uint8_t frame_type, robot_id, l431_sequence; uint32_t transaction_id;} persisted_t;
typedef struct {persisted_t persisted; uint8_t attempts; unsigned next_send_tick;} reliable_event_t;
static reliable_event_t s_reliable_events[4];
static void xSemaphoreTake(int a,int b) {(void)a;(void)b;}
static void xSemaphoreGive(int a) {(void)a;}
static int nvs_open(const char *s,int mode,nvs_handle_t *h) {(void)s;(void)mode;*h=1;return 0;}
static int nvs_set_u8(nvs_handle_t h,const char *key,uint8_t value) {
 (void)h;assert(!strcmp(key,"robot_id"));saved_id=value;writes++;return 0;
}
static int nvs_commit(nvs_handle_t h) {(void)h;commits++;return 0;}
static void nvs_close(nvs_handle_t h) {(void)h;}
static uint8_t robot_id_snapshot(void) {return s_robot_id;}
static bool persist_reliable_events(void) {persists++;return true;}
static uint32_t esp_random(void) {return 99;}
'''
checks = r'''
int main(void) {
 uint8_t stale_mac[6]={1,2,3,4,5,6}, zero[6]={0};
 assert(!save_assignment(3,stale_mac));
 assert(saved_id==3 && s_robot_id==3 && s_device_announce_pending);
 assert(!save_assignment(4,zero));
 assert(saved_id==4 && writes==2 && commits==2);
 assert(save_assignment(0,stale_mac)==1);
 assert(writes==2);
 /* An earlier free slot must not hide a matching pending event later. */
 s_reliable_events[2].persisted=(persisted_t){ROBOT_FRAME_DEATH,4,7,123};
 assert(enqueue_reliable_event(ROBOT_FRAME_DEATH,7));
 assert(s_reliable_events[0].persisted.frame_type==0 && persists==0);
 assert(enqueue_reliable_event(ROBOT_FRAME_REVIVE,8));
 assert(s_reliable_events[0].persisted.frame_type==ROBOT_FRAME_REVIVE && persists==1);
 /* Clearing an ended match removes only obsolete approvals, keeps death/revive. */
 s_reliable_events[3].persisted=(persisted_t){ROBOT_FRAME_REVIVE_REQUEST,4,9,888};
 clear_revive_requests();
 assert(!s_reliable_events[3].persisted.frame_type);
 assert(s_reliable_events[2].persisted.frame_type==ROBOT_FRAME_DEATH);
 /* Retry deadlines span tick rollover; attempts do not wrap back to fast retry. */
 memset(s_reliable_events,0,sizeof(s_reliable_events));
 s_reliable_events[0].persisted=(persisted_t){ROBOT_FRAME_DEATH,4,10,999};
 tick=UINT32_MAX-50U; service_reliable_events(0,NULL);
 assert(send_count==1 && s_reliable_events[0].attempts==1);
 tick=20; service_reliable_events(0,NULL); assert(send_count==1);
 tick=49; service_reliable_events(0,NULL); assert(send_count==2);
 s_reliable_events[0].attempts=255; s_reliable_events[0].next_send_tick=49;
 service_reliable_events(0,NULL);
 assert(s_reliable_events[0].attempts==255 && s_reliable_events[0].next_send_tick==1049);
 return 0;
}
'''
with tempfile.TemporaryDirectory(prefix="esp32_identity_") as folder:
    test = Path(folder) / "identity.c"
    test.write_text(fixture + function(
        "static uint8_t save_assignment(uint8_t robot_id, const uint8_t mac[6])") + function(
        "static bool enqueue_reliable_event(robot_frame_type_t frame_type, uint8_t l431_sequence)") + function(
        "static void clear_revive_requests(void)") + function(
        "static void service_reliable_events(int sock, const struct sockaddr_in *server)") + checks,
        encoding="utf-8")
    binary = Path(folder) / "identity"
    subprocess.run(["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2",
                    "-fsanitize=undefined", "-I", str(root / "main"), str(test),
                    "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
print("firmware: assignment stores robot ID only; stale/zero MAC ignored; reliable event dedup across empty slots: PASS")
