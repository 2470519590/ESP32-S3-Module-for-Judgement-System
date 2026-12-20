#include "app_referee_can.h"
#ifdef ESP_PLATFORM
#include "ota/vehicle_diag.h"
#else
#define VehicleDiag_Active() 0
#endif
#include "comm_selftest.h"
#include "app_armor_enum.h"
#include "app_armor_threshold.h"
#include "battery_client.h"
#include "bsp_can.h"
#include "power_client.h"
#include <stddef.h>
#include <string.h>

#define APP_REFEREE_CAN_GUN_QUERY_ID 0x231U
#define APP_REFEREE_CAN_GUN_QUERY_PERIOD_MS 100U
#define APP_REFEREE_CAN_GUN_QUERY_FIRST_MS 110U
#define APP_REFEREE_CAN_ARMOR_QUERY_PERIOD_MS 100U
#define APP_REFEREE_CAN_STRONG_FAULT_ID 0x210U
#define APP_REFEREE_CAN_WEAK_FAULT_ID 0x211U
#define APP_REFEREE_CAN_BOOT_ID 0x212U
#define APP_REFEREE_CAN_CALIBRATION_ACK_ID 0x221U
#define APP_REFEREE_CAN_SHOT_EVENT_ID 0x230U
#define APP_REFEREE_CAN_STATUS_ID 0x232U
#define APP_REFEREE_CAN_CONTROL_ACK_ID 0x234U
#define APP_ARMOR_OFFSET_RESET_CAUSE 0u
#define APP_ARMOR_OFFSET_FAULT_STATUS 1u
#define APP_ARMOR_OFFSET_INIT_DONE 2u
#define APP_ARMOR_OFFSET_HIT_EVENT 3u
#define APP_ARMOR_OFFSET_STATUS_QUERY 4u
#define APP_ARMOR_OFFSET_STATUS_REPLY 5u
#define APP_ARMOR_OFFSET_CONTROL_ACK 7u
#define APP_ARMOR_OFFSET_NODE_ID_QUERY 8u
#define APP_ARMOR_OFFSET_NODE_ID_REPLY 9u
#define APP_ARMOR_OFFSET_HIT_ACK 10u
#define APP_ARMOR_ID_QUERY_TIMEOUT_MS 100u
#define APP_REFEREE_CAN_NODE_OFFLINE_MS 1000u
#define APP_REFEREE_CAN_RX_BUDGET BSP_CAN_RX_QUEUE_LEN

APP_RefereeCanMonitor_t referee_can_monitor;
static volatile uint32_t referee_elapsed_ms;
static uint8_t referee_firmware_version[8];
static uint8_t referee_hashed_serial[8];
static uint8_t referee_serial_valid;
static uint32_t referee_next_gun_query_ms;
static uint32_t referee_armor_query_due[APP_ARMOR_ENUM_NODE_COUNT];
static uint8_t referee_armor_query_armed[APP_ARMOR_ENUM_NODE_COUNT];
static APP_ArmorIdQuery_t referee_armor_id_query;
static APP_ArmorThresholdRequest_t referee_armor_threshold_request;
static uint8_t referee_gun_network_profile;
static uint8_t referee_gun_led_pending = 1U;
static uint32_t referee_gun_led_due;

void APP_RefereeCan_RequestGunNetworkProfile(uint8_t profile)
{
  if (profile > 2U) return;
  if (referee_gun_network_profile == profile && referee_gun_led_pending == 0U) return;
  referee_gun_network_profile = profile;
  referee_gun_led_pending = 1U;
  referee_gun_led_due = referee_elapsed_ms;
}

static void APP_RefereeCan_ProcessGunLed(uint32_t now)
{
  uint8_t data[8] = {0};
  if (referee_gun_led_pending == 0U ||
      (int32_t)(now - referee_gun_led_due) < 0) return;
  /* Wi-Fi profile is indicated only on ESP32; gun keeps automatic effects. */
  (void)BSP_Can_Send(0x233U, data, sizeof(data));
  referee_gun_led_due = now + 100U;
}
static volatile uint8_t referee_maintenance_silent;
static uint8_t maintenance_pending, maintenance_enter, maintenance_sequence, maintenance_bmc_stop;


