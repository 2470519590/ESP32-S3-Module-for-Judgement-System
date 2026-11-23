#pragma once
#include <stdint.h>
#include <stdbool.h>
typedef int esp_err_t;
#define ESP_OK 0
#define GPIO_NUM_15 15
#define GPIO_NUM_16 16
#define TWAI_MODE_NORMAL 0
typedef void *twai_handle_t;
typedef enum {TWAI_STATE_STOPPED, TWAI_STATE_RUNNING, TWAI_STATE_BUS_OFF, TWAI_STATE_RECOVERING} twai_state_t;
typedef struct {unsigned tx_queue_len, rx_queue_len;} twai_general_config_t;
#define TWAI_GENERAL_CONFIG_DEFAULT(tx,rx,mode) ((twai_general_config_t){0})
typedef struct {unsigned brp,tseg_1,tseg_2,sjw; bool triple_sampling;} twai_timing_config_t;
typedef struct {unsigned unused;} twai_filter_config_t;
#define TWAI_FILTER_CONFIG_ACCEPT_ALL() ((twai_filter_config_t){0})
typedef struct {
    twai_state_t state;
    uint32_t msgs_to_tx, bus_error_count, rx_missed_count, rx_overrun_count;
    uint32_t tx_failed_count, arb_lost_count, tx_error_counter, rx_error_counter;
} twai_status_info_t;
typedef struct {uint32_t identifier; uint8_t data_length_code, data[8], ss, extd, rtr;} twai_message_t;
esp_err_t twai_driver_install_v2(const twai_general_config_t *,const twai_timing_config_t *,const twai_filter_config_t *,twai_handle_t *);
esp_err_t twai_start_v2(twai_handle_t);
esp_err_t twai_get_status_info_v2(twai_handle_t,twai_status_info_t *);
esp_err_t twai_initiate_recovery_v2(twai_handle_t);
esp_err_t twai_transmit_v2(twai_handle_t,const twai_message_t *,unsigned);
esp_err_t twai_receive_v2(twai_handle_t,twai_message_t *,unsigned);
