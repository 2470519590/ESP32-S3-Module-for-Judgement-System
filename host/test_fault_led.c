#include <assert.h>
#include <stdio.h>
#include "fault_led.h"

int main(void)
{
    const esp_reset_reason_t faults[] = {
        ESP_RST_PANIC, ESP_RST_TASK_WDT, ESP_RST_INT_WDT, ESP_RST_WDT, ESP_RST_CPU_LOCKUP
    };
    for (unsigned index = 0; index < sizeof(faults) / sizeof(faults[0]); index++)
        assert(fault_led_for_reset(faults[index]));
    assert(!fault_led_for_reset(ESP_RST_POWERON));
    assert(!fault_led_for_reset(ESP_RST_SW));
    assert(!fault_led_for_reset(ESP_RST_BROWNOUT));

    for (uint32_t cycle = 0; cycle < 8000U; cycle += 4000U) {
        for (uint32_t pulse = 0; pulse < 2000U; pulse += 400U) {
            assert(fault_led_red(cycle + pulse));
            assert(fault_led_red(cycle + pulse + 199U));
            assert(!fault_led_red(cycle + pulse + 200U));
            assert(!fault_led_red(cycle + pulse + 399U));
        }
        for (uint32_t elapsed = 2000U; elapsed < 4000U; elapsed++)
            assert(!fault_led_red(cycle + elapsed));
    }
    assert(fault_led_red(8000U));
    puts("Fault LED: reset classification, five 400 ms pulses and two seconds dark PASS");
}