static uint16_t APP_RefereeCan_ReadLe16(const uint8_t *d) { return (uint16_t)((uint16_t)d[0] | ((uint16_t)d[1] << 8U)); }
static uint32_t APP_RefereeCan_ReadLe32(const uint8_t *d) { return (uint32_t)d[0] | ((uint32_t)d[1] << 8U) | ((uint32_t)d[2] << 16U) | ((uint32_t)d[3] << 24U); }
static uint32_t APP_RefereeCan_ReadLe24(const uint8_t *d) { return (uint32_t)d[0] | ((uint32_t)d[1] << 8U) | ((uint32_t)d[2] << 16U); }

static void APP_RefereeCan_SendHitAck(uint8_t node_id, uint8_t sequence)
{
  uint8_t data = sequence;
  uint16_t id = APP_ArmorEnum_BusinessId(node_id, APP_ARMOR_OFFSET_HIT_ACK);
  if (id != 0U) (void)BSP_Can_Send(id, &data, 1U);
}

static void APP_RefereeCan_SyncArmorNodes(void)
{
  APP_ArmorNodeMonitor_t synchronized[APP_ARMOR_ENUM_NODE_COUNT] = {0};
  uint8_t i;
  uint8_t j;
  referee_can_monitor.armor_enum_ready = APP_ArmorEnum_IsReady();
  /* Publish each acknowledged slot immediately, preserving history by UID. */
  for (i = 0u; i < APP_ARMOR_ENUM_NODE_COUNT; i++)
  {
    if (armor_enum_diag.nodes[i].node_id == 0U) continue;
    for (j = 0u; j < APP_ARMOR_ENUM_NODE_COUNT; j++)
    {
      if (referee_can_monitor.armor_nodes[j].node_id != 0U &&
          memcmp(referee_can_monitor.armor_nodes[j].uid, armor_enum_diag.nodes[i].uid,
                 APP_ARMOR_ENUM_UID_BYTES) == 0)
      {
        synchronized[i] = referee_can_monitor.armor_nodes[j];
        break;
      }
    }
    memcpy(synchronized[i].uid, armor_enum_diag.nodes[i].uid, APP_ARMOR_ENUM_UID_BYTES);
    synchronized[i].node_id = armor_enum_diag.nodes[i].node_id;
  }
  memcpy(referee_can_monitor.armor_nodes, synchronized, sizeof(synchronized));
}

static void APP_RefereeCan_UpdateOnlineState(uint32_t now)
{
  uint8_t i;
  if (referee_can_monitor.gun_online != 0U &&
      (uint32_t)(now - referee_can_monitor.last_rx_tick) > APP_REFEREE_CAN_NODE_OFFLINE_MS)
  {
    referee_can_monitor.gun_online = 0U;
    referee_can_monitor.shot_counter_valid = 0U;
    referee_gun_led_pending = 1U;
    referee_gun_led_due = now;
  }
  for (i = 0U; i < APP_ARMOR_ENUM_NODE_COUNT; i++)
  {
    APP_ArmorNodeMonitor_t *m = &referee_can_monitor.armor_nodes[i];
    if (m->online != 0U &&
        (uint32_t)(now - m->last_rx_tick) > APP_REFEREE_CAN_NODE_OFFLINE_MS)
    {
      m->online = 0U;
      APP_ArmorEnum_MarkOffline((uint8_t)(i + 1U), now);
    }
  }
}

static void APP_RefereeCan_HandleMaintenance(const BSP_CanFrame_t *frame)
{
  uint8_t enter;
  if (frame->standard_id != APP_REFEREE_CAN_MAINT_CMD_ID || frame->dlc != 8U ||
      frame->data[0] != APP_REFEREE_CAN_MAINT_MAGIC ||
      (frame->data[2] != APP_REFEREE_CAN_MAINT_ENTER && frame->data[2] != APP_REFEREE_CAN_MAINT_EXIT)) return;
  enter = frame->data[2];
  if (enter && !referee_maintenance_silent) maintenance_bmc_stop = 1U;
  referee_maintenance_silent = 1U;
  maintenance_pending = 1U;
  maintenance_enter = enter;
  maintenance_sequence = frame->data[1];
}

