#ifndef BSP_CAN_H
#define BSP_CAN_H

#include <stdint.h>

#define BSP_CAN_RX_QUEUE_LEN 64U

typedef struct
{
  uint16_t standard_id;
  uint8_t dlc;
  uint8_t data[8];
} BSP_CanFrame_t;

typedef struct
{
  /* rx_count: valid standard frames consumed by BSP_Can_Read.
   * rx_drop_count: driver RX queue misses plus hardware FIFO overruns.
   * tx_count: accepted submissions; tx_error_count: rejected submissions.
   * error_count: bus errors; last_error_code: twai_state_t. */
  volatile uint32_t rx_count;
  volatile uint32_t rx_drop_count;
  volatile uint32_t tx_count;
  volatile uint32_t tx_error_count;
  volatile uint32_t error_count;
  volatile uint32_t last_error_code;
  volatile uint32_t bus_off_count;
  volatile uint32_t recovery_count;
  volatile uint32_t recovery_error_count;
  volatile uint32_t tx_failed_count; /* driver-reported failed transmissions */
  volatile uint32_t arbitration_lost_count;
  volatile uint8_t ready;
} BSP_CanDiagnostics_t;

extern BSP_CanDiagnostics_t bsp_can_diagnostics;


uint8_t BSP_Can_Init(void);
void BSP_Can_Task(uint32_t now_ms);
uint8_t BSP_Can_Read(BSP_CanFrame_t *frame);
uint8_t BSP_Can_Send(uint16_t standard_id, const uint8_t *data, uint8_t dlc);
uint8_t BSP_Can_GetHealth(void);
uint8_t BSP_Can_TxIdle(void);

#endif /* BSP_CAN_H */
