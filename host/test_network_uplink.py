"""Run the production uplink loop with modeled Wi-Fi/socket/RTOS, on Linux/WSL.

python3 host/test_network_uplink.py
No ESP32, UART device or real network is used.
"""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
source = (ROOT / "main/main.c").read_text(encoding="utf-8")


def function(signature):
    start = source.index(signature)
    opening = source.index("{", start)
    depth = 1
    end = opening + 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[start:end]


fixture = r'''
#include <assert.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdatomic.h>
#include <string.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include "robot_protocol.h"
#include "l431_link.h"
#include "ota/robot_ota.h"
typedef unsigned TickType_t;
#define pdMS_TO_TICKS(n) (n)
#define pdPASS 1
#define portMAX_DELAY 0
#define CONFIG_ROBOT_SERVER_PORT 5005
#define CONFIG_ROBOT_TEST_MODE 0
#define REFEREE_EMERGENCY_MODE 0
#define WIFI_CONNECTED_BIT 1
#define STATUS_PERIOD_MS 100
#define DEVICE_ANNOUNCE_PERIOD_MS 2000
#define ESP_LOGW(...) ((void)0)
#define PRIu32 "u"
static const char *TAG;
static unsigned tick, id, counts[256], wifi=1, send_fail, queued_event;
static int s_status_mutex, s_events, s_identity_mutex, s_event_queue;
static bool s_device_announce_pending, s_power_online;
static bool s_referee_ready, s_local_match_active;
static unsigned s_motion, s_robot_id, s_event_queue_drops, s_udp_send_failures;
static uint8_t s_device_mac[6];
static l431_threshold_t s_threshold_state[4];
static TickType_t s_threshold_tick[4];
static bool s_threshold_seen[4];
typedef struct {
 uint16_t hp, heat, power;
 bool alive, shoot_enabled, power_on;
 uint8_t device_online_mask;
} robot_state_t;
typedef struct {robot_frame_type_t frame_type; uint16_t hp;} pending_event_t;
typedef struct {l431_event_t event; uint8_t sequence; robot_frame_type_t frame_type;} referee_persist_t;
enum {s_persist_request=1, s_persist_ack=2};
static atomic_bool s_clear_revive_pending;
static bool persist_pending,persist_ok;
static unsigned persist_acks;
static void clear_revive_requests(void) {}
static void xQueueOverwrite(int q, const referee_persist_t *item) {
 assert(q==s_persist_ack && item->sequence==7); ++persist_acks;
}
static robot_state_t s_state;
static uint32_t s_overheat_damage;
static uint8_t s_outputs_actual, s_outputs_pending, s_outputs_result;
static uint8_t s_power_emergency_actual, s_power_config_pending, s_power_config_failed;
static uint8_t s_comm_test_active,s_comm_test_result,s_comm_test_seen,s_comm_test_missing;
static uint32_t s_comm_test_runs;
static robot_status_v2_frame_t last_status;
static robot_device_health_v2_frame_t last_health;
static jmp_buf finish;
static unsigned robot_id_snapshot(void) {return id;}
static void xSemaphoreTake(int a, int b) {(void)a;(void)b;}
static void xSemaphoreGive(int a) {(void)a;}
static TickType_t xTaskGetTickCount(void) {return tick;}
static unsigned xEventGroupGetBits(int a) {(void)a;return wifi;}
static void vTaskDelay(unsigned n) {(void)n;longjmp(finish,1);}
static void vTaskDelayUntil(TickType_t *a,unsigned b) {(void)a;(void)b;longjmp(finish,1);}
static int xQueueReceive(int a,void *b,unsigned c) {(void)a;(void)c;
 if(a==s_persist_request) {
  if(!persist_pending) return 0;
  persist_pending=false; *(referee_persist_t *)b=(referee_persist_t){.frame_type=ROBOT_FRAME_HIT,.sequence=7};
  return pdPASS;
 }
 if(queued_event) { *(pending_event_t *)b=(pending_event_t){.frame_type=ROBOT_FRAME_HIT}; queued_event=0; return pdPASS; } return 0; }
static int xQueueSendToFront(int a,void *b,unsigned c) {(void)a;(void)b;(void)c;queued_event=1;return pdPASS;}
static bool enqueue_reliable_event(robot_frame_type_t t,uint8_t n) {assert(t==ROBOT_FRAME_HIT && n==7);return persist_ok;}
static void service_reliable_events(int a,const struct sockaddr_in *b) {(void)a;(void)b;}
static void xbox_ble_get_connected_address(uint8_t *p) {memset(p,0,6);}
static const char *server_ip_current(void) {return "127.0.0.1";}
static int fake_socket(int a,int b,int c) {(void)a;(void)b;(void)c;return 1;}
static int close(int a) {(void)a;return 0;}
#define socket fake_socket
static bool send_frame(int a,const struct sockaddr_in *b,const void *data,size_t n) {
 (void)a;(void)b;
 unsigned type=((const uint8_t *)data)[3]; counts[type]++;
 if(type==ROBOT_FRAME_STATUS) {assert(n==14);memcpy(&last_status,data,n);}
 if(type==ROBOT_FRAME_DEVICE_HEALTH) {assert(n==6);memcpy(&last_health,data,n);}
 return !(send_fail && type==ROBOT_FRAME_HIT);
}
'''

