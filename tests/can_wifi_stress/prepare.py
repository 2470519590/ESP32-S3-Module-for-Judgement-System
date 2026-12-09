"""Generate an instrumented copy of production sources in ignored build output."""
from pathlib import Path
import shutil

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DEST = ROOT / "build/stress_sources/main"
DEST.mkdir(parents=True, exist_ok=True)
shutil.copytree(ROOT / "main", DEST, dirs_exist_ok=True)
shutil.copy2(HERE / "stress.c", DEST / "stress.c")
shutil.copy2(HERE / "stress.h", DEST / "stress.h")


def replace(path, before, after):
    text = path.read_text(encoding="utf-8")
    if text.count(before) != 1:
        raise RuntimeError(f"Instrumentation anchor changed: {path}: {before[:70]}")
    path.write_text(text.replace(before, after), encoding="utf-8")


replace(DEST / "main.c", '#include "xbox_ble.h"', '#include "xbox_ble.h"\n#include "stress.h"\n#include "esp_timer.h"')
replace(DEST / "main.c", "        APP_RefereeCan_Task(now);", "        APP_RefereeCan_Task(now);\n        stress_can_send();")
replace(DEST / "main.c", "        uint8_t report[16] = {0}; uint32_t age_ms", "        int64_t stress_begin = esp_timer_get_time();\n        uint8_t report[16] = {0}; uint32_t age_ms")
replace(DEST / "main.c", "        vTaskDelayUntil(&last, pdMS_TO_TICKS(10));", "        stress_controller(stress_begin, esp_timer_get_time(), age_ms, connected);\n        vTaskDelayUntil(&last, pdMS_TO_TICKS(10));")
replace(DEST / "main.c", "    wifi_start();", "    wifi_start();\n    stress_start();")
replace(DEST / "main.c", '    ESP_LOGI(TAG, "Firmware version: %s", firmware_version);',
        '    ESP_LOGI(TAG, "Firmware version: %s", firmware_version);\n    esp_log_level_set("*", ESP_LOG_NONE);')
replace(DEST / "xbox_ble.c", '#include "xbox_ble.h"', '#include "xbox_ble.h"\n#include "stress.h"')
replace(DEST / "xbox_ble.c", "            s_report_time_us = esp_timer_get_time();", "            s_report_time_us = esp_timer_get_time();\n            stress_ble_report(s_report_time_us);")
replace(DEST / "referee/can_transport.c", '#include "bsp_can.h"', '#include "bsp_can.h"\n#include "stress.h"')
replace(DEST / "referee/can_transport.c", "        bsp_can_diagnostics.rx_count++;", "        bsp_can_diagnostics.rx_count++;\n        stress_can_receive(frame->standard_id, frame->data, frame->dlc);")
with (DEST / "referee/can_transport.c").open("a", encoding="utf-8") as f:
    f.write('''
void stress_twai_status(uint32_t *completed, uint32_t *tec, uint32_t *rec, uint32_t *state) {
    twai_status_info_t s = {0};
    if (node && twai_get_status_info_v2(node, &s) == ESP_OK) {
        *completed=bsp_can_diagnostics.tx_count-s.msgs_to_tx-s.tx_failed_count;
        *tec=s.tx_error_counter; *rec=s.rx_error_counter; *state=s.state;
    }
}
void stress_twai_queue(uint32_t *pending, uint32_t *missed, uint32_t *overrun) {
    twai_status_info_t status = {0};
    if (node && twai_get_status_info_v2(node, &status) == ESP_OK) {
        *pending=status.msgs_to_rx; *missed=status.rx_missed_count; *overrun=status.rx_overrun_count;
    }
}
''')
replace(DEST / "CMakeLists.txt", 'SRCS "main.c" "xbox_ble.c"', 'SRCS "main.c" "xbox_ble.c" "stress.c"')
replace(DEST / "CMakeLists.txt", 'driver bt)', 'driver bt esp_timer)')
replace(DEST / "CMakeLists.txt", 'configure_file("../docs/手柄名单.txt"', f'configure_file("{(ROOT / "docs/手柄名单.txt").as_posix()}"')
release_config = ROOT / "build_ota_release/sdkconfig"
config = (release_config if release_config.exists() else ROOT / "sdkconfig").read_text(encoding="utf-8")
config = "\n".join(line for line in config.splitlines() if not any(
    f"CONFIG_{prefix}" in line for prefix in ("PARTITION_TABLE_", "SECURE_SIGNED_", "SECURE_BOOT_BUILD_SIGNED_BINARIES",
                                              "SECURE_BOOT_SIGNING_KEY", "BOOTLOADER_APP_ROLLBACK_ENABLE", "ROBOT_OTA_")))
config += "\nCONFIG_PARTITION_TABLE_SINGLE_APP_LARGE=y\n"
config = config.replace('CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG=y', '# CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG is not set')
config = config.replace('# CONFIG_ESP_CONSOLE_UART_DEFAULT is not set', 'CONFIG_ESP_CONSOLE_UART_DEFAULT=y')
(ROOT / "build/stress_sources/sdkconfig").write_text(config, encoding="utf-8")
print(DEST)
