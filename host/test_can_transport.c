/* Production transport with an explicit driver state model. No real CAN bus. */
#include <assert.h>
#include <stdio.h>
#include "bsp_can.h"
#include "driver/twai.h"
static twai_status_info_t current;
static unsigned peer, restart_fail, recovery_fail;
static unsigned restart_calls, recovery_calls;
esp_err_t twai_driver_install_v2(const twai_general_config_t *g,const twai_timing_config_t *t,
                               const twai_filter_config_t *f,twai_handle_t *h)
{ (void)g;(void)t;(void)f;*h=&current;return 0; }
esp_err_t twai_start_v2(twai_handle_t h)
{
    assert(h == &current && current.state == TWAI_STATE_STOPPED);
    restart_calls++;
    if (restart_fail) return -1;
    current.state = TWAI_STATE_RUNNING;
    return 0;
}
esp_err_t twai_get_status_info_v2(twai_handle_t h,twai_status_info_t *s)
{ (void)h;*s=current;return 0; }
esp_err_t twai_initiate_recovery_v2(twai_handle_t h)
{
    assert(h == &current && current.state == TWAI_STATE_BUS_OFF);
    recovery_calls++;
    if (recovery_fail) return -1;
    current.state = TWAI_STATE_RECOVERING;
    current.msgs_to_tx = 0;
    return 0;
}
esp_err_t twai_receive_v2(twai_handle_t h,twai_message_t *m,unsigned wait)
{ (void)h;(void)m;(void)wait;return -1; }
esp_err_t twai_transmit_v2(twai_handle_t h,const twai_message_t *m,unsigned wait)
{
    (void)h;(void)wait;
    assert(current.state==TWAI_STATE_RUNNING);
    if(current.msgs_to_tx)return -1;
    if(!peer) {
        current.tx_error_counter=128;
        current.bus_error_count++;
        if(m->ss) current.tx_failed_count++;
        else current.msgs_to_tx=1; /* no-ACK error-passive: indefinitely occupied */
    } else current.tx_error_counter=0;
    return 0;
}
int main(void)
{
    assert(BSP_Can_Init());
    for(unsigned i=0;i<100;i++)assert(BSP_Can_Send(0x300,0,0));
    BSP_Can_Task(0);
    assert(BSP_Can_TxIdle() && bsp_can_diagnostics.tx_failed_count==100);
    assert(recovery_calls == 0 && restart_calls == 1);
    peer=1;assert(BSP_Can_Send(0x300,0,0));
    assert(!BSP_Can_GetHealth()); /* late peer works without ESP reset */
    current.state=TWAI_STATE_BUS_OFF;current.msgs_to_tx=3;
    recovery_fail=1;BSP_Can_Task(1000);
    assert(bsp_can_diagnostics.bus_off_count==1 && bsp_can_diagnostics.recovery_error_count==1);
    recovery_fail=0;BSP_Can_Task(1099);
    assert(recovery_calls == 1 && current.state == TWAI_STATE_BUS_OFF);
    BSP_Can_Task(1100);
    assert(current.state==TWAI_STATE_RECOVERING && !current.msgs_to_tx);
    assert(!BSP_Can_Send(0x300,0,0) && !BSP_Can_TxIdle());
    current.state=TWAI_STATE_STOPPED;BSP_Can_Task(1199);
    assert(restart_calls == 1 && !BSP_Can_Send(0x300,0,0) && (BSP_Can_GetHealth() & 4));
    restart_fail=1;BSP_Can_Task(1200);
    assert(restart_calls == 2 && !bsp_can_diagnostics.recovery_count);
    restart_fail=0;BSP_Can_Task(1299);
    assert(restart_calls == 2 && current.state == TWAI_STATE_STOPPED);
    BSP_Can_Task(1300);
    assert(bsp_can_diagnostics.recovery_count==1 && bsp_can_diagnostics.recovery_error_count==2);
    assert(BSP_Can_Send(0x300,0,0) && BSP_Can_TxIdle() && !(BSP_Can_GetHealth() & 4));
    current.state=TWAI_STATE_BUS_OFF;BSP_Can_Task(1310);
    BSP_Can_Task(2310);BSP_Can_Task(11310);
    assert(current.state == TWAI_STATE_RECOVERING && recovery_calls == 3 && restart_calls == 3);
    assert(!BSP_Can_Send(0x300,0,0) && (BSP_Can_GetHealth() & 4));
    current.state=TWAI_STATE_STOPPED;BSP_Can_Task(11320);
    assert(current.state == TWAI_STATE_RUNNING && BSP_Can_Send(0x300,0,0));
    assert(bsp_can_diagnostics.bus_off_count == 2 && bsp_can_diagnostics.recovery_count == 2);
    current.state=TWAI_STATE_BUS_OFF;BSP_Can_Task(UINT32_MAX - 49U);
    current.state=TWAI_STATE_STOPPED;BSP_Can_Task(UINT32_MAX);
    BSP_Can_Task(49);
    assert(current.state == TWAI_STATE_STOPPED && restart_calls == 4);
    BSP_Can_Task(50);
    assert(current.state == TWAI_STATE_RUNNING && restart_calls == 5);
    assert(bsp_can_diagnostics.bus_off_count == 3 && bsp_can_diagnostics.recovery_count == 3);
    assert(bsp_can_diagnostics.tx_failed_count == 100 && bsp_can_diagnostics.error_count == 100);
    puts("CAN transport: no-ACK startup, timed Bus-Off recovery, prolonged fault, retries and wrap PASS");
}
