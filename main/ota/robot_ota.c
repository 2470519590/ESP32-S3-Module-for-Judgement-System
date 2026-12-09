#include "robot_ota.h"
#include "ota_lan.h"

#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_app_desc.h"
#include "esp_heap_caps.h"
#include "esp_https_ota.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "esp_task_wdt.h"
#include "nvs.h"
#if CONFIG_ROBOT_OTA_BENCH_UART
#include "driver/uart.h"
#else
#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"
#endif

#define OTA_STACK 10240
#define OTA_LINE_MAX 384
#define INTERNAL_RAM (MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT)

static const char *TAG = "robot_ota";
extern const char ota_ca[] asm("_binary_robot_ota_ca_start");
static atomic_uint trial_progress;
static atomic_bool trial_active;
static atomic_uchar connected_wifi_profile = UINT8_MAX;
static uint32_t trial_expected;
static uint8_t device_serial[8];

uint8_t RobotOta_BootWifiProfile(uint8_t power_on_profile)
{
    nvs_handle_t nvs;
    if (nvs_open("robot", NVS_READWRITE, &nvs) != ESP_OK) return power_on_profile;
    uint8_t profile = UINT8_MAX;
    if (nvs_get_u8(nvs, "ota_wifi", &profile) == ESP_OK) {
        esp_err_t err = nvs_erase_key(nvs, "ota_wifi");
        if (err == ESP_OK) err = nvs_commit(nvs);
        if (err != ESP_OK) ESP_LOGW(TAG, "Clear OTA Wi-Fi profile: %s", esp_err_to_name(err));
    }
    nvs_close(nvs);
    if (esp_reset_reason() != ESP_RST_SW || profile >= 3U)
        return power_on_profile;
    ESP_LOGI(TAG, "OTA restart: reconnecting Wi-Fi profile=%u", (unsigned)profile + 1U);
    return profile;
}

void RobotOta_SetConnectedWifiProfile(uint8_t profile)
{
    atomic_store_explicit(&connected_wifi_profile, profile, memory_order_relaxed);
}

bool RobotOta_PrepareTrial(void)
{
    esp_ota_img_states_t state;
    const bool pending = esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) == ESP_OK &&
                         state == ESP_OTA_IMG_PENDING_VERIFY;
    atomic_store(&trial_active, pending);
    return pending;
}

void RobotOta_TaskProgress(robot_ota_task_t task)
{
    if (atomic_load_explicit(&trial_active, memory_order_relaxed))
        atomic_fetch_or_explicit(&trial_progress, 1U << task, memory_order_relaxed);
}
void RobotOta_SetSerial(const uint8_t serial[8]) { memcpy(device_serial, serial, sizeof(device_serial)); }

static void elf_id(const esp_app_desc_t *desc, char out[65])
{
    static const char digits[] = "0123456789abcdef";
    for (size_t i = 0; i < sizeof(desc->app_elf_sha256); ++i) {
        out[2 * i] = digits[desc->app_elf_sha256[i] >> 4];
        out[2 * i + 1] = digits[desc->app_elf_sha256[i] & 15];
    }
    out[64] = '\0';
}

static void print_status(void)
{
    const esp_partition_t *running = esp_ota_get_running_partition();
    esp_ota_img_states_t state = ESP_OTA_IMG_UNDEFINED;
    (void)esp_ota_get_state_partition(running, &state);
    const esp_app_desc_t *app = esp_app_get_description();
    char id[65];
    elf_id(app, id);
    esp_netif_ip_info_t ip = {0};
    esp_netif_t *sta = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    if (sta && esp_netif_is_netif_up(sta)) (void)esp_netif_get_ip_info(sta, &ip);
    ESP_LOGI(TAG, "OTA_STATUS slot=%s state=%lu version=%.32s variant=%s elf=%s ip=" IPSTR
             " serial=%02x%02x%02x%02x%02x%02x%02x%02x",
             running->label, (unsigned long)state, app->version, ROBOT_OTA_VARIANT, id, IP2STR(&ip.ip),
             device_serial[0], device_serial[1], device_serial[2], device_serial[3],
             device_serial[4], device_serial[5], device_serial[6], device_serial[7]);
}

