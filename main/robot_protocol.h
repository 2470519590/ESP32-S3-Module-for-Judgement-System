#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* All multi-byte fields are little-endian (ESP32 native byte order). */
#define ROBOT_PROTOCOL_MAGIC 0x5254U
#define ROBOT_PROTOCOL_VERSION 2U
#define ROBOT_HP_MAX 300U

typedef enum {
    ROBOT_FRAME_STATUS = 0x01,
    ROBOT_FRAME_DEATH = 0x02,
    ROBOT_FRAME_REVIVE = 0x03,
    ROBOT_FRAME_HIT = 0x04,
    ROBOT_FRAME_ATTACK = 0x05,
    ROBOT_FRAME_SHOOT_ENABLED = 0x06,
    ROBOT_FRAME_SHOOT_DISABLED = 0x07,
    ROBOT_FRAME_REFEREE_LINK_DOWN = 0x08,
    ROBOT_FRAME_REFEREE_LINK_UP = 0x09,
    ROBOT_FRAME_COMBAT_END = 0x0B,
    ROBOT_FRAME_DEVICE_HEALTH = 0x0C,
    ROBOT_FRAME_REVIVE_REQUEST = 0x0D,
    ROBOT_FRAME_MOTION = 0x0E,
    ROBOT_FRAME_ARMOR_THRESHOLD_STATE = 0x0F,
    ROBOT_FRAME_DEVICE_ANNOUNCE = 0x0A,
    ROBOT_FRAME_PENALTY_STATUS = 0x10,
    ROBOT_FRAME_RULE_MODE = 0x11,
    ROBOT_FRAME_GAME_START = 0x81,
    ROBOT_FRAME_GAME_END = 0x82,
    ROBOT_FRAME_ASSIGNMENT = 0x83,
    ROBOT_FRAME_STATUS_REQUEST = 0x84,
    ROBOT_FRAME_SET_HP = 0x85,
    ROBOT_FRAME_YELLOW_CARD = 0x86,
    ROBOT_FRAME_FORCE_POWER_OFF = 0x87,
    ROBOT_FRAME_FORCE_POWER_ON = 0x88,
    ROBOT_FRAME_REVIVE_APPROVE = 0x89,
    ROBOT_FRAME_ARMOR_THRESHOLD_SET = 0x8A,
    ROBOT_FRAME_ACK = 0xF0,
} robot_frame_type_t;

/* ESP32 -> server, 10 Hz after assignment, regardless of L431 availability.
 * Size: 14 bytes. Values are cached; DEVICE_HEALTH describes source availability.
 * Before the first sample/local match, fields are zero, not a death event. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t robot_id;
    uint16_t hp;
    uint16_t heat;
    uint16_t power;
    uint8_t alive;
    uint8_t shoot_enabled;
    uint8_t power_on;
} robot_status_v2_frame_t;

/* ESP32 -> server, 10 Hz. Size: 6 bytes.
 * component_online bit0=L431PM, bit1=gun, bit2..5=armor NodeID 1..4.
 * Each slave has independent CAN availability; bit0 does not gate other bits. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t robot_id;
    uint8_t component_online;
} robot_device_health_v2_frame_t;

/* ESP32 -> server, non-reliable events. Size: 5 bytes. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t robot_id;
} robot_event_v2_frame_t;


/* ESP32 -> server, death/revive only. Size: 9 bytes. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t robot_id;
    uint32_t transaction_id;
} robot_reliable_event_v2_frame_t;

/* Server -> ESP32, game start/end. Size: 9 bytes. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t target_robot_id;
    uint32_t transaction_id;
} robot_game_control_v2_frame_t;

/* Server -> ESP32, one yellow-card penalty. Size: 9 bytes. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t target_robot_id;
    uint32_t transaction_id;
} robot_yellow_card_v2_frame_t;

/* Server -> ESP32, locally block controller output. Size: 9 bytes. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t target_robot_id;
    uint32_t transaction_id;
} robot_force_power_off_v2_frame_t;

/* Server -> ESP32, locally unblock controller output. Size: 9 bytes. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t target_robot_id;
    uint32_t transaction_id;
} robot_force_power_on_v2_frame_t;

/* ESP32 -> server device registry heartbeat. Size: 25 bytes.
 * Sent immediately on IP/socket readiness and every 2 seconds, without L431.
 * robot_id is zero until the server assigns this physical ESP32. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t robot_id;
    uint8_t device_mac[6];
    uint8_t controller_mac[6]; /* all zero when no controller is assigned */
    uint32_t event_queue_drops;
    uint32_t udp_send_failures;
} robot_device_announce_v2_frame_t;