static uint8_t APP_RefereeCan_HandleArmorFrame(const BSP_CanFrame_t *frame, uint32_t rx_tick)
{
  int8_t node;
  APP_ArmorNodeMonitor_t *m;
  /* Accept business frames only from the committed current mapping. */
  if (APP_ArmorEnum_ActiveNodeCount() == 0U) return 0U;
  node = APP_ArmorEnum_NodeFromBusinessId(frame->standard_id, APP_ARMOR_OFFSET_RESET_CAUSE);
  if (frame->standard_id >= APP_ARMOR_BUSINESS_BASE_ID &&
      frame->standard_id < APP_ARMOR_BUSINESS_BASE_ID + APP_ARMOR_ENUM_NODE_COUNT * APP_ARMOR_BUSINESS_STRIDE &&
      !APP_ArmorEnum_IsNodeAssigned((uint8_t)((frame->standard_id - APP_ARMOR_BUSINESS_BASE_ID) / APP_ARMOR_BUSINESS_STRIDE + 1U))) return 0U;
  if (node >= 1 && frame->dlc == 1U) { APP_ArmorThreshold_Invalidate((uint8_t)node); m = &referee_can_monitor.armor_nodes[(uint8_t)(node - 1)]; m->reset_cause = frame->data[0]; m->hit_sequence_valid = 0U; m->online = 1U; m->last_rx_tick = rx_tick; return 1U; }
  node = APP_ArmorEnum_NodeFromBusinessId(frame->standard_id, APP_ARMOR_OFFSET_FAULT_STATUS);
  if (node >= 1 && frame->dlc == 2U) { m = &referee_can_monitor.armor_nodes[(uint8_t)(node - 1)]; m->fault_flags = APP_RefereeCan_ReadLe16(frame->data); m->online = 1U; m->last_rx_tick = rx_tick; return 1U; }
  node = APP_ArmorEnum_NodeFromBusinessId(frame->standard_id, APP_ARMOR_OFFSET_INIT_DONE);
  if (node >= 1 && frame->dlc == 0U) { APP_ArmorThreshold_Invalidate((uint8_t)node); m = &referee_can_monitor.armor_nodes[(uint8_t)(node - 1)]; m->boot_received = 1U; m->hit_sequence_valid = 0U; m->online = 1U; m->last_rx_tick = rx_tick; return 1U; }
  node = APP_ArmorEnum_NodeFromBusinessId(frame->standard_id, APP_ARMOR_OFFSET_HIT_EVENT);
  if (node >= 1 && frame->dlc == 8U)
  {
    m = &referee_can_monitor.armor_nodes[(uint8_t)(node - 1)];
    m->online = 1U; m->last_rx_tick = rx_tick;
    /* HIT v2: seq, channel, intensity, force[2], peak[3].  A repeated
     * sequence is acknowledged again but must never deduct HP twice. */
    if (m->hit_sequence_valid == 0U || m->last_hit_sequence != frame->data[0])
    {
      m->last_hit_sequence = frame->data[0]; m->hit_sequence_valid = 1U;
      m->last_hit_channel = frame->data[1]; m->last_hit_intensity = frame->data[2];
      m->last_hit_force_01n = APP_RefereeCan_ReadLe16(&frame->data[3]);
      m->last_hit_sum_peak = APP_RefereeCan_ReadLe24(&frame->data[5]);
      m->hit_event_count++;
    }
    APP_RefereeCan_SendHitAck((uint8_t)node, frame->data[0]);
    return 1U;
  }
  node = APP_ArmorEnum_NodeFromBusinessId(frame->standard_id, APP_ARMOR_OFFSET_STATUS_REPLY);
  if (node >= 1 && frame->dlc == 8U) {
    m = &referee_can_monitor.armor_nodes[(uint8_t)(node - 1)];
    m->state = frame->data[0]; m->reset_cause = frame->data[1];
    m->fault_flags = APP_RefereeCan_ReadLe16(&frame->data[2]);
    m->temperature_fault_flags = APP_RefereeCan_ReadLe16(&frame->data[4]);
    m->can_health = frame->data[6]; m->online = 1U; m->last_rx_tick = rx_tick;
    if (VehicleDiag_Active()) { m->status_replies++; m->last_status_ms = rx_tick; }
    return 1U;
  }
  node = APP_ArmorEnum_NodeFromBusinessId(frame->standard_id, APP_ARMOR_OFFSET_CONTROL_ACK);
  if (node >= 1 && frame->dlc == 8U) { m = &referee_can_monitor.armor_nodes[(uint8_t)(node - 1)]; m->control_ack_command = frame->data[0]; m->control_ack_parameter = frame->data[1]; m->control_ack_received = 1U; m->online = 1U; m->last_rx_tick = rx_tick; return 1U; }
  node = APP_ArmorEnum_NodeFromBusinessId(frame->standard_id, APP_ARMOR_OFFSET_PARAM_ACK);
  if (node >= 1 && frame->dlc == 8U)
  {
    m = &referee_can_monitor.armor_nodes[(uint8_t)(node - 1)];
    m->online = 1U; m->last_rx_tick = rx_tick;
    if (referee_armor_threshold_request.status == APP_ARMOR_THRESHOLD_PENDING &&
        referee_armor_threshold_request.requested_node_id == (uint8_t)node &&
        frame->data[0] == APP_ARMOR_PARAM_P04_THR_HIT &&
        frame->data[6] == referee_armor_threshold_request.sequence)
    {
      referee_armor_threshold_request.result = frame->data[1];
      referee_armor_threshold_request.applied_value = APP_RefereeCan_ReadLe32(&frame->data[2]);
      referee_armor_threshold_request.status = (frame->data[1] == 0U) ?
          APP_ARMOR_THRESHOLD_OK : APP_ARMOR_THRESHOLD_REJECTED;
    }
    APP_ArmorThreshold_OnAck((uint8_t)node, frame->data);
    return 1U;
  }
  node = APP_ArmorEnum_NodeFromBusinessId(frame->standard_id, APP_ARMOR_OFFSET_NODE_ID_REPLY);
  if (node >= 1 && frame->dlc == 8U)
  {
    uint32_t token = APP_RefereeCan_ReadLe32(frame->data) >> 8U;
    uint16_t crc = APP_RefereeCan_ReadLe16(&frame->data[4]);
    m = &referee_can_monitor.armor_nodes[(uint8_t)(node - 1)];
    m->online = 1U; m->last_rx_tick = rx_tick;
    if (referee_armor_id_query.status == APP_ARMOR_ID_QUERY_PENDING &&
        referee_armor_id_query.requested_node_id == (uint8_t)node)
    {
      referee_armor_id_query.reply_node_id = frame->data[0];
      referee_armor_id_query.reply_token = token;
      referee_armor_id_query.reply_uid_crc16 = crc;
      if (frame->data[0] == (uint8_t)node &&
          token == armor_enum_diag.nodes[(uint8_t)(node - 1)].token &&
          crc == armor_enum_diag.nodes[(uint8_t)(node - 1)].uid_crc16)
      {
        referee_armor_id_query.status = APP_ARMOR_ID_QUERY_OK;
      }
      else
      {
        referee_armor_id_query.status = APP_ARMOR_ID_QUERY_MISMATCH;
      }
    }
    return 1U;
  }
  return 0U;
}

