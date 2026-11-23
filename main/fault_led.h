#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_system.h"

static inline bool fault_led_for_reset(esp_reset_reason_t reason)
{
    return reason == ESP_RST_PANIC || reason == ESP_RST_INT_WDT ||
           reason == ESP_RST_TASK_WDT || reason == ESP_RST_WDT ||
           reason == ESP_RST_CPU_LOCKUP;
}

static inline bool fault_led_red(uint32_t elapsed_ms)
{
    const uint32_t phase = elapsed_ms % 4000U;
    return phase < 2000U && phase % 400U < 200U;
}
