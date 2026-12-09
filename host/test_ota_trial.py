"""Exercise the production trial decision with modeled task progress and OTA state."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
source = (root / 'main/ota/robot_ota.c').read_text(encoding='utf-8')
progress = source[source.index('bool RobotOta_PrepareTrial('):source.index('void RobotOta_SetSerial(')]
trial = source[source.index('static void trial_check('):source.index('static esp_err_t install(')]
fixture = r'''
#include <assert.h>
#include <stdatomic.h>
#include "ota/robot_ota.h"
#define ESP_OK 0
#define ESP_LOGI(...) ((void)0)
#define ESP_LOGE(...) ((void)0)
#define pdMS_TO_TICKS(ms) (ms)
typedef int esp_err_t;
typedef struct {const char *label;} esp_partition_t;
typedef enum {ESP_OTA_IMG_VALID, ESP_OTA_IMG_PENDING_VERIFY} esp_ota_img_states_t;
static const esp_partition_t partition = {"ota_1"};
static esp_ota_img_states_t state;
static atomic_uint trial_progress;
static atomic_bool trial_active;
static uint32_t trial_expected = (1U << OTA_TASK_COUNT) - 1U;
static unsigned window, confirmed, rolled_back, stall_window;
static const esp_partition_t *esp_ota_get_running_partition(void) {return &partition;}
static int esp_ota_get_state_partition(const esp_partition_t *p, esp_ota_img_states_t *out)
{assert(p==&partition); *out=state; return ESP_OK;}
static int esp_ota_mark_app_valid_cancel_rollback(void) {confirmed++; return ESP_OK;}
static int esp_ota_mark_app_invalid_rollback_and_reboot(void) {rolled_back++; return ESP_OK;}
static void vTaskDelay(unsigned ms)
{
    assert(ms==2000);
    ++window;
    for (unsigned task=0; task<OTA_TASK_COUNT; ++task)
        if (task!=OTA_TASK_UART || window!=stall_window) RobotOta_TaskProgress(task);
}
'''
checks = r'''
static void run(esp_ota_img_states_t image, bool init_ok, unsigned stall,
                unsigned delay_count, unsigned confirm, unsigned rollback)
{
    window=confirmed=rolled_back=0;
    state=image;
    stall_window=stall;
    assert(RobotOta_PrepareTrial()==(image==ESP_OTA_IMG_PENDING_VERIFY));
    RobotOta_TaskProgress(OTA_TASK_UART); /* stale progress before window 1 */
    trial_check(init_ok);
    assert(window==delay_count && confirmed==confirm && rolled_back==rollback);
    assert(!atomic_load(&trial_active));
}
int main(void)
{
    run(ESP_OTA_IMG_VALID, true, 0, 0, 0, 0);
    run(ESP_OTA_IMG_PENDING_VERIFY, true, 0, 3, 1, 0);
    run(ESP_OTA_IMG_PENDING_VERIFY, true, 1, 3, 0, 1);
    run(ESP_OTA_IMG_PENDING_VERIFY, true, 2, 3, 0, 1);
    run(ESP_OTA_IMG_PENDING_VERIFY, false, 0, 0, 0, 1);
}
'''
with tempfile.TemporaryDirectory() as directory:
    temp = Path(directory)
    (temp / 'sdkconfig.h').write_text('#define CONFIG_ROBOT_OTA_ENABLE 1\n')
    (temp / 'test.c').write_text(fixture + progress + trial + checks, encoding='utf-8')
    subprocess.run(['gcc', '-std=c11', '-Wall', '-Wextra', '-Werror',
                    '-Wno-unused-variable', '-I', str(temp), '-I', str(root / 'main'),
                    str(temp / 'test.c'), '-o', str(temp / 'test')], check=True)
    subprocess.run([str(temp / 'test')], check=True)
    print('OTA trial: confirmed image bypass, offline progress, stalled task and init failure rollback PASS')