static void trial_check(bool initialization_ok)
{
    const esp_partition_t *running = esp_ota_get_running_partition();
    esp_ota_img_states_t state;
    if (esp_ota_get_state_partition(running, &state) != ESP_OK || state != ESP_OTA_IMG_PENDING_VERIFY)
        return;

    ESP_LOGI(TAG, "OTA_TRIAL slot=%s; local tasks only", running->label);
#ifdef REFEREE_OTA_TRIAL_FAULT
    ESP_ERROR_CHECK(esp_task_wdt_add(NULL));
    ESP_LOGW(TAG, "OTA_TRIAL_FAULT withholding watchdog feed");
    for (;;) vTaskDelay(pdMS_TO_TICKS(100));
#endif
    uint32_t missing = 0;
    (void)atomic_exchange(&trial_progress, 0);
    /* 三段各两秒，覆盖 5 s 看门狗窗口；离线轮询同样计作任务进展。 */
    for (unsigned i = 0; initialization_ok && i < 3; ++i) {
        vTaskDelay(pdMS_TO_TICKS(2000));
        missing |= trial_expected & ~atomic_exchange(&trial_progress, 0);
    }
    atomic_store(&trial_active, false);
    if (initialization_ok && !missing) {
        esp_err_t err = esp_ota_mark_app_valid_cancel_rollback();
        if (err == ESP_OK) {
            ESP_LOGI(TAG, "OTA_CONFIRMED slot=%s", running->label);
            return;
        }
        ESP_LOGE(TAG, "OTA confirm failed: %s", esp_err_to_name(err));
    }
    ESP_LOGE(TAG, "OTA_TRIAL_FAILED init=%d missing_tasks=0x%x", initialization_ok, (unsigned)missing);
    esp_err_t err = esp_ota_mark_app_invalid_rollback_and_reboot();
    ESP_LOGE(TAG, "OTA rollback could not be requested: %s", esp_err_to_name(err));
}

static esp_err_t install(const char *url, const char *expected_id)
{
    const esp_http_client_config_t http = {
        .url = url, .cert_pem = ota_ca, .common_name = "robot-ota.local",
        .timeout_ms = 8000, .disable_auto_redirect = true,
    };
    const esp_https_ota_config_t config = {.http_config = &http};
    esp_https_ota_handle_t handle = NULL;
    size_t free_start = heap_caps_get_free_size(INTERNAL_RAM);
    size_t largest = heap_caps_get_largest_free_block(INTERNAL_RAM);
    heap_caps_monitor_local_minimum_free_size_start();
    esp_err_t err = esp_https_ota_begin(&config, &handle);
    if (err != ESP_OK) goto end;

    esp_app_desc_t incoming;
    char id[65];
    err = esp_https_ota_get_img_desc(handle, &incoming);
    if (err != ESP_OK) goto end;
    elf_id(&incoming, id);
    if (memcmp(incoming.project_name, esp_app_get_description()->project_name, sizeof(incoming.project_name)) ||
        strcmp(id, expected_id)) {
        ESP_LOGE(TAG, "Image selection mismatch: product=%.32s elf=%s", incoming.project_name, id);
        err = ESP_ERR_INVALID_VERSION;
        goto end;
    }
    const esp_partition_t *target = esp_ota_get_next_update_partition(NULL);
    const int length = esp_https_ota_get_image_size(handle);
    if (!target || length <= 0 || (size_t)length > target->size) {
        err = ESP_ERR_INVALID_SIZE;
        goto end;
    }
    ESP_LOGI(TAG, "OTA_DOWNLOAD target=%s bytes=%d version=%.32s elf=%s", target->label, length, incoming.version, id);
    const TickType_t start = xTaskGetTickCount();
    int next_report = 128 * 1024;
    do {
        err = esp_https_ota_perform(handle);
        int read = esp_https_ota_get_image_len_read(handle);
        if (read >= next_report) {
            ESP_LOGI(TAG, "OTA_PROGRESS %d/%d", read, length);
            ota_lan_progress(read, length);
            next_report = read + 128 * 1024;
        }
        size_t block = heap_caps_get_largest_free_block(INTERNAL_RAM);
        if (block < largest) largest = block;
        if (err == ESP_ERR_HTTPS_OTA_IN_PROGRESS && xTaskGetTickCount() - start > pdMS_TO_TICKS(120000)) {
            err = ESP_ERR_TIMEOUT;
            goto end;
        }
    } while (err == ESP_ERR_HTTPS_OTA_IN_PROGRESS);
    if (err != ESP_OK) goto end;
    if (!esp_https_ota_is_complete_data_received(handle)) {
        err = ESP_ERR_INVALID_SIZE;
        goto end;
    }
    err = esp_https_ota_finish(handle); /* Validates the signature before selecting the new slot. */
    handle = NULL;
end:
    if (handle) esp_https_ota_abort(handle);
    size_t minimum = heap_caps_get_minimum_free_size(INTERNAL_RAM);
    heap_caps_monitor_local_minimum_free_size_stop();
    ESP_LOGI(TAG, "OTA_RAM free_before=%u min=%u largest_sampled=%u stack_free=%u",
             (unsigned)free_start, (unsigned)minimum, (unsigned)largest,
             (unsigned)uxTaskGetStackHighWaterMark(NULL));
    return err;
}

