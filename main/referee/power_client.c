#include "power_client.h"
#include "power_config.h"
#include "match_config.h"
#include <string.h>
#ifdef ESP_PLATFORM
#include "ota/vehicle_diag.h"
#include "comm_selftest.h"
#include "power_uart_wire.h"
#include "driver/uart.h"
#include "esp_log.h"
static PowerUartRx power_uart_rx;
static uint8_t power_uart_ready;
static uint8_t Send(uint16_t id, const uint8_t *data, uint8_t len)
{
    if (!power_uart_ready) return 0;
    uint8_t frame[POWER_UART_FRAME_SIZE];
    /* UART1 has one writer. Never wait for its TX ring in the CAN/match task. */
    size_t free_bytes;
    if (uart_get_tx_buffer_free_size(UART_NUM_1, &free_bytes) != ESP_OK || free_bytes < sizeof(frame))
        return 0;
    PowerUart_Encode(frame, id, data, len);
    return uart_write_bytes(UART_NUM_1, frame, sizeof(frame)) == sizeof(frame);
}
#else
#define Send BSP_Can_Send
#define VehicleDiag_Active() 0
#endif

power_client_state_t power_client;
static uint32_t next_poll, state_due;
static uint8_t poll_slot, robot_state, state_sequence, pending_state, state_pending;
static uint8_t parameter_request[8];
static uint32_t parameter_due;
static uint8_t parameter_attempts, config_cursor;
static uint16_t voltage_mv, last_voltage_mv;
static uint32_t voltage_due;
void PowerClient_SetBusVoltage(uint16_t millivolts) { voltage_mv = millivolts; }
static uint32_t outputs_due, last_uptime;
static uint8_t uptime_seen;
static uint8_t boot_sync_supported, outputs_wire_mask, outputs_wire_value;
static uint8_t outputs_retry_after_sync;
static uint8_t boot_sync_seen;
typedef struct { uint8_t id, channel, dirty; uint32_t value; } desired_parameter_t;
static desired_parameter_t desired[6];
static int8_t active_config;
/* 周期查询没有sequence；只读请求按回复ID完成。一条查询最多补发一次，
 * 不阻塞CAN任务，不改变原来的10Hz/1Hz周期，也不成为比赛业务前置条件。 */