static void APP_RefereeCan_SendIdentity(const uint8_t challenge[8])
{
  /* CRC-64/ECMA-182 over nonce, full serial and the exact padded version. */
  const uint8_t *parts[] = {challenge, referee_hashed_serial, referee_firmware_version};
  uint64_t crc = 0;
  for (unsigned part = 0; part < 3; ++part) {
    for (unsigned i = 0; i < 8; ++i) {
      crc ^= (uint64_t)parts[part][i] << 56;
      for (unsigned bit = 0; bit < 8; ++bit)
        crc = (crc << 1) ^ ((crc >> 63) ? UINT64_C(0x42F0E1EBA9EA3693) : 0);
    }
  }
  uint8_t reply[8];
  for (unsigned i = 0; i < sizeof(reply); ++i) reply[i] = (uint8_t)(crc >> (56 - 8 * i));
  (void)BSP_Can_Send(APP_REFEREE_CAN_IDENTITY_REPLY_ID, reply, sizeof(reply));
}

static void APP_RefereeCan_HandleFrame(const BSP_CanFrame_t *frame, uint32_t rx_tick)
{
  uint8_t valid = 0U;
  if (frame == NULL) return;
  if (frame->standard_id == APP_REFEREE_CAN_MAINT_CMD_ID)
  {
    APP_RefereeCan_HandleMaintenance(frame);
    return;
  }
  if (referee_maintenance_silent != 0U) return;
  if (BatteryClient_OnFrame(frame, rx_tick)) return;
  if (frame->standard_id == APP_REFEREE_CAN_IDENTITY_QUERY_ID)
  {
    if (frame->dlc == 8U && referee_serial_valid) APP_RefereeCan_SendIdentity(frame->data);
    return;
  }
  if (frame->standard_id == APP_REFEREE_CAN_FW_QUERY_ID)
  {
    if (frame->dlc == 0U) APP_RefereeCan_SendFirmwareVersion();
    return;
  }
  if (frame->standard_id == APP_REFEREE_CAN_SERIAL_QUERY_ID)
  {
    if (frame->dlc == 0U && referee_serial_valid)
      (void)BSP_Can_Send(APP_REFEREE_CAN_SERIAL_REPLY_ID, referee_hashed_serial,
                        sizeof(referee_hashed_serial));
    return;
  }
#ifndef ESP_PLATFORM
  if (PowerClient_OnFrame(frame, rx_tick)) {
    if(frame->standard_id==0x331)CommSelftest_Observe(0x331,NULL);
    return;
  }
#endif
  APP_ArmorEnumRx_t enum_result = APP_ArmorEnum_OnFrame(frame, rx_tick);
  if (enum_result != APP_ARMOR_ENUM_NOT_HANDLED)
  {
    if (enum_result == APP_ARMOR_ENUM_ACK_COMMITTED)
    {
      APP_RefereeCan_SyncArmorNodes();
      APP_ArmorNodeMonitor_t *m = &referee_can_monitor.armor_nodes[frame->data[1] - 1U];
      APP_ArmorThreshold_Invalidate(frame->data[1]);
      m->online = 1U;
      m->last_rx_tick = rx_tick;
    }
    return;
  }
  if (APP_RefereeCan_HandleArmorFrame(frame, rx_tick) != 0U) {
    int8_t node=APP_ArmorEnum_NodeFromBusinessId(frame->standard_id,APP_ARMOR_OFFSET_STATUS_REPLY);
    if(node>=1 && frame->dlc==8)CommSelftest_Observe(frame->standard_id,referee_can_monitor.armor_nodes[node-1].uid);
    referee_can_monitor.received_frame_count++;return;
  }
  switch (frame->standard_id)
  {
    case APP_REFEREE_CAN_STRONG_FAULT_ID: if (frame->dlc == 1U) { referee_can_monitor.strong_fault_mask = frame->data[0]; valid = 1U; } break;
    case APP_REFEREE_CAN_WEAK_FAULT_ID: if (frame->dlc == 1U) { referee_can_monitor.weak_fault_mask = frame->data[0]; valid = 1U; } break;
    case APP_REFEREE_CAN_BOOT_ID:
      if (frame->dlc == 0U) {
        referee_can_monitor.boot_received = 1U;
        referee_can_monitor.gun_raw_shots = 0U;
        referee_can_monitor.shot_counter_valid = 1U;
        valid = 1U;
      }
      break;
    case APP_REFEREE_CAN_CALIBRATION_ACK_ID: if (frame->dlc == 8U) { referee_can_monitor.calibration_front_before = APP_RefereeCan_ReadLe16(&frame->data[0]); referee_can_monitor.calibration_front_after = APP_RefereeCan_ReadLe16(&frame->data[2]); referee_can_monitor.calibration_rear_before = APP_RefereeCan_ReadLe16(&frame->data[4]); referee_can_monitor.calibration_rear_after = APP_RefereeCan_ReadLe16(&frame->data[6]); referee_can_monitor.calibration_ack_received = 1U; valid = 1U; } break;
    case APP_REFEREE_CAN_SHOT_EVENT_ID:
    case APP_REFEREE_CAN_STATUS_ID:
      if (frame->dlc == 8U) {
        uint32_t raw = APP_RefereeCan_ReadLe32(frame->data);
        if (!referee_can_monitor.shot_counter_valid) {
          /* 初次接入已有枪管只建基线，不能把历史射击算作本场。 */
          referee_can_monitor.shot_counter_valid = 1U;
        } else if ((int32_t)(raw - referee_can_monitor.gun_raw_shots) >= 0) {
          referee_can_monitor.shot_count += raw - referee_can_monitor.gun_raw_shots;
        } else if (frame->standard_id == APP_REFEREE_CAN_STATUS_ID) {
          /* 查询快照回退说明枪管计数重置；保留ESP的热量和HP。
           * 事件队列内的旧230可晚于新快照抵达，只忽略，不能倒退基线。 */
          referee_can_monitor.gun_counter_resets++;
          referee_can_monitor.shot_count += raw;
        } else {
          valid = 1U; break;
        }
        referee_can_monitor.gun_raw_shots = raw;
        if (frame->standard_id == APP_REFEREE_CAN_SHOT_EVENT_ID)
          referee_can_monitor.shot_event_count++;
        referee_can_monitor.last_speed_deci_mps = APP_RefereeCan_ReadLe16(frame->data + 4);
        referee_can_monitor.barrel_mask = frame->data[6] & 0x1FU;
        /* Byte7是旧枪管显示热量，比赛业务不读取。 */
        valid = 1U;
      }
      break;
    case APP_REFEREE_CAN_CONTROL_ACK_ID:
      if (frame->dlc == 8U)
      {
        referee_can_monitor.control_ack_command = frame->data[0];
        referee_can_monitor.control_ack_parameter = frame->data[1];
        referee_can_monitor.control_ack_received = 1U;
        valid = 1U;
      }
      break;
    default: break;
  }
  if (valid == 0U) referee_can_monitor.invalid_frame_count++; else {
    if (frame->standard_id == APP_REFEREE_CAN_STATUS_ID) {
      if (VehicleDiag_Active()) {
        referee_can_monitor.gun_status_replies++;
        referee_can_monitor.gun_last_status_ms = rx_tick;
      }
      CommSelftest_Observe(APP_REFEREE_CAN_STATUS_ID, NULL);
    }
    referee_can_monitor.received_frame_count++; referee_can_monitor.last_rx_tick = rx_tick; referee_can_monitor.gun_online = 1U;
  }
  if (frame->standard_id == APP_REFEREE_CAN_BOOT_ID && frame->dlc == 0U)
    referee_gun_led_pending = 1U;
  if (frame->standard_id == APP_REFEREE_CAN_CONTROL_ACK_ID && frame->dlc == 8U)
  {
    uint8_t expected[8] = {0};
    if (memcmp(expected, frame->data, sizeof(expected)) == 0) referee_gun_led_pending = 0U;
  }
}

