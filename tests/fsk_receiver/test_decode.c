#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "main/fsk_decode.h"
#include "power_fsk.h"
#include "power_frame.h"
#include "bench_payload.h"

static PowerFsk_t tx;
static FskDecoder rx;
static uint64_t elapsed;
static uint8_t level, seq;
static uint32_t expected[4];
static void Send(uint8_t cmd, uint32_t index)
{
    uint8_t p[4], frame[13];
    uint8_t size=PowerFrame_Encode(frame,seq++,cmd,p,BenchPayload(cmd,index,p));
    assert(PowerFsk_Write(&tx,frame,size));
    ++expected[cmd-1];
}
static void Run(int ppm, unsigned jitter)
{
    PowerFsk_Init(&tx,32000000U);
    FskDecoder_Init(&rx,80000000U);
    memset(expected,0,sizeof(expected));
    elapsed=0;level=0;seq=0;
    uint64_t next_fast=3200000U,next_status=32000000U;
    uint32_t fast=0,status=0, random=1;
    while(elapsed<32000000ULL*12U) {
        if(elapsed>=next_fast && fast<100U) {
            next_fast+=3200000U;
            Send(2U,fast);Send(3U,fast);Send(4U,fast++);
        }
        if(elapsed>=next_status && status<10U) {next_status+=32000000U;Send(1U,status++);}
        elapsed+=PowerFsk_NextPeriod(&tx);
        level^=1U;
        if(level) {
            uint64_t cap=elapsed*5U/2U;
            cap=(uint64_t)((int64_t)cap+(int64_t)cap*ppm/1000000);
            random = random * 1664525U + 1013904223U;
            if (jitter) cap = (uint64_t)((int64_t)cap + (int)(random % (2U*jitter+1U)) - (int)jitter);
            FskDecoder_Edge(&rx,(uint32_t)(cap+UINT32_MAX-123456U));
        }
    }
    printf("ppm=%d jitter=%u frames=%u crc=%u/%u stop=%u missing=%u period_bad=%u\n",ppm,jitter,rx.stats.frames,
        rx.stats.crc8_errors,rx.stats.crc16_errors,rx.stats.framing_errors,
        rx.stats.sequence_missing,rx.stats.period_errors);
    assert(rx.stats.frames==310U);
    assert(!rx.stats.sequence_missing && !rx.stats.duplicates && !rx.stats.framing_errors);
    assert(!rx.stats.crc8_errors && !rx.stats.crc16_errors);
    assert(!memcmp(expected,rx.stats.command_frames,sizeof(expected)));
}
int main(void)
{
    Run(0,0);Run(300,0);Run(-300,0);
    Run(0,4);Run(300,4);Run(-300,4);
    /* Corrupted frames must be reported; following valid frames must resynchronize. */
    FskDecoder_Init(&rx,80000000U);
    uint8_t payload[4]={0x5a,0x5a,0,0},frame[13];
    unsigned n=PowerFrame_Encode(frame,254U,2U,payload,4U);
    for(unsigned i=0;i<n;++i)FskDecoder_Byte(&rx,frame[i]);
    frame[8]^=1;
    for(unsigned i=0;i<n;++i)FskDecoder_Byte(&rx,frame[i]);
    assert(rx.stats.crc16_errors);
    n=PowerFrame_Encode(frame,0U,2U,payload,4U);
    for(unsigned i=0;i<n;++i)FskDecoder_Byte(&rx,frame[i]);
    assert(rx.stats.frames==2U && rx.stats.sequence_missing==1U);
    for(unsigned i=0;i<n;++i)FskDecoder_Byte(&rx,frame[i]);
    assert(rx.stats.duplicates==1U);
    frame[5]^=1;
    for(unsigned i=0;i<n;++i)FskDecoder_Byte(&rx,frame[i]);
    assert(rx.stats.crc8_errors);
    puts("production waveform -> capture timestamps -> demod -> business frame CRC: PASS");
}