/* Server -> one explicitly identified ESP32. Size: 21 bytes.
 * target_device_mac is the ESP32 Wi-Fi MAC announced above. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t robot_id;
    uint8_t target_device_mac[6];
    uint8_t controller_mac[6]; /* reserved compatibility field; ignored, server sends zero */
    uint32_t transaction_id;
} robot_assignment_v2_frame_t;

/* Server -> ESP32, request one immediate status frame. Size: 5 bytes. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t target_robot_id;
} robot_status_request_v2_frame_t;

/* Server -> ESP32, set ESP32 referee HP. Size: 11 bytes. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t target_robot_id;
    uint16_t hp;
    uint32_t transaction_id;
} robot_set_hp_v2_frame_t;

/* Input intent: 0=unknown, 1=still, 2=moving. Change + 500-ms recovery. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version, frame_type, robot_id, motion, sequence;
} robot_motion_v2_frame_t;

/* One NodeID, one profile (0=still, 1=moving); retired legacy interface; current firmware rejects it. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version, frame_type, robot_id, node, profile;
    uint32_t value, transaction_id;
} robot_threshold_set_v2_frame_t;

/* Legacy threshold snapshot, no longer emitted by the CAN master. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version, frame_type, robot_id, node, motion;
    uint8_t applied_mask, failed_mask, storage_status;
    uint32_t still, moving, applied;
} robot_threshold_state_v2_frame_t;
_Static_assert(sizeof(robot_motion_v2_frame_t) == 7U, "motion size");
_Static_assert(sizeof(robot_threshold_set_v2_frame_t) == 15U, "threshold set size");
_Static_assert(sizeof(robot_threshold_state_v2_frame_t) == 22U, "threshold state size");

/* Both directions, transport acknowledgement. Size: 10 bytes. */
typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version;
    uint8_t frame_type;
    uint8_t acked_frame_type;
    uint32_t transaction_id;
    uint8_t result; /* 0 success, 1 rejected, 2 failed */
} robot_ack_v2_frame_t;

/* V2 is a fixed-length binary protocol.  Keep the documented frame lengths
 * enforced at build time; an accidental packing/layout change must never
 * become a silent on-air protocol break. */
_Static_assert(sizeof(robot_status_v2_frame_t) == 14U, "V2 status must be 14 bytes");
_Static_assert(sizeof(robot_device_health_v2_frame_t) == 6U, "V2 device health must be 6 bytes");
_Static_assert(sizeof(robot_event_v2_frame_t) == 5U, "V2 event must be 5 bytes");
_Static_assert(sizeof(robot_reliable_event_v2_frame_t) == 9U, "V2 reliable event must be 9 bytes");
_Static_assert(sizeof(robot_game_control_v2_frame_t) == 9U, "V2 game command must be 9 bytes");
_Static_assert(sizeof(robot_yellow_card_v2_frame_t) == 9U, "V2 yellow card must be 9 bytes");
_Static_assert(sizeof(robot_force_power_off_v2_frame_t) == 9U, "V2 power-off must be 9 bytes");
_Static_assert(sizeof(robot_force_power_on_v2_frame_t) == 9U, "V2 power-on must be 9 bytes");
_Static_assert(sizeof(robot_device_announce_v2_frame_t) == 25U, "V2 announce must be 25 bytes");
_Static_assert(sizeof(robot_assignment_v2_frame_t) == 21U, "V2 assignment must be 21 bytes");
_Static_assert(sizeof(robot_status_request_v2_frame_t) == 5U, "V2 status request must be 5 bytes");
_Static_assert(sizeof(robot_set_hp_v2_frame_t) == 11U, "V2 set HP must be 11 bytes");
_Static_assert(sizeof(robot_ack_v2_frame_t) == 10U, "V2 ACK must be 10 bytes");

/* Call these from normal FreeRTOS task context after obtaining native referee data. */
void robot_network_set_status(uint16_t hp, bool alive, bool shoot_enabled);
bool robot_network_publish_death(void);
bool robot_network_publish_revive(void);
bool robot_network_publish_hit(uint16_t hp);
bool robot_network_publish_attack(void);
bool robot_network_publish_combat_end(void);
bool robot_network_publish_shoot_enabled(void);
bool robot_network_publish_shoot_disabled(void);

/* V2 UDP downlink is implemented in main.c. Each business command has its own
 * fixed frame type; this callback handles server ACKs for reliable events. */
void robot_network_on_server_datagram(const uint8_t *data, size_t length);