static void APP_RefereeCan_PollArmor(uint32_t now)
{
  static const uint8_t phase_ms[APP_ARMOR_ENUM_NODE_COUNT] = {0U, 50U, 25U, 75U};
  for (uint8_t slot = 0U; slot < APP_ARMOR_ENUM_NODE_COUNT; slot++)
  {
    const uint8_t node_id = slot + 1U;
    if (!APP_ArmorEnum_IsNodeAssigned(node_id))
    {
      referee_armor_query_armed[slot] = 0U;
      continue;
    }
    if (!referee_armor_query_armed[slot])
    {
      const uint32_t period = APP_REFEREE_CAN_ARMOR_QUERY_PERIOD_MS;
      referee_armor_query_due[slot] = now + (period + phase_ms[slot] - now % period) % period;
      referee_armor_query_armed[slot] = 1U;
    }
    if ((int32_t)(now - referee_armor_query_due[slot]) < 0) continue;
    referee_armor_query_due[slot] = now + APP_REFEREE_CAN_ARMOR_QUERY_PERIOD_MS;
    const uint16_t id = APP_ArmorEnum_BusinessId(node_id, APP_ARMOR_OFFSET_STATUS_QUERY);
    if (BSP_Can_Send(id, NULL, 0U))
    {
      referee_can_monitor.query_tx_count++;
      referee_can_monitor.armor_query_tx_count++;
    }
    else
    {
      referee_can_monitor.query_tx_error_count++;
      referee_can_monitor.armor_query_tx_error_count++;
    }
  }
}

