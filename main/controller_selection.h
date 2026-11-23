#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define CONTROLLER_LIST_MAX 32U
#define CONTROLLER_SCAN_MS 2500U
#define CONTROLLER_RETRY_MS 500U
#define CONTROLLER_COOLDOWN_US INT64_C(10000000)

typedef struct {
    uint8_t address[6]; /* Printed MAC order. */
    int32_t rssi_sum;
    uint16_t samples;
    int64_t retry_after_us;
} controller_candidate_t;

static inline int controller_hex(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static inline bool controller_address_equal(const uint8_t a[6], const uint8_t b[6])
{
    for (unsigned i = 0; i < 6U; ++i)
        if (a[i] != b[i]) return false;
    return true;
}

/* Accept whole MAC lines, leaving labels and comments as documentation. */
static inline bool controller_parse_mac(const char *line, size_t length, uint8_t mac[6])
{
    while (length && (*line == ' ' || *line == '\t' || *line == '\r')) { ++line; --length; }
    while (length && (line[length - 1U] == ' ' || line[length - 1U] == '\t' ||
                      line[length - 1U] == '\r')) --length;
    if (length != 17U && length != 12U) return false;
    bool nonzero = false;
    for (unsigned i = 0; i < 6U; ++i) {
        const unsigned offset = i * (length == 17U ? 3U : 2U);
        const int high = controller_hex(line[offset]), low = controller_hex(line[offset + 1U]);
        if (high < 0 || low < 0) return false;
        if (length == 17U && i < 5U && line[offset + 2U] != ':') return false;
        mac[i] = (uint8_t)((high << 4) | low);
        nonzero |= mac[i] != 0U;
    }
    return nonzero;
}

static inline size_t controller_load_list(const char *text, size_t length,
                                          controller_candidate_t *list, size_t capacity)
{
    size_t count = 0U, start = 0U;
    for (size_t end = 0; end <= length; ++end) {
        if (end < length && text[end] != '\n') continue;
        uint8_t mac[6];
        if (controller_parse_mac(text + start, end - start, mac)) {
            size_t i = 0U;
            while (i < count && !controller_address_equal(list[i].address, mac)) ++i;
            if (i == count) {
                if (count == capacity) return SIZE_MAX;
                list[count] = (controller_candidate_t){0};
                for (unsigned j = 0; j < 6U; ++j) list[count].address[j] = mac[j];
                ++count;
            }
        }
        start = end + 1U;
    }
    return count;
}

static inline void controller_scan_reset(controller_candidate_t *list, size_t count)
{
    for (size_t i = 0; i < count; ++i) { list[i].rssi_sum = 0; list[i].samples = 0U; }
}

static inline void controller_observe(controller_candidate_t *item, int8_t rssi)
{
    if (rssi == 127 || item->samples == UINT16_MAX) return;
    item->rssi_sum += rssi;
    ++item->samples;
}

static inline int controller_choose(const controller_candidate_t *list, size_t count,
                                    int64_t now_us)
{
    int best = -1;
    for (size_t i = 0; i < count; ++i) {
        if (!list[i].samples || now_us < list[i].retry_after_us) continue;
        if (best < 0 || (int64_t)list[i].rssi_sum * list[best].samples >
                        (int64_t)list[best].rssi_sum * list[i].samples) best = (int)i;
    }
    return best; /* Equal RSSI preserves whitelist order. */
}
