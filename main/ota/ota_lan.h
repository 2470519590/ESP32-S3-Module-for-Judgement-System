#pragma once

#include <stdint.h>
#include <stdbool.h>
#include "esp_err.h"

typedef esp_err_t (*ota_lan_install_t)(const char *url, const char *elf, int64_t epoch);
bool ota_lan_start(const uint8_t serial[8]);
bool ota_lan_poll(ota_lan_install_t install);
void ota_lan_progress(int bytes, int total);
void ota_lan_stop_diagnostic(void);