static esp_err_t install_with_time(const char *url, const char *id, int64_t epoch)
{
    const struct timeval now = {.tv_sec = (time_t)epoch};
    if (settimeofday(&now, NULL) != 0) return ESP_FAIL;
    esp_err_t err = install(url, id);
    if (err != ESP_OK) ESP_LOGE(TAG, "OTA_ERROR %s", esp_err_to_name(err));
    else ESP_LOGI(TAG, "OTA_STAGED elf=%s; rebooting for trial", id);
    return err;
}

static void reboot_staged(void)
{
    vTaskDelay(pdMS_TO_TICKS(200));
    const uint8_t profile = atomic_load_explicit(&connected_wifi_profile, memory_order_relaxed);
    if (profile < 3U) {
        nvs_handle_t nvs;
        esp_err_t err = nvs_open("robot", NVS_READWRITE, &nvs);
        if (err == ESP_OK) {
            err = nvs_set_u8(nvs, "ota_wifi", profile);
            if (err == ESP_OK) err = nvs_commit(nvs);
            nvs_close(nvs);
        }
        if (err != ESP_OK) ESP_LOGW(TAG, "Save OTA Wi-Fi profile: %s", esp_err_to_name(err));
    }
    esp_restart();
}

static void command(char *line)
{
    if (!strcmp(line, "ota status")) {
        print_status();
        return;
    }
    if (strncmp(line, "ota install ", 12) != 0) return;
    char *save = NULL;
    char *id = strtok_r(line + 12, " ", &save);
    char *stamp = strtok_r(NULL, " ", &save);
    char *url = strtok_r(NULL, " ", &save);
    char *end = NULL;
    long long epoch = stamp ? strtoll(stamp, &end, 10) : 0;
    if (!id || strlen(id) != 64 || strspn(id, "0123456789abcdef") != 64 ||
        !stamp || *end || epoch < 1704067200LL || epoch >= 4102444800LL ||
        !url || strncmp(url, "https://", 8) || strtok_r(NULL, " ", &save)) {
        ESP_LOGE(TAG, "OTA_ERROR bad maintenance command");
        return;
    }
    ota_lan_stop_diagnostic();
    if (install_with_time(url, id, epoch) == ESP_OK) reboot_staged();
}

static void maintenance(void *arg)
{
    const bool lan_ready = ota_lan_start(device_serial);
#if CONFIG_ROBOT_OTA_BENCH_UART
    esp_err_t err = uart_driver_install(UART_NUM_0, 512, 0, 0, NULL, 0);
#else
    usb_serial_jtag_driver_config_t config = USB_SERIAL_JTAG_DRIVER_CONFIG_DEFAULT();
    esp_err_t err = usb_serial_jtag_driver_install(&config);
    if (err == ESP_OK) usb_serial_jtag_vfs_use_driver();
#endif
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "OTA console: %s", esp_err_to_name(err));
    }
    /* Confirm only once the next upgrade and the local recovery console can start. */
    trial_check(arg != NULL && lan_ready && err == ESP_OK);
    print_status();
    char line[OTA_LINE_MAX];
    size_t used = 0;
    bool overflow = false;
    for (;;) {
        if (ota_lan_poll(install_with_time)) reboot_staged();
        if (err != ESP_OK) {
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }
        uint8_t byte;
#if CONFIG_ROBOT_OTA_BENCH_UART
        int read = uart_read_bytes(UART_NUM_0, &byte, 1, pdMS_TO_TICKS(50));
#else
        int read = usb_serial_jtag_read_bytes(&byte, 1, pdMS_TO_TICKS(50));
#endif
        if (read != 1) continue;
        if (byte == '\r' || byte == '\n') {
            if (used && !overflow) {
                line[used] = 0;
                command(line);
            }
            used = 0;
            overflow = false;
        } else if (used < sizeof(line) - 1 && byte >= 32 && byte < 127) {
            line[used++] = (char)byte;
        } else {
            overflow = true;
        }
    }
}

void RobotOta_Start(bool storage_ok, bool startup_ok, uint32_t expected_tasks)
{
    trial_expected = expected_tasks;
    if (xTaskCreate(maintenance, "ota_maintenance", OTA_STACK,
                    storage_ok && startup_ok ? (void *)1 : NULL, 3, NULL) == pdPASS) return;
    ESP_LOGE(TAG, "OTA task creation failed");
    const esp_partition_t *running = esp_ota_get_running_partition();
    esp_ota_img_states_t state;
    if (esp_ota_get_state_partition(running, &state) == ESP_OK && state == ESP_OTA_IMG_PENDING_VERIFY)
        (void)esp_ota_mark_app_invalid_rollback_and_reboot();
}
