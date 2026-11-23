#pragma once
#include <stdint.h>

/* PDF 第7页：热量状态使用剩余额度。经确认，将空缺边界归入低百分比档。 */
static inline uint32_t PowerRules_Limit(uint16_t hp, uint16_t used_heat)
{
    unsigned h = ((uint32_t)hp * 100U + 150U) / 300U;
    unsigned remaining = used_heat >= 200U ? 0U : ((200U - used_heat) * 100U + 100U) / 200U;
    unsigned a, b;
    if (h >= 91U) a = 20;
    else if (h >= 61U) a = 10;
    else if (h >= 21U) a = 15;
    else a = 30; /* 0..20% */
    if (remaining >= 76U) b = 30;
    else if (remaining >= 51U) b = 20;
    else if (remaining >= 26U) b = 10;
    else b = 5; /* 0..25% */
    return (a + b) * 500U;
}