void APP_RefereeCan_SendFirmwareVersion(void)
{
  (void)BSP_Can_Send(APP_REFEREE_CAN_FW_VERSION_ID, referee_firmware_version,
                    sizeof(referee_firmware_version));
}

void APP_RefereeCan_SetHashedSerial(const uint8_t serial[8])
{
  memcpy(referee_hashed_serial, serial, sizeof(referee_hashed_serial));
  referee_serial_valid = 1U;
}

void APP_RefereeCan_Init(const char *firmware_version)
{
  referee_serial_valid = 0U;
  memset(referee_firmware_version, 0, sizeof(referee_firmware_version));
  for (unsigned i = 0; i < sizeof(referee_firmware_version) && firmware_version[i] != '\0'; ++i)
    referee_firmware_version[i] = (uint8_t)firmware_version[i];
  referee_gun_network_profile = 0U;
  referee_gun_led_pending = 1U;
  referee_gun_led_due = 0U;
  referee_can_monitor = (APP_RefereeCanMonitor_t){0}; referee_armor_id_query = (APP_ArmorIdQuery_t){0}; referee_armor_threshold_request = (APP_ArmorThresholdRequest_t){0}; referee_maintenance_silent = 0U; referee_elapsed_ms = 0U; referee_next_gun_query_ms = APP_REFEREE_CAN_GUN_QUERY_FIRST_MS;
  memset(referee_armor_query_armed, 0, sizeof(referee_armor_query_armed));
  maintenance_pending = maintenance_enter = maintenance_sequence = maintenance_bmc_stop = 0U;
  BatteryClient_Init();
  APP_ArmorThreshold_Init();
  APP_ArmorEnum_Init(0U); PowerClient_Init();
}

