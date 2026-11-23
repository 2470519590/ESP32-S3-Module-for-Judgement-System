#pragma once
#include <stdint.h>

typedef struct {
    uint32_t edges, period_errors, uart_bytes, framing_errors;
    uint32_t frames, crc8_errors, crc16_errors, format_errors;
    uint32_t sequence_missing, duplicates, command_frames[4];
    uint32_t period_min, period_max;
    uint8_t last_sequence, have_sequence, last_payload[4][4];
} FskStats;
typedef struct {
    FskStats stats;
    uint32_t hz, previous_capture;
    uint32_t periods[3], period_sum;
    uint8_t period_count, period_index;
    uint64_t time, sample_at;
    uint8_t have_edge, previous_bit, receiving, data_bit, byte;
    uint8_t frame[13], length;
} FskDecoder;
void FskDecoder_Init(FskDecoder *d, uint32_t capture_hz);
void FskDecoder_Edge(FskDecoder *d, uint32_t capture);
/* Also exercised directly with damaged streams in host tests. */
void FskDecoder_Byte(FskDecoder *d, uint8_t byte);
