#pragma once

#include <stddef.h>
#include <stdbool.h>
#include "sdkconfig.h"

#if CONFIG_ROBOT_OTA_ENABLE
#include <stdatomic.h>
extern atomic_bool vehicle_diag_active;
static inline bool VehicleDiag_Active(void)
{
    return atomic_load_explicit(&vehicle_diag_active, memory_order_relaxed);
}
void VehicleDiag_Start(void);
void VehicleDiag_Stop(void);
int VehicleDiag_Format(char *json, size_t capacity);
#else
static inline bool VehicleDiag_Active(void) { return false; }
#endif