static const uint16_t query_ids[POWER_QUERY_COUNT]={0x300,0x310,0x330,0x332,0x334,0x336};
static uint8_t query_waiting[POWER_QUERY_COUNT]; /* 0空闲，1首次发送，2已补发 */
static uint32_t query_due[POWER_QUERY_COUNT];
static void SendQuery(unsigned i,uint32_t now,uint8_t retry)
{
    uint8_t channel=0;
    if (!Send(query_ids[i],&channel,i==5 ? 1 : 0)) power_client.tx_failed++;
    query_waiting[i]=retry ? 2 : 1;
    query_due[i]=now+20U; /* 已测回复最大2.2ms；覆盖至少两个10ms任务周期 */
    if(retry)power_client.query_retries++;
}
static void Resync(uint32_t now)
{
    for (unsigned i=0; i<6; ++i) desired[i].dirty=1;
    power_client.config_pending_mask=0x3FU;
    power_client.config_failed_mask=0;
    if (active_config >= 0) power_client.parameter_pending=0;
    active_config=-1;
    power_client.robot_ack_valid=0;
    if (!power_client.outputs_pending) PowerClient_RetryOutputs();
    outputs_due=state_due=now;
}
static uint16_t le16(const uint8_t *d) { return (uint16_t)(d[0] | (uint16_t)d[1] << 8); }
static uint32_t le32(const uint8_t *d) { return d[0] | (uint32_t)d[1] << 8 | (uint32_t)d[2] << 16 | (uint32_t)d[3] << 24; }
#ifdef ESP_PLATFORM
void PowerClient_StartUart(void)
{
    const uart_config_t config = {.baud_rate = CONFIG_ROBOT_RESERVED_UART_BAUD,
        .data_bits = UART_DATA_8_BITS, .parity = UART_PARITY_DISABLE, .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE, .source_clk = UART_SCLK_DEFAULT};
    esp_err_t err = uart_driver_install(UART_NUM_1, 512, 512, 0, NULL, 0);
    if (err == ESP_OK) err = uart_param_config(UART_NUM_1, &config);
    if (err == ESP_OK) err = uart_set_pin(UART_NUM_1, 17, 18, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
    power_uart_ready = err == ESP_OK;
    if (err != ESP_OK) ESP_LOGE("power_uart", "UART1 init failed: %s", esp_err_to_name(err));
}
#endif
void PowerClient_Init(void)
{
    memset(&power_client, 0, sizeof(power_client));
    next_poll = state_due = 0;
    poll_slot = robot_state = state_sequence = pending_state = state_pending = 0;
    parameter_due = voltage_due = 0;
    config_cursor = parameter_attempts = 0;
    voltage_mv = last_voltage_mv = 0;
    memset(parameter_request, 0, sizeof(parameter_request));
    outputs_due = last_uptime = 0;
    uptime_seen = 0; active_config=-1;
    boot_sync_seen = boot_sync_supported = outputs_wire_mask = outputs_wire_value = 0;
    outputs_retry_after_sync = 0;
    memset(query_waiting,0,sizeof(query_waiting));
    memset(query_due,0,sizeof(query_due));
    desired[0]=(desired_parameter_t){2,0,1,REFEREE_CHASSIS_CURRENT_MA};
    desired[1]=(desired_parameter_t){2,1,1,REFEREE_OTHER_CURRENT_MA};
    desired[2]=(desired_parameter_t){6,0,1,REFEREE_CHASSIS_POWER_CONTROL};
    desired[3]=(desired_parameter_t){6,1,1,REFEREE_OTHER_POWER_CONTROL};
    desired[4]=(desired_parameter_t){7,0,1,REFEREE_INITIAL_POWER_MW};
    desired[5]=(desired_parameter_t){8,0,1,REFEREE_EMERGENCY_MODE};
    power_client.config_pending_mask=0x3FU;
}
void PowerClient_RetryOutputs(void)
{
    if (!power_client.outputs_mask) return;
    power_client.outputs_sequence++;
    power_client.outputs_pending = 1;
    power_client.outputs_result = 0xFF;
    outputs_wire_mask = outputs_wire_value = 0;
    outputs_retry_after_sync = 0;
    outputs_due = 0;
}
void PowerClient_RequestOutputs(uint8_t mask, uint8_t values)
{
    if (power_client.outputs_mask == mask && power_client.outputs_value == values) return;
    power_client.outputs_mask = mask; power_client.outputs_value = values;
    PowerClient_RetryOutputs();
}
void PowerClient_SetLimit(uint32_t milliwatts)
{
    (void)PowerClient_SetParameter(7,0,milliwatts);
}
static uint8_t StartParameter(uint8_t parameter, uint8_t channel, uint32_t value)
{
    if (power_client.parameter_pending) return 0;
    parameter_request[0] = parameter; parameter_request[1] = channel;
    for (unsigned i = 0; i < 4; i++) parameter_request[2 + i] = (uint8_t)(value >> (8 * i));
    parameter_request[6] = ++power_client.parameter_sequence;
    parameter_request[7] = 0;
    power_client.parameter_pending = 1;
    power_client.parameter_result = 0xFF;
    parameter_due = 0;
    parameter_attempts = 0;
    return 1;
}
uint8_t PowerClient_SetParameter(uint8_t parameter, uint8_t channel, uint32_t value)
{
    /* 期望配置随时更新；旧事务完成后发新值，不被离线旧值卡住。 */
    for (unsigned i=0; i<6; ++i) {
        if (desired[i].id!=parameter || desired[i].channel!=channel) continue;
        if (desired[i].value==value) return 1;
        desired[i].value=value; desired[i].dirty=1;
        power_client.config_pending_mask |= (uint8_t)(1U << i);
        power_client.config_failed_mask &= (uint8_t)~(1U << i);
        if (active_config==(int8_t)i) {
            power_client.parameter_pending=0; active_config=-1;
        }
        return 1;
    }
    if (power_client.parameter_pending) return 0;
    active_config=-1;
    return StartParameter(parameter,channel,value);
}
void PowerClient_SetRobotState(uint8_t state) { robot_state = state; }
void PowerClient_Resume(uint32_t now)
{
    next_poll = state_due = now;
    memset(query_waiting,0,sizeof(query_waiting));
    power_client.robot_ack_valid = 0;
}
uint8_t PowerClient_Online(uint32_t now)
{
    /* Status itself is polled at 1 Hz. Two missed periods mark it offline. */
    return power_client.seen && (uint32_t)(now - power_client.last_rx_ms) < 2000U;
}
uint8_t PowerClient_OnFrame(const BSP_CanFrame_t *f, uint32_t now)
{
    if (f->dlc != 8) return 0;
    switch (f->standard_id) {
    case 0x301:
        if (f->data[0] != 1 || f->data[2] != 3) return 0;
        boot_sync_supported = f->data[1] >= 5U;
        if (!uptime_seen) Resync(now);
        else if ((int32_t)(le32(f->data + 4) - last_uptime) < 0) {
            power_client.reboot_count++;
            boot_sync_seen = 0;
            Resync(now);
        }
        uptime_seen = 1; last_uptime = le32(f->data + 4);
        break;
    case 0x33B:
        if (!power_client.outputs_pending || !outputs_wire_mask ||
            f->data[0] != outputs_wire_mask || f->data[1] != outputs_wire_value ||
            f->data[2] != power_client.outputs_sequence) return 0;
        /* 先执行的纯关断只是完整意图的一部分，不把它当整条命令完成。 */
        if (outputs_wire_mask != power_client.outputs_mask) return 1;
        power_client.outputs_result = f->data[3];
        power_client.outputs_actual = f->data[4];
        if (!f->data[3] && (f->data[4] & f->data[0]) != f->data[1]) power_client.outputs_result = 2;
        power_client.outputs_pending = 0;
        /* 323优先级高于33B，旧输出失败ACK也可能晚于08成功ACK。 */
        if (power_client.outputs_result && power_client.outputs_value && outputs_retry_after_sync)
            PowerClient_RetryOutputs();
        else outputs_retry_after_sync = 0;
        break;
    case 0x311: memcpy(power_client.fault, f->data, 8); break;
    case 0x331:
        memcpy(power_client.status, f->data, 8);
        if (boot_sync_supported) {
            if (f->data[7]) boot_sync_seen = 1;
            else if (boot_sync_seen) {
                boot_sync_seen = 0;
                Resync(now);
            }
        }
        /* 1.5的启动同步位由电管复位清零，不依赖uptime是否恰好回退。
         * 旧协议没有该字段，不能把其保留字节当成反复重同步的依据。 */
        if ((f->data[6] != desired[5].value || (boot_sync_supported && !f->data[7])) &&
            !(power_client.config_pending_mask & 0x20U) &&
            !(power_client.config_failed_mask & 0x20U)) Resync(now);
        if (((f->data[0] >> 4) & 3U) != robot_state)
            power_client.robot_ack_valid = 0;
        break;
    case 0x333: case 0x335: {
        unsigned ch = f->standard_id == 0x335;
        power_client.voltage_mv[ch] = le16(f->data);
        power_client.current_ma[ch] = le16(f->data + 2);
        power_client.power_mw[ch] = le32(f->data + 4);
        break;
    }
    case 0x337:
        if (f->data[0] != 0) return 0;
        power_client.limit_w = le16(f->data + 2);
        power_client.capacity_dj = le16(f->data + 4);
        power_client.energy_dj = le16(f->data + 6);
        break;
    case 0x339:
        if (!state_pending || f->data[0] != pending_state || f->data[1] != state_sequence ||
            f->data[2] != 0 || f->data[3] != pending_state) return 0;
        power_client.robot_ack_state = pending_state;
        power_client.robot_ack_valid = 1;
        state_pending = 0;
        break;
    case 0x323:
        if (!power_client.parameter_pending || f->data[0] != parameter_request[0] ||
            f->data[1] != parameter_request[1] || f->data[6] != parameter_request[6]) return 0;
        power_client.parameter_actual = le32(f->data + 2);
        power_client.parameter_result = f->data[7];
        /* Readback mismatch remains visible as a failed execution. */
        if (!f->data[7] && power_client.parameter_actual != le32(parameter_request + 2))
            power_client.parameter_result = 2;
        if (active_config >= 0) {
            uint8_t bit=(uint8_t)(1U << active_config);
            power_client.config_pending_mask &= (uint8_t)~bit;
            if (power_client.parameter_result) power_client.config_failed_mask |= bit;
            else power_client.config_failed_mask &= (uint8_t)~bit;
        }
        power_client.parameter_pending = 0;
        active_config = -1;
        /* 正常版允许先发输出；若它遇到主控重启前的旧事务/保护拒绝，
         * 08成功同步后只重新申请一次。无周期强开，仍由电管原保护判断。 */
        if (f->data[0] == 8U && !power_client.parameter_result) {
            outputs_retry_after_sync = power_client.outputs_pending;
            if (!power_client.outputs_pending && power_client.outputs_mask &&
                power_client.outputs_value && power_client.outputs_result != 0U)
                PowerClient_RetryOutputs();
        }
        break;
    default: return 0;
    }
    for (unsigned i = 0; i < POWER_QUERY_COUNT; i++) {
        if (f->standard_id != query_ids[i] + 1U) continue;
        if (VehicleDiag_Active()) {
            power_client.query_replies[i]++;
            power_client.query_last_ms[i] = now;
        }
        if(query_waiting[i]==2)power_client.query_recovered++;
        query_waiting[i]=0;
        break;
    }
    power_client.last_rx_ms = now;
    power_client.seen = 1;
    power_client.replies++;
    return 1;
}
void PowerClient_Task(uint32_t now)
{
#ifdef ESP_PLATFORM
    uint8_t bytes[128];
    int n = power_uart_ready ? uart_read_bytes(UART_NUM_1, bytes, sizeof(bytes), 0) : 0;
    for (int i = 0; i < n; ++i) {
        BSP_CanFrame_t frame;
        if (PowerUart_Feed(&power_uart_rx, bytes[i], &frame) && PowerClient_OnFrame(&frame, now) &&
            frame.standard_id == 0x331U) CommSelftest_Observe(0x331U, NULL);
    }
#endif
    /* 正常输出不等待08；应急开启只等旁路确认。混合意图中的OFF先执行，
     * 不等任何模式/参数/在线状态，且不改变业务事务序号。 */
    uint8_t mode_ready = !REFEREE_EMERGENCY_MODE ||
                        (!(power_client.config_pending_mask & 0x20U) &&
                         !(power_client.config_failed_mask & 0x20U));
    if (power_client.outputs_pending && (int32_t)(now - outputs_due) >= 0) {
        uint8_t mask = mode_ready ? power_client.outputs_mask :
                       power_client.outputs_mask & (uint8_t)~power_client.outputs_value;
        uint8_t values = power_client.outputs_value & mask;
        if (mask) {
            uint8_t d[8] = {mask, values, power_client.outputs_sequence};
            if (Send(0x33A, d, 8)) {
                outputs_wire_mask = mask; outputs_wire_value = values;
            } else power_client.tx_failed++;
        }
        outputs_due = now + 100U;
    }
    if (power_client.parameter_pending && parameter_attempts >= 3U &&
        (int32_t)(now - parameter_due) >= 0) {
        if (active_config >= 0) {
            desired[active_config].dirty = 1;
            config_cursor = (uint8_t)((active_config + 2) % 6);
        }
        active_config = -1;
        power_client.parameter_pending = 0;
        power_client.parameter_result = 0xFFU;
    }
    if (!power_client.parameter_pending) {
        for (unsigned offset=0; offset<6; ++offset) {
            unsigned i = (config_cursor + offset + 5U) % 6U; /* 初次仍先同步 08 */
            if (!desired[i].dirty) continue;
            if (StartParameter(desired[i].id,desired[i].channel,desired[i].value)) {
                active_config=(int8_t)i; desired[i].dirty=0;
            }
            break;
        }
    }
    /* 30 slots/s: each measurement/energy 10 Hz; status/fault/ping 1 Hz. */
    if ((int32_t)(now - next_poll) >= 0) {
        SendQuery(3U+poll_slot%3U,now,0);
        if (poll_slot == 0) SendQuery(2,now,0);
        if (poll_slot == 10) SendQuery(1,now,0);
        if (poll_slot == 20) SendQuery(0,now,0);
        poll_slot = (poll_slot + 1) % 30;
        /* 33,33,34 ms per measurement cycle, no accumulated catch-up burst. */
        if ((uint32_t)(now - next_poll) >= 100U) next_poll = now;
        next_poll += poll_slot % 3 == 0 ? 34U : 33U;
    }
    for(unsigned i=0;i<6;i++) {
        if(!query_waiting[i] || (int32_t)(now-query_due[i])<0)continue;
        if(query_waiting[i]==1)SendQuery(i,now,1);
        else {query_waiting[i]=0;power_client.query_unanswered++;}
    }
    if ((!power_client.robot_ack_valid || power_client.robot_ack_state != robot_state) &&
        (int32_t)(now - state_due) >= 0) {
        if (!state_pending || pending_state != robot_state) {
            pending_state = robot_state;
            state_sequence++;
            state_pending = 1;
        }
        uint8_t data[8] = {pending_state, state_sequence};
        if (!Send(0x338, data, 8)) power_client.tx_failed++;
        state_due = now + 100U;
    }
    if (power_client.parameter_pending && (int32_t)(now - parameter_due) >= 0) {
        if (!Send(0x322, parameter_request, 8)) power_client.tx_failed++;
        parameter_due = now + 100U;
        ++parameter_attempts;
    }
    if ((voltage_mv || last_voltage_mv) &&
        (voltage_mv != last_voltage_mv || (int32_t)(now - voltage_due) >= 0)) {
        uint8_t d[8] = {9U, 0U, (uint8_t)voltage_mv, (uint8_t)(voltage_mv >> 8U)};
        if (Send(0x322, d, sizeof(d))) {
            last_voltage_mv = voltage_mv;
            voltage_due = now + 200U;
        } else ++power_client.tx_failed;
    }
}
