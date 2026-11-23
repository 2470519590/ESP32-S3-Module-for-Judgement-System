#include "stress.h"
#include "bsp_can.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "esp_system.h"
#include "lwip/sockets.h"
#include "lwip/inet.h"
#include <string.h>
#include <inttypes.h>
#include <stdio.h>

/* Only the generated test image includes this module. No runtime rate limiting
 * or recovery is installed in the production controller/CAN paths. */
typedef struct {
    uint32_t run, can_fps, wifi_bps, can_tx, can_tx_fail, can_rx, can_gap, can_bad;
    uint32_t wifi_tx, wifi_fail, ctrl_count, ctrl_disconnected, ctrl_stale;
    uint32_t ctrl_gap_max, ctrl_exec_max, ctrl_late_max, ctrl_over_11ms;
    uint32_t age_max, ble_count, ble_gap_max, ctrl_gap_hist[256], late_hist[256];
    uint32_t can_rx_expected, can_tx_seq, wifi_seq;
    int64_t start, ctrl_last, ctrl_due, ble_last;
} stats_t;
static stats_t s;
static portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;
static uint32_t can_sent_schedule, wifi_sent_schedule;
static uint16_t can_schedule_run, wifi_schedule_run;
static uint16_t crc16(const uint8_t *data, unsigned n) {
    uint16_t crc=0xffff;
    while(n--) { crc ^= (uint16_t)*data++ << 8;
        for(unsigned bit=0;bit<8;bit++) crc=(crc&0x8000)?(crc<<1)^0x1021:crc<<1;
    }
    return crc;
}
static uint32_t u32(const uint8_t *p) {
    return (uint32_t)p[0]|(uint32_t)p[1]<<8|(uint32_t)p[2]<<16|(uint32_t)p[3]<<24;
}
void stress_controller(int64_t begin, int64_t end, uint32_t age, bool connected) {
    portENTER_CRITICAL(&mux);
    if(s.run) {
        if(s.ctrl_last) {
            uint32_t gap=(uint32_t)(begin-s.ctrl_last);
            if(gap>s.ctrl_gap_max) s.ctrl_gap_max=gap;
            s.ctrl_gap_hist[gap/100<255?gap/100:255]++;
            if(gap>11000) s.ctrl_over_11ms++;
        } else s.ctrl_due=begin;
        int64_t late=begin-s.ctrl_due;
        uint32_t positive=late>0?late:0;
        s.late_hist[positive/100<255?positive/100:255]++;
        if(positive>s.ctrl_late_max) s.ctrl_late_max=positive;
        s.ctrl_due+=10000;
        s.ctrl_last=begin;
        uint32_t exec=end-begin;
        if(exec>s.ctrl_exec_max) s.ctrl_exec_max=exec;
        s.ctrl_count++;
        if(!connected) s.ctrl_disconnected++;
        if(age>100) s.ctrl_stale++;
        if(age!=UINT32_MAX && age>s.age_max) s.age_max=age;
    }
    portEXIT_CRITICAL(&mux);
}
void stress_ble_report(int64_t time) {
    portENTER_CRITICAL(&mux);
    if(s.run) {
        if(s.ble_last && time-s.ble_last>s.ble_gap_max) s.ble_gap_max=time-s.ble_last;
        s.ble_last=time; s.ble_count++;
    }
    portEXIT_CRITICAL(&mux);
}
void stress_can_receive(uint16_t id, const uint8_t *data, uint8_t dlc) {
    if(id!=0x6e1) return;
    portENTER_CRITICAL(&mux);
    if(s.run && dlc==8 && (data[0]|data[1]<<8)==s.run) {
        if(crc16(data,6)!=(data[6]|data[7]<<8)) s.can_bad++;
        else {
            uint32_t seq=u32(data+2);
            if(seq!=s.can_rx_expected) s.can_gap++;
            s.can_rx_expected=seq+1; s.can_rx++;
        }
    }
    portEXIT_CRITICAL(&mux);
}
void stress_can_send(void) {
    uint32_t run, fps, seq; int64_t start;
    portENTER_CRITICAL(&mux);
    run=s.run; fps=s.can_fps; start=s.start; seq=s.can_tx_seq;
    portEXIT_CRITICAL(&mux);
    if(!run || !fps) return;
    if(can_schedule_run!=run) {can_schedule_run=run; can_sent_schedule=0;}
    uint32_t due=(esp_timer_get_time()-start)*fps/1000000;
    while(can_sent_schedule<due) {
        uint8_t data[8]={run,run>>8,seq,seq>>8,seq>>16,seq>>24};
        uint16_t crc=crc16(data,6); data[6]=crc; data[7]=crc>>8;
        bool ok=BSP_Can_Send(0x6e0,data,8);
        portENTER_CRITICAL(&mux);
        if(ok) {s.can_tx++; s.can_tx_seq=++seq;} else s.can_tx_fail++;
        portEXIT_CRITICAL(&mux);
        can_sent_schedule++;
    }
}
void stress_twai_status(uint32_t*,uint32_t*,uint32_t*,uint32_t*);
void stress_twai_queue(uint32_t*,uint32_t*,uint32_t*);
static void snapshot(int sock, const struct sockaddr_in *peer) {
    stats_t copy;
    portENTER_CRITICAL(&mux); copy=s; portEXIT_CRITICAL(&mux);
    char text[4096]; size_t pos=0;
    pos+=snprintf(text+pos,sizeof(text)-pos,"{");
#define NUM(name,value) pos+=snprintf(text+pos,sizeof(text)-pos,"\"%s\":%lld,",name,(long long)(value))
#define VALUE(name) NUM(#name,copy.name)
    VALUE(run); VALUE(can_fps); VALUE(wifi_bps); VALUE(can_tx); VALUE(can_tx_fail);
    VALUE(can_rx); VALUE(can_gap); VALUE(can_bad); VALUE(wifi_tx); VALUE(wifi_fail);
    VALUE(ctrl_count); VALUE(ctrl_disconnected); VALUE(ctrl_stale); VALUE(ctrl_gap_max);
    VALUE(ctrl_exec_max); VALUE(ctrl_late_max); VALUE(ctrl_over_11ms); VALUE(age_max);
    VALUE(ble_count); VALUE(ble_gap_max);
#undef VALUE
    NUM("uptime_us",esp_timer_get_time()); NUM("elapsed_us",esp_timer_get_time()-copy.start);
    NUM("heap",esp_get_free_heap_size()); NUM("heap_min",esp_get_minimum_free_heap_size());
    NUM("reset_reason",esp_reset_reason());
    uint32_t done=0,tec=0,rec=0,state=0; stress_twai_status(&done,&tec,&rec,&state);
    NUM("tx_completed_total",done); NUM("tec",tec); NUM("rec",rec); NUM("can_state",state);
    NUM("rx_drop_total",bsp_can_diagnostics.rx_drop_count);
    NUM("bus_errors_total",bsp_can_diagnostics.error_count);
    NUM("tx_errors_total",bsp_can_diagnostics.tx_error_count);
    NUM("bus_off_total",bsp_can_diagnostics.bus_off_count);
    uint32_t pending=0,missed=0,overrun=0; stress_twai_queue(&pending,&missed,&overrun);
    NUM("rx_pending",pending); NUM("rx_missed_total",missed); NUM("rx_overrun_total",overrun);
    NUM("rx_consumed_total",bsp_can_diagnostics.rx_count);
    int8_t power=0; esp_wifi_get_max_tx_power(&power); NUM("tx_power_quarter_dbm",power);
    wifi_ap_record_t ap={0}; esp_err_t wifi=esp_wifi_sta_get_ap_info(&ap);
    NUM("wifi_connected",wifi==ESP_OK); NUM("rssi",ap.rssi);
#undef NUM
    pos+=snprintf(text+pos,sizeof(text)-pos,"\"ctrl_gap_hist_100us\":[");
    for(unsigned i=0;i<256;i++) pos+=snprintf(text+pos,sizeof(text)-pos,"%s%lu",i?",":"",(unsigned long)copy.ctrl_gap_hist[i]);
    pos+=snprintf(text+pos,sizeof(text)-pos,"],\"ctrl_late_hist_100us\":[");
    for(unsigned i=0;i<256;i++) pos+=snprintf(text+pos,sizeof(text)-pos,"%s%lu",i?",":"",(unsigned long)copy.late_hist[i]);
    pos+=snprintf(text+pos,sizeof(text)-pos,"]}");
    sendto(sock,text,pos,0,(const struct sockaddr*)peer,sizeof(*peer));

}
static void command_task(void *arg) {
    int sock=socket(AF_INET,SOCK_DGRAM,IPPROTO_IP);
    struct sockaddr_in local={.sin_family=AF_INET,.sin_port=htons(5010),.sin_addr.s_addr=htonl(INADDR_ANY)};
    bind(sock,(const struct sockaddr*)&local,sizeof(local));
    while(1) {
        char text[128]; struct sockaddr_in peer; socklen_t len=sizeof(peer);
        int n=recvfrom(sock,text,sizeof(text)-1,0,(struct sockaddr*)&peer,&len);
        if(n<=0) continue;
        text[n]=0;
        unsigned run,fps,bps;
        if(sscanf(text,"RUN %u %u %u",&run,&fps,&bps)==3) {
            esp_wifi_set_max_tx_power(84);
            portENTER_CRITICAL(&mux);
            memset(&s,0,sizeof(s)); s.run=run; s.can_fps=fps; s.wifi_bps=bps; s.start=esp_timer_get_time();
            portEXIT_CRITICAL(&mux);
        } else if(!strcmp(text,"STOP")) {
            portENTER_CRITICAL(&mux); s.can_fps=s.wifi_bps=0; portEXIT_CRITICAL(&mux);
        }
        snapshot(sock,&peer);
    }
}
static void wifi_load_task(void *arg) {
    int sock=socket(AF_INET,SOCK_DGRAM,IPPROTO_IP);
    struct timeval timeout={.tv_sec=0,.tv_usec=10000};
    setsockopt(sock,SOL_SOCKET,SO_SNDTIMEO,&timeout,sizeof(timeout));
    struct sockaddr_in peer={.sin_family=AF_INET,.sin_port=htons(5012)};
    inet_pton(AF_INET,CONFIG_ROBOT_SERVER_IP,&peer.sin_addr);
    uint8_t data[1200]; memset(data,0x5a,sizeof(data));
    while(1) {
        uint32_t run,bps,seq; int64_t start;
        portENTER_CRITICAL(&mux); run=s.run; bps=s.wifi_bps; seq=s.wifi_seq; start=s.start; portEXIT_CRITICAL(&mux);
        if(run && bps) {
            if(wifi_schedule_run!=run) {wifi_schedule_run=run; wifi_sent_schedule=0;}
            uint32_t due=(esp_timer_get_time()-start)*bps/(8ULL*sizeof(data)*1000000);
            while(wifi_sent_schedule<due) {
                memcpy(data,&run,4); memcpy(data+4,&seq,4);
                int sent=sendto(sock,data,sizeof(data),0,(const struct sockaddr*)&peer,sizeof(peer));
                portENTER_CRITICAL(&mux);
                if(sent==sizeof(data)) {s.wifi_tx++; s.wifi_seq=++seq;} else s.wifi_fail++;
                portEXIT_CRITICAL(&mux);
                wifi_sent_schedule++;
            }
        }
        vTaskDelay(1);
    }
}
void stress_start(void) {
    xTaskCreate(command_task,"stress_cmd",8192,NULL,3,NULL);
    xTaskCreate(wifi_load_task,"stress_wifi",4096,NULL,4,NULL);
}
