#include "fsk_decode.h"
#include <string.h>

static uint8_t Crc8(const uint8_t *p, unsigned n)
{
    uint8_t crc = 0;
    while (n--) {
        crc ^= *p++;
        for (unsigned b = 0; b < 8; ++b)
            crc = (crc & 1U) ? (uint8_t)((crc >> 1) ^ 0x8cU) : (uint8_t)(crc >> 1);
    }
    return crc;
}
static uint16_t Crc16(const uint8_t *p, unsigned n)
{
    uint16_t crc = 0xffffU;
    while (n--) {
        crc ^= *p++;
        for (unsigned b = 0; b < 8; ++b)
            crc = (crc & 1U) ? (uint16_t)((crc >> 1) ^ 0xa001U) : (uint16_t)(crc >> 1);
    }
    return crc;
}
static void Drop(FskDecoder *d)
{
    --d->length;
    memmove(d->frame, d->frame + 1, d->length);
}
void FskDecoder_Init(FskDecoder *d, uint32_t capture_hz)
{
    *d = (FskDecoder){.hz = capture_hz, .previous_bit = 1U};
    d->stats.period_min = UINT32_MAX;
}
void FskDecoder_Byte(FskDecoder *d, uint8_t byte)
{
    d->frame[d->length++] = byte;
    for (;;) {
        if (d->length < 2U) return;
        if (d->frame[0] != 0x5aU || d->frame[1] != 0x5aU) { Drop(d); continue; }
        if (d->length < 6U) return;
        if (Crc8(d->frame, 5U) != d->frame[5]) { ++d->stats.crc8_errors; Drop(d); continue; }
        unsigned n = d->frame[2] | ((unsigned)d->frame[3] << 8);
        if (n < 2U || n > 4U) { ++d->stats.format_errors; Drop(d); continue; }
        if (d->length < 7U) return;
        uint8_t cmd = d->frame[6];
        if (cmd < 1U || cmd > 4U || n != (cmd == 1U ? 2U : cmd == 4U ? 3U : 4U)) {
            ++d->stats.format_errors; Drop(d); continue;
        }
        if (d->length < n + 9U) return;
        uint16_t crc = (uint16_t)(d->frame[n + 7U] | ((uint16_t)d->frame[n + 8U] << 8));
        if (Crc16(d->frame, n + 7U) != crc) { ++d->stats.crc16_errors; Drop(d); continue; }
        uint8_t seq = d->frame[4];
        if (d->stats.have_sequence) {
            uint8_t delta = (uint8_t)(seq - d->stats.last_sequence);
            if (!delta) ++d->stats.duplicates;
            else d->stats.sequence_missing += delta - 1U;
        }
        d->stats.have_sequence = 1U;
        d->stats.last_sequence = seq;
        ++d->stats.frames;
        ++d->stats.command_frames[cmd - 1U];
        memcpy(d->stats.last_payload[cmd - 1U], d->frame + 7U, n);
        d->length = 0U;
        return;
    }
}
void FskDecoder_Edge(FskDecoder *d, uint32_t capture)
{
    ++d->stats.edges;
    if (!d->have_edge) { d->have_edge = 1U; d->previous_capture = capture; return; }
    uint32_t period = capture - d->previous_capture;
    d->previous_capture = capture;
    d->time += period;
    if (period < d->stats.period_min) d->stats.period_min = period;
    if (period > d->stats.period_max) d->stats.period_max = period;
    /* Detect missed edges/no signal separately; never pretend that a long period is data 0. */
    if ((uint64_t)period * 40000U < d->hz || (uint64_t)period * 20000U > d->hz) {
        ++d->stats.period_errors;
        d->receiving = 0U; d->previous_bit = 1U;
        d->period_count = d->period_index = 0U;
        d->period_sum = 0U;
        memset(d->periods, 0, sizeof(d->periods));
        return;
    }
    /* The tones differ by only ~11 capture ticks per period at 80 MHz.
       Measure across three carrier cycles (~100 us, below one 208 us symbol)
       so individual edge/half-cycle jitter does not become a false start bit.
       Timestamp this measurement at the centre of its actual window. */
    d->period_sum -= d->periods[d->period_index];
    d->periods[d->period_index] = period;
    d->period_sum += period;
    d->period_index = (uint8_t)((d->period_index + 1U) % 3U);
    if (d->period_count < 3U) {
        if (++d->period_count < 3U) return;
    }
    uint8_t bit = (uint64_t)d->period_sum * 30000U < (uint64_t)d->hz * 3U;
    uint64_t mid = d->time - d->period_sum / 2U;
    if (!d->receiving) {
        if (d->previous_bit && !bit) {
            d->receiving = 1U; d->data_bit = 0U; d->byte = 0U;
            /* Crossing lies between the previous and current estimates. */
            d->sample_at = mid - period / 2U + (uint64_t)d->hz * 3U / (2U * 4800U);
        }
    } else if (mid >= d->sample_at) {
        if (d->data_bit < 8U) {
            d->byte |= (uint8_t)(bit << d->data_bit++);
            /* Less than one capture tick of rounding per bit; resync at every start bit. */
            d->sample_at += d->hz / 4800U;
        } else {
            if (bit) { ++d->stats.uart_bytes; FskDecoder_Byte(d, d->byte); }
            else ++d->stats.framing_errors;
            d->receiving = 0U;
        }
    }
    d->previous_bit = bit;
}
