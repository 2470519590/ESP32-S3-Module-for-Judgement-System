#include "../main/controller_selection.h"

/* Freestanding host DLL: no target SDK or Windows C runtime is needed. */
void *memset(void *destination, int value, size_t length)
{
    unsigned char *p = destination;
    while (length--) *p++ = (unsigned char)value;
    return destination;
}

void *memcpy(void *destination, const void *source, size_t length)
{
    unsigned char *d = destination;
    const unsigned char *s = source;
    while (length--) *d++ = *s++;
    return destination;
}

__declspec(dllexport) int test_selection(void)
{
    const char text[] = "R1\nB3:00:14:62:56:60\r\nR2\n3f3734caa450\n"
                        "B3:00:14:62:56:60\n00:00:00:00:00:00\ninvalid\n";
    controller_candidate_t list[2];
    const size_t count = controller_load_list(text, sizeof(text) - 1U, list, 2U);
    if (count != 2U || list[0].address[0] != 0xB3 || list[1].address[5] != 0x50) return 1;
    if (controller_load_list(text, sizeof(text) - 1U, list, 1U) != SIZE_MAX) return 2;
    controller_load_list(text, sizeof(text) - 1U, list, 2U);
    if (controller_choose(list, count, 0) != -1) return 3;
    controller_observe(&list[0], -80);
    controller_observe(&list[0], -20); /* mean -50, not peak -20 */
    controller_observe(&list[1], -40);
    controller_observe(&list[1], 127); /* unavailable RSSI */
    if (controller_choose(list, count, 0) != 1 || list[1].samples != 1U) return 4;
    list[1].retry_after_us = CONTROLLER_COOLDOWN_US;
    if (controller_choose(list, count, 0) != 0) return 5;
    controller_scan_reset(list, count);
    if (controller_choose(list, count, CONTROLLER_COOLDOWN_US) != -1) return 6;
    controller_observe(&list[0], -50);
    controller_observe(&list[1], -40);
    if (controller_choose(list, count, CONTROLLER_COOLDOWN_US - 1) != 0) return 7;
    if (controller_choose(list, count, CONTROLLER_COOLDOWN_US) != 1) return 8;
    controller_scan_reset(list, count);
    controller_observe(&list[0], -40);
    controller_observe(&list[1], -40);
    if (controller_choose(list, count, CONTROLLER_COOLDOWN_US) != 0) return 9;
    return 0;
}

__declspec(dllexport) int test_list(const char *text, size_t length)
{
    controller_candidate_t list[CONTROLLER_LIST_MAX];
    return (int)controller_load_list(text, length, list, CONTROLLER_LIST_MAX);
}
