#pragma once
#include <stdint.h>
#include <stdbool.h>
void stress_start(void);
void stress_controller(int64_t begin, int64_t end, uint32_t age_ms, bool connected);
void stress_ble_report(int64_t time);
void stress_can_receive(uint16_t id, const uint8_t *data, uint8_t dlc);
void stress_can_send(void);
