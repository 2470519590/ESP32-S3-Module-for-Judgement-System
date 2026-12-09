"""Run the production CAN task with no Wi-Fi/UDP worker or server identity."""
from pathlib import Path
import subprocess
import tempfile

root=Path(__file__).resolve().parents[1]
source=(root/'main/main.c').read_text(encoding='utf-8')
start=source.index('static void referee_can_task(void *arg)')
end=source.index('\nvoid robot_network_on_server_datagram',start)
app=source[source.index('void app_main(void)'):]
assert app.index('xTaskCreate(referee_can_task') < app.index('network = wifi_start();')
assert app.index('xTaskCreate(status_rgb_task') < app.index('network = wifi_start();')
assert app.index('xTaskCreate(controller_uart_task') < app.index('network = wifi_start();')

fixture=r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <setjmp.h>
#include "referee_match.h"
#include "app_referee_can.h"
#include "power_client.h"
#include "comm_selftest.h"
#include "ota/robot_ota.h"
#define portTICK_PERIOD_MS 1
#define portMAX_DELAY 0
#define pdPASS 1
#define BOARD_BUTTON_GPIO 6
#define BOARD_BUTTON_ACTIVE_LEVEL 1
#define ESP_LOGI(...) ((void)0)
#define ROBOT_FRAME_REFEREE_LINK_UP 1
#define ROBOT_FRAME_REFEREE_LINK_DOWN 2
static unsigned now, calls, profiles, paused, resumes;
static uint8_t last_profile;
static int s_referee_mutex;
typedef struct {l431_event_t event; uint8_t sequence;} referee_persist_t;
static int s_persist_ack;
static int xQueueReceive(int q,void *item,unsigned wait){(void)q;(void)item;assert(wait==0);return 0;}
void RefereeMatch_AckEvent(l431_event_t e,uint8_t s){(void)e;(void)s;assert(false);}
static uint8_t s_wifi_profile=0, s_motion;
static bool s_comm_test_active,s_comm_test_flash,s_controller_death_blocked,s_power_online;
static uint8_t s_comm_test_result,s_comm_test_seen,s_comm_test_missing;
static unsigned s_comm_test_runs,s_overheat_damage,s_outputs_pending,s_outputs_result,s_outputs_actual;
static unsigned s_power_config_pending,s_power_config_failed,s_power_emergency_actual;
power_client_state_t power_client;
referee_match_diagnostics_t referee_match_diagnostics;
static jmp_buf done;
static unsigned xTaskGetTickCount(void){return now;}
static void xSemaphoreTake(int a,int b){(void)a;(void)b;}
static void xSemaphoreGive(int a){(void)a;}
static int gpio_get_level(int gpio){assert(gpio==6);return now<2100;}
static bool watch_current_task(void){return true;}
static unsigned watchdog_feeds;
static int esp_task_wdt_reset(void){watchdog_feeds++;return 0;}
static uint8_t robot_id_snapshot(void){return 0;}
static bool queue_event(unsigned a,unsigned b){(void)a;(void)b;return true;}
void APP_RefereeCan_RequestGunNetworkProfile(uint8_t p){profiles++;last_profile=p;}
void APP_RefereeCan_SetMotion(uint8_t p){(void)p;}
void RefereeMatch_SetPaused(uint8_t p,uint32_t t){(void)t;if(p)paused++;else resumes++;}
uint8_t RefereeMatch_IsAlive(void){return 1;}
uint8_t PowerClient_Online(uint32_t t){(void)t;return 1;}
void RefereeMatch_Task(uint32_t t){(void)t;}
void APP_RefereeCan_Task(uint32_t t){
    assert(t==now);calls++;
    if(comm_selftest.active){
        static const uint8_t a[12]={1},b[12]={2};
        CommSelftest_Observe(0x135,a);CommSelftest_Observe(0x145,b);
        CommSelftest_Observe(0x232,NULL);CommSelftest_Observe(0x331,NULL);
    }
}
static void vTaskDelay(unsigned ticks){
    assert(ticks==1);
    if(++now==6000)longjmp(done,1);
}
'''
checks=r'''
int main(void){
    CommSelftest_Init();
    if(!setjmp(done))referee_can_task(NULL);
    assert(calls==6000 && watchdog_feeds==calls && profiles==1 && last_profile==0);
    assert(paused==1 && resumes==1 && !s_comm_test_active);
    assert(comm_selftest.started==2000 && comm_selftest.completed==5000);
    assert(s_comm_test_result==1 && s_comm_test_seen==15 && !s_comm_test_missing);
    puts("Local CAN task: runs without network worker/identity, boot profile, offline hold2s/test3s PASS");
}
'''
with tempfile.TemporaryDirectory() as d:
    p=Path(d)
    (p/'sdkconfig.h').write_text('#define CONFIG_ROBOT_OTA_ENABLE 0\n',encoding='ascii')
    (p/'test.c').write_text(fixture+source[start:end]+checks,encoding='utf-8')
    subprocess.run(['gcc','-std=c11','-Wall','-Wextra','-Werror','-O2',
                    '-I',str(p),'-I',str(root/'main'),'-I',str(root/'main/referee'),
                    str(p/'test.c'),str(root/'main/referee/comm_selftest.c'),'-o',str(p/'test')],check=True)
    subprocess.run([str(p/'test')],check=True)