void APP_RefereeCan_Task(uint32_t now_ms)
{
  BSP_CanFrame_t frame; uint32_t now;
  referee_elapsed_ms = now_ms;
#ifdef ESP_PLATFORM
  /* USART2 power peer is independent of CAN maintenance and recovery. */
  /* Bit 5 marks measured BAT, rather than an estimated cell sum. */
  PowerClient_SetBusVoltage(BatteryClient_IsOnline(now_ms) &&
      (battery_client.quality & 0x21U) == 0x21U ? battery_client.voltage_mv : 0U);
  PowerClient_Task(now_ms);
#endif
  BSP_Can_Task(now_ms);
  now = referee_elapsed_ms;
  for (unsigned received = 0; received < APP_REFEREE_CAN_RX_BUDGET && BSP_Can_Read(&frame); received++)
    APP_RefereeCan_HandleFrame(&frame, now);
  if (maintenance_pending && maintenance_bmc_stop && BSP_Can_TxIdle()) {
    BatteryClient_Pause();
    maintenance_bmc_stop = 0U;
  }
  if (maintenance_pending && !maintenance_bmc_stop && BSP_Can_TxIdle()) {
    uint8_t reply[8] = {APP_REFEREE_CAN_MAINT_ACK_MAGIC, maintenance_sequence, maintenance_enter};
    if (BSP_Can_Send(APP_REFEREE_CAN_MAINT_ACK_ID, reply, 8U)) {
      maintenance_pending = 0U;
      if (!maintenance_enter) {
        referee_maintenance_silent = 0U;
        referee_next_gun_query_ms = now + APP_REFEREE_CAN_GUN_QUERY_FIRST_MS;
        APP_ArmorEnum_ForceRestart(now);
#ifndef ESP_PLATFORM
        PowerClient_Resume(now);
#endif
        BatteryClient_Resume(now);
      }
    }
  }
  if (referee_maintenance_silent != 0U) {
    APP_RefereeCan_UpdateOnlineState(now);
    return;
  }
#ifndef ESP_PLATFORM
  PowerClient_Task(now);
#endif
  BatteryClient_Task(now);
  APP_ArmorEnum_Task(now); APP_RefereeCan_SyncArmorNodes();
  APP_RefereeCan_UpdateOnlineState(now);
  if (referee_armor_id_query.status == APP_ARMOR_ID_QUERY_PENDING &&
      (int32_t)(now - referee_armor_id_query.deadline_ms) >= 0)
  {
    referee_armor_id_query.status = APP_ARMOR_ID_QUERY_TIMEOUT;
  }
  if (referee_armor_threshold_request.status == APP_ARMOR_THRESHOLD_PENDING &&
      (int32_t)(now - referee_armor_threshold_request.deadline_ms) >= 0)
  {
    referee_armor_threshold_request.status = APP_ARMOR_THRESHOLD_TIMEOUT;
  }
  /* P04 is persisted by the current armor firmware; never auto-write it. */
  if ((int32_t)(now - referee_next_gun_query_ms) >= 0)
  {
    referee_next_gun_query_ms = now + APP_REFEREE_CAN_GUN_QUERY_PERIOD_MS;
    if (BSP_Can_Send(APP_REFEREE_CAN_GUN_QUERY_ID, NULL, 0U) != 0U) { referee_can_monitor.query_tx_count++; referee_can_monitor.gun_query_tx_count++; } else { referee_can_monitor.query_tx_error_count++; referee_can_monitor.gun_query_tx_error_count++; }
  }
  APP_RefereeCan_PollArmor(now);
  APP_RefereeCan_ProcessGunLed(now);
}