checks = r'''
static void cycle(unsigned robot) {
 id=s_robot_id=robot; memset(counts,0,sizeof(counts));
 s_device_announce_pending=false; /* even reconnect must announce now */
 if(!setjmp(finish)) robot_send_task(NULL);
 assert(counts[ROBOT_FRAME_DEVICE_ANNOUNCE]==1);
 assert(counts[ROBOT_FRAME_STATUS]==(robot!=0));
 assert(counts[ROBOT_FRAME_DEVICE_HEALTH]==(robot!=0));
}
int main(void) {
 (void)TAG;(void)s_referee_ready;(void)s_local_match_active;
 cycle(0); /* anonymous cold boot still registers */
 cycle(3); /* assigned cold boot, no L431 and no server downlink */
 assert(last_status.hp==0 && last_health.component_online==0);
 s_state=(robot_state_t){.hp=200,.heat=12,.power=28,.alive=true,
     .shoot_enabled=true,.device_online_mask=0x1f};
 s_referee_ready=s_power_online=true;
 cycle(3); assert(last_health.component_online==0x3f);
 s_referee_ready=s_power_online=false;
 cycle(3); /* Power node lost: gun/armor remain independently online */
 assert(last_status.hp==200 && last_health.component_online==0x3e);
 s_state.device_online_mask=0; cycle(3); assert(last_health.component_online==0);
 s_local_match_active=true;
 cycle(3);
 send_fail=1;queued_event=1; cycle(3);
 assert(counts[ROBOT_FRAME_HIT]==1 && queued_event==1);
 assert(counts[ROBOT_FRAME_STATUS]==1 && counts[ROBOT_FRAME_DEVICE_HEALTH]==1);
 wifi=0;
 persist_pending=true;
 if(!setjmp(finish)) robot_send_task(NULL);
 assert(!persist_pending && persist_acks==0);
 persist_ok=persist_pending=true;
 if(!setjmp(finish)) robot_send_task(NULL);
 assert(!persist_pending && persist_acks==1);
 puts("uplink: anonymous boot, assigned boot without UART/server response, CAN slaves independently online/lost, reconnect: PASS");
}
'''

with tempfile.TemporaryDirectory(prefix="esp32_uplink_") as directory:
    path = Path(directory)
    test = path / "test.c"
    (path / "sdkconfig.h").write_text("#define CONFIG_ROBOT_OTA_ENABLE 0\n")
    test.write_text(fixture + "\n" + "\n".join(function(signature) for signature in (
        "static void send_current_status(",
        "static void send_device_health(",
        "static void send_penalty_status(",
        "static bool send_device_announce(",
        "static void robot_send_task(",
    )) + checks, encoding="utf-8")
    subprocess.run(["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2",
                    "-fsanitize=undefined", "-I", str(path), "-I", str(ROOT / "main"), str(test),
                    "-o", str(path / "test")], check=True)
    subprocess.run([str(path / "test")], check=True)
