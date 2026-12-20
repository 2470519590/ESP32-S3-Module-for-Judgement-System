"""Execute production command bridge/UART loop for END→START, without a board."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
source = (root / "main/main.c").read_text(encoding="utf-8")


def function(signature):
    start = source.rindex(signature)  # Skip forward declarations.
    opening = source.index("{", start)
    depth, end = 1, opening + 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[start:end]


frame_start = source.index("typedef struct __attribute__((packed)) {", source.index("static bool uart_start("))
frame_end = source.index("} controller_state_frame_t;", frame_start) + len("} controller_state_frame_t;")
fixture = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <setjmp.h>
#include "controller_motion.h"
typedef unsigned TickType_t;
#define portTICK_PERIOD_MS 1
#define portMAX_DELAY 0
#define pdMS_TO_TICKS(n) (n)
#define UART_NUM_0 0
static bool s_controller_death_blocked, s_local_match_active,s_comm_test_active;
static int s_referee_mutex, s_status_mutex;
static struct {unsigned heat;} s_state;
static unsigned s_overheat_damage;
static unsigned s_motion, frame_count;
static uint8_t command_result;
static uint8_t captured[14];
static jmp_buf stop;
static unsigned xTaskGetTickCount(void) {return 100;}
static void xSemaphoreTake(int a,int b) {(void)a;(void)b;}
static void xSemaphoreGive(int a) {(void)a;}
#include <stdatomic.h>
static atomic_bool s_clear_revive_pending;
static void robot_network_set_status(unsigned h,bool a,bool s) {(void)h;(void)a;(void)s;}
#define ROBOT_HP_MAX 300
static uint8_t RefereeMatch_Command(uint8_t c,uint16_t v,uint8_t n,uint8_t p,uint32_t t,uint32_t now)
{(void)c;(void)v;(void)n;(void)p;(void)t;(void)now;return command_result;}
static bool xbox_ble_get_latest_report(uint8_t *r,bool *connected,uint32_t *age)
{ memset(r,255,16);*connected=true;*age=0;return true; }
static bool controller_selection_safe(const uint8_t *r) {(void)r;return true;}
static void wifi_gesture(uint8_t d,bool f,bool s) {(void)d;(void)f;(void)s;}
static bool watch_current_task(void){return true;}
static unsigned watchdog_feeds;
static int esp_task_wdt_reset(void){assert(frame_count==watchdog_feeds+1);watchdog_feeds++;return 0;}
static void uart_write_bytes(int n,const void *p,size_t size)
{(void)n;assert(size==14);memcpy(captured,p,size);frame_count++;}
static void vTaskDelayUntil(TickType_t *t,unsigned n)
{(void)t;assert(n==10);longjmp(stop,1);}
'''
checks = r'''
static void cycle(bool allowed)
{
 if(!setjmp(stop)) controller_uart_task(NULL);
 assert(captured[0]==0xC3 && captured[1]==0x3C && captured[3]==3);
 assert(captured[13]==crc8_atm(captured,13));
 if(allowed) assert(captured[4]!=0 && captured[9]!=0 && captured[11]!=0);
 else for(unsigned i=4;i<13;i++)assert(captured[i]==0);
}
int main(void)
{
 cycle(true); /* no CAN peer / no match at startup does not gate input */
 assert(!execute_referee_command(0xC2,1,0,0,0,0));cycle(true);
 assert(!atomic_load(&s_clear_revive_pending));
 command_result=1;assert(execute_referee_command(0xC1,2,0,0,0,0));cycle(true);
 command_result=0;assert(!execute_referee_command(0xC1,3,0,0,0,0));cycle(true);
 s_controller_death_blocked=true;cycle(false);
 assert(frame_count==5);
 s_controller_death_blocked=false;
 command_result=3;assert(execute_referee_command(0xC2,4,0,0,0,0)==3);cycle(true);
 s_controller_death_blocked=true;
 assert(execute_referee_command(0xC1,5,0,0,0,0)==3);cycle(false);
 s_controller_death_blocked=false;s_comm_test_active=true;cycle(false);
 s_comm_test_active=false;cycle(true);
 puts("controller: END preserves control, death blocks control, START resets, valid 100Hz framing PASS");
}
'''
with tempfile.TemporaryDirectory(prefix="controller_end_") as directory:
    path = Path(directory)
    (path / "test.c").write_text(fixture + source[frame_start:frame_end] + "\n" + "\n".join(
        function(signature) for signature in (
            "static uint8_t execute_referee_command(", "static uint8_t crc8_atm(",
            "static uint16_t read_u16le(", "static int8_t xbox_axis_to_i8(",
            "static void controller_uart_task(")) + checks, encoding="utf-8")
    subprocess.run(["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2",
                    "-fsanitize=undefined", "-I", str(root / "main"), str(path / "test.c"),
                    "-o", str(path / "test")], check=True)
    subprocess.run([str(path / "test")], check=True)
