#pragma once

#include <stdbool.h>
#include <stdint.h>

/*
 * Scan the embedded docs whitelist and connect the strongest available controller.
 * Reports are retained for the formal UART0 control-frame task.
 */
void xbox_ble_start(void);
bool xbox_ble_get_latest_report(uint8_t report[16], bool *connected,
                                uint32_t *age_ms);

/* Actual connected peer in printed byte order, zeros while disconnected.
 * Server assignment does not select, persist, or replace the BLE controller. */
void xbox_ble_get_connected_address(uint8_t address[6]);
/* Address, connection and report age from the same BLE state. */
void xbox_ble_get_link(uint8_t address[6], bool *connected, uint32_t *age_ms);
