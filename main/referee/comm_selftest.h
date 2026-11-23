#pragma once
#include <stdint.h>
typedef struct {
    uint32_t started, completed, press_at, runs;
    uint8_t active, result, seen, missing, pressing, latched;
    uint8_t armor_uid[4][12], armor_count;
} comm_selftest_t;
/* result: 0未测试、1通过、2失败。seen bit0/1装甲、bit2枪管、bit3电管。 */
extern comm_selftest_t comm_selftest;
void CommSelftest_Init(void);
void CommSelftest_Button(uint32_t now,uint8_t pressed);
void CommSelftest_Tick(uint32_t now);
void CommSelftest_Observe(uint16_t id,const uint8_t *uid);
uint8_t CommSelftest_RedFlash(uint32_t now);