uint8_t APP_RefereeCan_IsMaintenanceSilent(void)
{
  return referee_maintenance_silent;
}

void APP_RefereeCan_SetMotion(uint8_t motion)
{
  (void)APP_ArmorThreshold_SetMotion(motion, referee_elapsed_ms);
}

APP_ArmorIdQueryStatus_t APP_RefereeCan_RequestArmorIdentity(uint8_t node_id)
{
  uint16_t id;
  if (node_id == 0U || node_id > APP_ARMOR_ENUM_NODE_COUNT)
  {
    referee_armor_id_query.status = APP_ARMOR_ID_QUERY_INVALID_NODE;
    return referee_armor_id_query.status;
  }
  if (APP_ArmorEnum_IsReady() == 0U)
  {
    referee_armor_id_query.status = APP_ARMOR_ID_QUERY_ENUM_NOT_READY;
    return referee_armor_id_query.status;
  }
  if (!APP_ArmorEnum_IsNodeAssigned(node_id))
  {
    referee_armor_id_query.status = APP_ARMOR_ID_QUERY_INVALID_NODE;
    return referee_armor_id_query.status;
  }
  if (referee_armor_id_query.status == APP_ARMOR_ID_QUERY_PENDING)
  {
    return APP_ARMOR_ID_QUERY_BUSY;
  }

  referee_armor_id_query = (APP_ArmorIdQuery_t){0};
  referee_armor_id_query.requested_node_id = node_id;
  id = APP_ArmorEnum_BusinessId(node_id, APP_ARMOR_OFFSET_NODE_ID_QUERY);
  if (id == 0U || BSP_Can_Send(id, NULL, 0U) == 0U)
  {
    referee_armor_id_query.status = APP_ARMOR_ID_QUERY_TX_FAILED;
    return referee_armor_id_query.status;
  }
  referee_armor_id_query.status = APP_ARMOR_ID_QUERY_PENDING;
  referee_armor_id_query.deadline_ms = referee_elapsed_ms + APP_ARMOR_ID_QUERY_TIMEOUT_MS;
  return referee_armor_id_query.status;
}

void APP_RefereeCan_GetArmorIdentityQuery(APP_ArmorIdQuery_t *query)
{
  if (query != NULL) { *query = referee_armor_id_query; }
}

APP_ArmorThresholdStatus_t APP_RefereeCan_RequestArmorHitThreshold(uint8_t node_id, uint32_t threshold)
{
  /* P04 belongs to the armor board. No automatic or remote profile writes. */
  (void)node_id;
  (void)threshold;
  referee_armor_threshold_request.status = APP_ARMOR_THRESHOLD_REJECTED;
  return referee_armor_threshold_request.status;
}

void APP_RefereeCan_GetArmorThresholdRequest(APP_ArmorThresholdRequest_t *request)
{
  if (request != NULL) { *request = referee_armor_threshold_request; }
}

void APP_RefereeCan_ClearArmorThresholdRequest(void)
{
  if (referee_armor_threshold_request.status != APP_ARMOR_THRESHOLD_PENDING)
  {
    referee_armor_threshold_request.status = APP_ARMOR_THRESHOLD_IDLE;
  }
}
