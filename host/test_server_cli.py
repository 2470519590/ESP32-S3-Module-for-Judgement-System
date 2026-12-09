"""Formal V2 robot server CLI for the current Wi-Fi integration.

The ESP32 CAN master owns match state and reports its actual BLE controller.
The Wi-Fi is temporary test infrastructure; the protocol and CLI are V2.
"""
from __future__ import annotations

import asyncio
import argparse
import json
from pathlib import Path
import secrets
import shlex
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

MAGIC = 0x5254
V1 = 1
V2 = 2

FRAME_STATUS = 1
FRAME_DEATH = 2
FRAME_REVIVE = 3
FRAME_HIT = 4
FRAME_ATTACK = 5
FRAME_SHOOT_ENABLED = 6
FRAME_SHOOT_DISABLED = 7
FRAME_REFEREE_LINK_DOWN = 8
FRAME_REFEREE_LINK_UP = 9
FRAME_COMBAT_END = 11
FRAME_DEVICE_HEALTH = 12
FRAME_DEVICE_ANNOUNCE = 0x0A
FRAME_GAME_START = 0x81
FRAME_GAME_END = 0x82
FRAME_ASSIGNMENT = 0x83
FRAME_STATUS_REQUEST = 0x84
FRAME_SET_HP = 0x85
FRAME_YELLOW_CARD = 0x86
FRAME_FORCE_POWER_OFF = 0x87
FRAME_FORCE_POWER_ON = 0x88
FRAME_REVIVE_REQUEST = 0x0D
FRAME_REVIVE_APPROVE = 0x89
FRAME_MOTION = 0x0E
FRAME_ARMOR_THRESHOLD_STATE = 0x0F
FRAME_ARMOR_THRESHOLD_SET = 0x8A
FRAME_ACK = 0xF0
MOTION_NAMES = {0: "UNKNOWN", 1: "STILL", 2: "MOVING"}

EVENT_NAMES = {
    FRAME_REVIVE_REQUEST: "REVIVE_REQUEST",
    FRAME_DEATH: "DEATH", FRAME_REVIVE: "REVIVE", FRAME_HIT: "HIT",
    FRAME_ATTACK: "ATTACK", FRAME_SHOOT_ENABLED: "SHOOT_ON",
    FRAME_SHOOT_DISABLED: "SHOOT_OFF", FRAME_REFEREE_LINK_DOWN: "LINK_DOWN",
    FRAME_REFEREE_LINK_UP: "LINK_UP", FRAME_COMBAT_END: "COMBAT_END",
}


def mac_bytes(text: str) -> bytes:
    compact = text.strip().replace(":", "").replace("-", "")
    if len(compact) != 12:
        raise ValueError("MAC must be xx:xx:xx:xx:xx:xx or 12 hex digits")
    try:
        return bytes.fromhex(compact)
    except ValueError as exc:
        raise ValueError("MAC must contain only hexadecimal digits") from exc


def mac_text(value: bytes) -> str:
    return ":".join(f"{byte:02X}" for byte in value)


def decode(data: bytes) -> str:
    if len(data) < 4:
        return f"unknown short packet ({len(data)} B): {data.hex(' ')}"
    magic, version, frame_type = struct.unpack_from("<HBB", data)
    if magic != MAGIC:
        return f"unknown magic ({len(data)} B): {data.hex(' ')}"

    if version == V1:
        if frame_type == FRAME_STATUS and len(data) == 10:
            _, _, _, robot, team, hp, alive, shoot = struct.unpack("<HBBBBHBB", data)
            return f"V1 STATUS robot={robot} team={team} hp={hp} alive={alive} shoot={shoot}"
        if frame_type == FRAME_HIT and len(data) == 8:
            _, _, _, robot, team, hp = struct.unpack("<HBBBBH", data)
            return f"V1 HIT robot={robot} team={team} hp={hp}"
        if frame_type in {FRAME_DEATH, FRAME_REVIVE, FRAME_ATTACK, FRAME_SHOOT_ENABLED, FRAME_SHOOT_DISABLED} and len(data) == 6:
            _, _, _, robot, team = struct.unpack("<HBBBB", data)
            return f"V1 EVENT type={frame_type} robot={robot} team={team}"

    if version == V2:
        if frame_type == 0x10 and len(data) == 12:
            _, _, _, robot, damage, outputs, pending, result = struct.unpack("<HBBBIBBB", data)
            return f"V2 PENALTY robot={robot} overheat_damage={damage} outputs={outputs:02b} pending={pending} result={result}"
        if frame_type == FRAME_MOTION and len(data) == 7:
            _, _, _, robot, motion, sequence = struct.unpack("<HBBBBB", data)
            return f"V2 MOTION robot={robot} {MOTION_NAMES.get(motion, 'INVALID')} seq={sequence}"
        if frame_type == FRAME_ARMOR_THRESHOLD_STATE and len(data) == 22:
            _, _, _, robot, node, motion, applied_mask, failed_mask, storage, still, moving, applied = struct.unpack(
                "<HBBBBBBBBIII", data)
            return (f"V2 THRESHOLD robot={robot} node={node} still={still} moving={moving} "
                    f"applied={applied} masks={applied_mask:01X}/{failed_mask:01X} storage={storage} "
                    f"motion={MOTION_NAMES.get(motion, 'INVALID')}")
        if frame_type == FRAME_REVIVE_REQUEST and len(data) == 10:
            _, _, _, robot, sequence, transaction_id = struct.unpack("<HBBBBI", data)
            return f"V2 REVIVE_REQUEST robot={robot} seq={sequence} tx={transaction_id}"
        if frame_type == FRAME_DEVICE_ANNOUNCE and len(data) == 25:
            _, _, _, robot, device, controller, drops, tx_errors = struct.unpack("<HBBB6s6sII", data)
            return (f"V2 DEVICE robot={robot or '-'} esp={mac_text(device)} "
                    f"controller={mac_text(controller) if any(controller) else '-'} "
                    f"drops={drops} tx_errors={tx_errors}")
        if frame_type == FRAME_STATUS and len(data) == 14:
            _, _, _, robot, hp, heat, power, alive, shoot, power_on = struct.unpack("<HBBBHHHBBB", data)
            return (f"V2 STATUS robot={robot} hp={hp} heat={heat} power={power}W "
                    f"alive={alive} shoot={shoot} power={'ON' if power_on else 'OFF'}")
        if frame_type == 0x11 and len(data) == 9:
            _, _, _, robot, emergency, actual, pending, failed = struct.unpack("<HBBBBBBB", data)
            return (f"V2 MODE robot={robot} emergency={emergency} l431_emergency={actual} "
                    f"config_pending=0x{pending:02X} config_failed=0x{failed:02X}")
        if frame_type == 0x12 and len(data)==10:
            robot,active,result,seen,missing,runs=data[4:]
            return (f"V2 SELFTEST robot={robot} active={active} result={result} "
                    f"seen=0x{seen:02X} missing=0x{missing:02X} runs={runs}")
        if frame_type == FRAME_DEVICE_HEALTH and len(data) == 6:
            _, _, _, robot, online = struct.unpack("<HBBBB", data)
            return (f"V2 HEALTH robot={robot} l431={'ON' if online & 0x01 else 'OFF'} "
                    f"gun={'ON' if online & 0x02 else 'OFF'} "
                    f"armor=[{' '.join('ON' if online & (1 << (node + 2)) else 'OFF' for node in range(4))}]")
        if frame_type == FRAME_ACK and len(data) == 10:
            _, _, _, acked_type, transaction_id, result = struct.unpack("<HBBBIB", data)
            return (f"V2 ACK type=0x{acked_type:02X} tx={transaction_id} result={result}"
                    + (" IGNORED(mode/START interval/selftest)" if result == 3 else ""))
        if frame_type in {FRAME_DEATH, FRAME_REVIVE} and len(data) == 9:
            _, _, _, robot, transaction_id = struct.unpack("<HBBBI", data)
            return f"V2 EVENT type={frame_type} robot={robot} tx={transaction_id}"
        if frame_type in {FRAME_HIT, FRAME_ATTACK, FRAME_SHOOT_ENABLED, FRAME_SHOOT_DISABLED, FRAME_COMBAT_END,
                          FRAME_REFEREE_LINK_DOWN, FRAME_REFEREE_LINK_UP} and len(data) == 5:
            _, _, _, robot = struct.unpack("<HBBB", data)
            return f"V2 EVENT type={frame_type} robot={robot}"

    return f"unknown V{version} type=0x{frame_type:02X} ({len(data)} B): {data.hex(' ')}"


@dataclass
class DeviceEntry:
    device_mac: str
    robot_id: int
    ip: str
    controller_mac: str | None
    event_queue_drops: int
    udp_send_failures: int
    last_seen: float


@dataclass
class RobotMetrics:
    rx: int = 0
    status: int = 0
    events: int = 0
    intervals: list[float] = field(default_factory=list)
    last_rx_time: float | None = None
    max_gap_ms: float = 0.0


@dataclass
class ThresholdCommand:
    robot: int
    node: int
    profile: int
    value: int
    ip: str
    frame: bytes
    sent_at: float
    attempts: int = 1
    result: str = "PENDING"


@dataclass
class CliServer:
    sock: socket.socket
    robot_port: int
    # ESP32 retains completed downlinks through reset.  Never restart a CLI
    # session at transaction 1, otherwise a new command can be mistaken for
    # an old completed command still held in ESP32 NVS.
    transaction_id: int = field(default_factory=lambda: secrets.randbelow(0xFFFFFFFF) + 1)
    print_lock: threading.Lock = field(default_factory=threading.Lock)
    stats_lock: threading.Lock = field(default_factory=threading.Lock)
    running: bool = True
    window_rx: int = 0
    window_status: int = 0
    window_events: int = 0
    window_auto_acks: int = 0
    window_protocol_acks: int = 0
    window_bad: int = 0
    event_counts: dict[int, int] = field(default_factory=dict)
    last_status: dict[int, tuple[int, int, int, int, int, int]] = field(default_factory=dict)
    last_penalty: dict[int, tuple[int, int, int, int]] = field(default_factory=dict)
    last_mode: dict[int, tuple[int, int, int, int]] = field(default_factory=dict)
    last_selftest: dict[int, tuple[int, int, int, int, int]] = field(default_factory=dict)
    penalty_log: Path | None = None
    last_health: dict[int, int] = field(default_factory=dict)
    last_event: str = "-"
    ui_message: Callable[[str], None] | None = None
    robot_peers: dict[int, str] = field(default_factory=dict)
    devices: dict[str, DeviceEntry] = field(default_factory=dict)
    metrics: dict[int, RobotMetrics] = field(default_factory=dict)
    revive_requests: dict[int, tuple[int, int]] = field(default_factory=dict)
    motion: dict[int, tuple[int, float]] = field(default_factory=dict)
    thresholds: dict[tuple[int, int], tuple[int, int, int, int, int, int, int, float]] = field(default_factory=dict)
    threshold_commands: dict[int, ThresholdCommand] = field(default_factory=dict)

    def service_threshold_commands(self) -> None:
        now = time.monotonic()
        with self.stats_lock:
            for command in self.threshold_commands.values():
                if command.result != "PENDING" or now - command.sent_at < 1.0:
                    continue
                if command.attempts >= 3:
                    command.result = "TIMEOUT"
                    continue
                try:
                    self.sock.sendto(command.frame, (command.ip, self.robot_port))
                except OSError:
                    pass
                command.attempts += 1
                command.sent_at = now

    def threshold_table(self, robot: int) -> str:
        now = time.monotonic()
        rows = [f"R{robot} ARMOR THRESHOLDS: node | still | moving | applied | CAN | storage | L431 motion"]
        for node in range(1, 5):
            state = self.thresholds.get((robot, node))
            if state is None or now - state[-1] > 2.0:
                rows.append(f"{node:>4} | UNKNOWN (no fresh L431 snapshot)")
                continue
            still, moving, applied, applied_mask, failed_mask, storage, motion, _ = state
            can = "APPLIED" if applied_mask & (1 << (node - 1)) else (
                "RETRY" if failed_mask & (1 << (node - 1)) else "PENDING/OFFLINE")
            rows.append(f"{node:>4} | {still} | {moving} | {applied or '-'} | {can} | "
                        f"{['DEFAULT', 'SAVED', 'SAVE_FAILED'][min(storage, 2)]} | "
                        f"{MOTION_NAMES.get(motion, 'UNKNOWN')}")
        for tx, command in self.threshold_commands.items():
            if command.robot == robot:
                rows.append(f"tx={tx} node={command.node} {'moving' if command.profile else 'still'}="
                            f"{command.value} {command.result}")
        return "\n".join(rows)

    def output(self, text: str) -> None:
        if self.ui_message is not None:
            self.ui_message(text)
            return
        with self.print_lock:
            print(text, flush=True)

    def next_transaction(self) -> int:
        value = self.transaction_id
        self.transaction_id = 1 if value == 0xFFFFFFFF else value + 1
        return value

    def send(self, ip: str, frame: bytes, description: str) -> None:
        self.sock.sendto(frame, (ip, self.robot_port))
        self.output(f"TX {description} | {frame.hex(' ')}")

    def robot_ip(self, robot_id: int) -> str:
        now = time.time()
        online = [entry for entry in self.devices.values()
                  if entry.robot_id == robot_id and now - entry.last_seen <= 6.0]
        if len(online) == 1:
            return online[0].ip
        if len(online) > 1:
            macs = ", ".join(entry.device_mac for entry in online)
            raise ValueError(f"robot {robot_id} has duplicate online ESP32 IDs: {macs}")
        if robot_id in self.robot_peers:
            raise ValueError(
                f"robot {robot_id} is sending status but no DEVICE_ANNOUNCE; "
                "flash the current ESP32 firmware, then wait up to 2 seconds")
        raise ValueError(f"robot {robot_id} has no online ESP32 registration")

    def next_unassigned_device(self) -> DeviceEntry:
        now = time.time()
        available = [entry for entry in self.devices.values()
                     if entry.robot_id == 0 and now - entry.last_seen <= 6.0]
        if len(available) == 1:
            return available[0]
        if not available:
            raise ValueError("no online unassigned ESP32; use devices and power on the target board")
        raise ValueError("multiple unassigned ESP32 devices; power on only the target board, then retry assign")

    def assignment_target(self, robot_id: int) -> tuple[DeviceEntry, bool]:
        """Prefer an online device already carrying robot_id for reassignment."""
        assigned = self.online_robot_device(robot_id, "assignment")
        if assigned is not None:
            return assigned, True
        return self.next_unassigned_device(), False

    def online_robot_device(self, robot_id: int, action: str) -> DeviceEntry | None:
        now = time.time()
        assigned = [entry for entry in self.devices.values()
                    if entry.robot_id == robot_id and now - entry.last_seen <= 6.0]
        if len(assigned) == 1:
            return assigned[0]
        if len(assigned) > 1:
            macs = ", ".join(entry.device_mac for entry in assigned)
            raise ValueError(f"robot {robot_id} has duplicate online ESP32 IDs for {action}: {macs}")
        return None

    def device_table(self) -> str:
        now = time.time()
        rows = ["DEVICE REGISTRY: robot | ESP32 Wi-Fi MAC   | current IP       | controller BLE MAC | drops/txerr | seen"]
        for entry in sorted(self.devices.values(),
                            key=lambda item: (item.robot_id == 0, item.robot_id, item.device_mac)):
            robot = "-" if entry.robot_id == 0 else str(entry.robot_id)
            controller = entry.controller_mac or "-"
            rows.append(f"{robot:>5} | {entry.device_mac:<16} | {entry.ip:<16} | "
                        f"{controller:<18} | {entry.event_queue_drops:5d}/{entry.udp_send_failures:<5d} | "
                        f"{now - entry.last_seen:4.1f}s")
        return "\n".join(rows) if len(rows) > 1 else rows[0] + "\n(no ESP32 announcement received)"

    def record_robot_packet(self, robot: int, frame_type: int, now: float) -> None:
        if robot == 0:
            return
        metric = self.metrics.setdefault(robot, RobotMetrics())
        metric.rx += 1
        if frame_type in {FRAME_STATUS, FRAME_DEVICE_HEALTH, FRAME_MOTION,
                          FRAME_ARMOR_THRESHOLD_STATE}:
            metric.status += 1
        else:
            metric.events += 1
        if metric.last_rx_time is not None:
            gap_ms = (now - metric.last_rx_time) * 1000.0
            metric.intervals.append(gap_ms)
            metric.max_gap_ms = max(metric.max_gap_ms, gap_ms)
        metric.last_rx_time = now

    def acknowledge_reliable_event(self, data: bytes, peer: tuple[str, int]) -> None:
        """ACK V2 death/revive immediately, so ESP32 retransmission can be tested."""
        if len(data) != 9:
            return
        magic, version, frame_type, _robot_id, transaction_id = struct.unpack("<HBBBI", data)
        if magic != MAGIC or version != V2 or frame_type not in {FRAME_DEATH, FRAME_REVIVE}:
            return
        ack = struct.pack("<HBBBIB", MAGIC, V2, FRAME_ACK, frame_type, transaction_id, 0)
        # ESP32 receives every server downlink, including ACK, on its fixed
        # listen port rather than the temporary source port of UDP uplink.
        self.sock.sendto(ack, (peer[0], self.robot_port))
        with self.stats_lock:
            self.window_auto_acks += 1

    def record_packet(self, data: bytes, peer: tuple[str, int]) -> None:
        now = time.monotonic()
        now_epoch = time.time()
        with self.stats_lock:
            self.window_rx += 1
            if len(data) >= 4 and data[:2] == struct.pack("<H", MAGIC) and data[2] == V2:
                frame_type = data[3]
                if frame_type == FRAME_DEVICE_ANNOUNCE and len(data) == 25:
                    _, _, _, robot, device, controller, drops, tx_errors = struct.unpack(
                        "<HBBB6s6sII", data)
                    device_key = mac_text(device)
                    controller_text = mac_text(controller) if any(controller) else None
                    entry = DeviceEntry(device_key, robot, peer[0], controller_text,
                                        drops, tx_errors, now_epoch)
                    self.devices[device_key] = entry
                    if robot:
                        self.robot_peers[robot] = peer[0]
                elif frame_type == FRAME_STATUS and len(data) == 14:
                    _, _, _, robot, hp, heat, power, alive, shoot, power_on = struct.unpack(
                        "<HBBBHHHBBB", data)
                    self.last_status[robot] = (hp, heat, power, alive, shoot, power_on)
                    self.robot_peers[robot] = peer[0]
                    self.window_status += 1
                    self.record_robot_packet(robot, frame_type, now)
                elif frame_type == 0x10 and len(data) == 12:
                    _, _, _, robot, damage, outputs, pending, result = struct.unpack("<HBBBIBBB", data)
                    previous = self.last_penalty.get(robot)
                    # Cumulative snapshot: never subtract HP again on the server.
                    if self.penalty_log is not None and (previous is None or previous[0] != damage):
                        record = dict(received_at=now_epoch, robot=robot, peer=peer[0],
                                      overheat_damage=damage,
                                      previous_damage=None if previous is None else previous[0],
                                      outputs=outputs, pending=pending, result=result)
                        try:
                            with self.penalty_log.open("a", encoding="utf-8") as stream:
                                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                        except OSError as exc:
                            self.output(f"Penalty log write failed: {exc}")
                    self.last_penalty[robot] = (damage, outputs, pending, result)
                    self.window_status += 1
                    self.last_event = decode(data)
                    self.record_robot_packet(robot, frame_type, now)
                elif frame_type == 0x11 and len(data) == 9:
                    _, _, _, robot, emergency, actual, pending, failed = struct.unpack("<HBBBBBBB", data)
                    self.last_mode[robot] = (emergency, actual, pending, failed)
                    self.last_event = decode(data)
                    self.record_robot_packet(robot, frame_type, now)
                elif frame_type == 0x12 and len(data)==10:
                    robot=data[4];self.last_selftest[robot]=tuple(data[5:])
                    self.last_event=decode(data);self.record_robot_packet(robot,frame_type,now)
                elif frame_type == FRAME_DEVICE_HEALTH and len(data) == 6:
                    _, _, _, robot, online = struct.unpack("<HBBBB", data)
                    self.last_health[robot] = online
                    self.robot_peers[robot] = peer[0]
                    self.window_status += 1
                    self.record_robot_packet(robot, frame_type, now)
                elif frame_type == FRAME_MOTION and len(data) == 7:
                    _, _, _, robot, motion, _sequence = struct.unpack("<HBBBBB", data)
                    if motion in MOTION_NAMES:
                        self.motion[robot] = (motion, now)
                    self.window_status += 1
                    self.record_robot_packet(robot, frame_type, now)
                elif frame_type == FRAME_ARMOR_THRESHOLD_STATE and len(data) == 22:
                    _, _, _, robot, node, motion, applied_mask, failed_mask, storage, still, moving, applied = struct.unpack(
                        "<HBBBBBBBBIII", data)
                    if 1 <= node <= 4 and motion in MOTION_NAMES:
                        self.thresholds[robot, node] = (still, moving, applied, applied_mask,
                                                       failed_mask, storage, motion, now)
                    self.window_status += 1
                    self.record_robot_packet(robot, frame_type, now)
                elif frame_type == FRAME_ACK and len(data) == 10:
                    _, _, _, kind, tx, result = struct.unpack("<HBBBIB", data)
                    command = self.threshold_commands.get(tx)
                    if kind == FRAME_ARMOR_THRESHOLD_SET and command and peer[0] == command.ip:
                        if result == 0:
                            command.result = "SAVED (CAN application follows)"
                        elif result == 1:
                            command.result = "REJECTED"
                        # result=2 is transient; keep retrying the same tx.
                    self.window_protocol_acks += 1
                    self.last_event = decode(data)
                elif frame_type == FRAME_REVIVE_REQUEST and len(data) == 10:
                    _, _, _, robot, sequence, tx = struct.unpack("<HBBBBI", data)
                    self.revive_requests[robot] = (sequence, tx)
                    self.window_events += 1
                    self.last_event = decode(data)
                    self.event_counts[frame_type] = self.event_counts.get(frame_type, 0) + 1
                    self.record_robot_packet(robot, frame_type, now)
                elif frame_type != FRAME_STATUS:
                    self.window_events += 1
                    self.event_counts[frame_type] = self.event_counts.get(frame_type, 0) + 1
                    self.last_event = decode(data)
                    if len(data) >= 5:
                        self.record_robot_packet(data[4], frame_type, now)
            else:
                self.window_bad += 1

    def summary(self) -> str:
        self.service_threshold_commands()
        with self.stats_lock:
            rx, status, events, bad = (self.window_rx, self.window_status,
                                       self.window_events, self.window_bad)
            acks = self.window_auto_acks
            protocol_acks = self.window_protocol_acks
            self.window_rx = self.window_status = self.window_events = self.window_bad = 0
            self.window_auto_acks = 0
            self.window_protocol_acks = 0
            robots = sorted(set(self.last_status) | set(self.last_health) | set(self.motion))
            states = " ".join(
                self.format_robot_state(robot)
                for robot in robots
            ) or "-"
            event_text = " ".join(f"{EVENT_NAMES.get(kind, f'0x{kind:02X}')}:{count}"
                                  for kind, count in sorted(self.event_counts.items())) or "-"
            self.event_counts.clear()
            network = []
            for robot, metric in sorted(self.metrics.items()):
                intervals = metric.intervals
                metric.intervals = []
                avg_gap = sum(intervals) / len(intervals) if intervals else 0.0
                jitter = ((sum((value - avg_gap) ** 2 for value in intervals) /
                           len(intervals)) ** 0.5) if intervals else 0.0
                network.append(f"R{robot}:rx={metric.rx:2d} gap={avg_gap:5.1f}/"
                               f"{jitter:4.1f}/{metric.max_gap_ms:5.1f}ms")
                metric.rx = metric.status = metric.events = 0
                metric.max_gap_ms = 0.0
            return (f"1s rx={rx:3d} status={status:3d} events={events:2d} ack={acks:2d} "
                    f"udp_ack={protocol_acks:2d} bad={bad:2d}\n"
                    f"   per-robot net: {' | '.join(network) or '-'} | event_types={event_text}\n"
                    f"   {states} | last={self.last_event}")

    def format_robot_state(self, robot: int) -> str:
        status = self.last_status.get(robot)
        health = self.last_health.get(robot, 0)
        business = (f"hp={status[0]} heat={status[1]} power={status[2]}W alive={status[3]} "
                    f"shoot={status[4]} pwr={'ON' if status[5] else 'OFF'}") if status else "business=NO_STATUS"
        armor = "/".join("ON" if health & (1 << (node + 2)) else "OFF" for node in range(4))
        penalty = self.last_penalty.get(robot)
        mode = self.last_mode.get(robot)
        if mode:
            business += (f" EMERGENCY={'ON' if mode[0] else 'OFF'} l431_mode={mode[1]} "
                         f"config_pending=0x{mode[2]:02X} failed=0x{mode[3]:02X}")
        if penalty:
            business += f" overheat_damage={penalty[0]} outputs={penalty[1]:02b} pending={penalty[2]} result={penalty[3]}"
        motion, seen = self.motion.get(robot, (0, 0.0))
        motion_text = MOTION_NAMES.get(motion, "UNKNOWN") if time.monotonic() - seen <= 2.0 else "UNKNOWN"
        return (f"R{robot}:{business} l431={'ON' if health & 0x01 else 'OFF'} "
                f"gun={'ON' if health & 0x02 else 'OFF'} armor[1..4]={armor} motion={motion_text}")

    def current_state_line(self) -> str:
        """Current version of summary's existing third line; no counters reset."""
        with self.stats_lock:
            robots = sorted(set(self.last_status) | set(self.last_health) | set(self.motion))
            states = " ".join(self.format_robot_state(robot) for robot in robots) or "-"
            return f"   {states} | last={self.last_event}"

    def summary_loop(self) -> None:
        while self.running:
            time.sleep(1.0)
            if self.running:
                self.output(self.summary())


def run_prompt_toolkit_ui(server: CliServer, ui_refresh_hz: float) -> None:
    """Run a real split-pane terminal UI: live status above, normal input below."""
    from prompt_toolkit.application import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout
    from prompt_toolkit.widgets import Frame, TextArea

    status = TextArea(read_only=True, scrollbar=True, wrap_lines=False)
    command = TextArea(height=1, prompt="> ", multiline=False)
    messages: list[str] = []
    lock = threading.Lock()

    def add_message(text: str) -> None:
        with lock:
            messages.extend(text.splitlines() or [text])
            del messages[:-6]

    server.ui_message = add_message

    # UI needs to feel live at 10 Hz, but summary() consumes and resets the
    # one-second packet counters.  Keep those two clocks separate.
    last_summary = "Waiting for first 1-second statistics window..."
    next_summary_at = 0.0

    def refresh() -> None:
        nonlocal last_summary, next_summary_at
        now = time.monotonic()
        if now >= next_summary_at:
            last_summary = server.summary()
            next_summary_at = now + 1.0
        with lock:
            recent = "\n".join(messages)
        # Preserve the original three-line layout.  Only replace its existing
        # robot-state line with current data; do not add a duplicate live pane.
        summary_lines = last_summary.splitlines()
        if len(summary_lines) >= 3:
            summary_lines[2] = server.current_state_line()
        rendered_summary = "\n".join(summary_lines)
        status.text = ("ESP32/L431PM 正式 V2 联调 | 真实 L431PM 数据 | 测试 Wi-Fi\n"
                       + rendered_summary
                       + ("\n\n" + recent if recent else ""))

    bindings = KeyBindings()

    @bindings.add("enter")
    def _(event) -> None:
        line = command.text
        command.text = ""
        if not server.command(line):
            server.running = False
            event.app.exit()
        refresh()

    @bindings.add("c-c")
    def _(event) -> None:
        server.running = False
        event.app.exit()

    app = Application(
        layout=Layout(HSplit([
            Frame(status, title="实时通信状态（每秒刷新）"),
            Frame(command, title="命令输入（正常输入，Enter 执行）"),
        ]), focused_element=command),
        key_bindings=bindings,
        full_screen=True,
        refresh_interval=1.0 / ui_refresh_hz,
    )
    refresh()
    try:
        async def run_application() -> None:
            # The task must be created after prompt_toolkit has started its
            # asyncio loop; creating it before app.run_async() raises
            # RuntimeError: no running event loop.
            app.create_background_task(_refresh_task(app, refresh, ui_refresh_hz))
            await app.run_async()

        asyncio.run(run_application())
    finally:
        server.ui_message = None


async def _refresh_task(app, refresh: Callable[[], None], ui_refresh_hz: float) -> None:
    while True:
        refresh()
        app.invalidate()
        await asyncio.sleep(1.0 / ui_refresh_hz)


def server_command(self: CliServer, line: str) -> bool:
    """Normal command handler kept at module scope for the split-pane UI."""
    parts = shlex.split(line)
    if not parts:
        return True
    name = parts[0].lower()
    if name in {"quit", "exit"}:
        return False
    if name == "help":
        self.output("Commands: devices | stats | assign ROBOT_ID | reassign OLD_ROBOT_ID NEW_ROBOT_ID | start/end/power_on/power_off/status ROBOT_ID | hp ROBOT_ID HP (debug) | quit")
        self.output("Rules: no in-round revival or automatic yellow-card damage; ESP32 applies thermal damage.")
        self.output("armor_thr ROBOT_ID NODE_ID still/moving VALUE | armor_thr_show ROBOT_ID")
        return True
    if name in {"devices", "device", "registry"}:
        self.output(self.device_table())
        return True
    if name == "stats":
        self.output(self.summary())
        return True
    try:
        if name == "armor_thr_show" and len(parts) == 2:
            with self.stats_lock:
                text = self.threshold_table(int(parts[1]))
            self.output(text)
        elif name == "armor_thr" and len(parts) == 5:
            robot, node, value = int(parts[1]), int(parts[2]), int(parts[4])
            if parts[3].lower() not in {"still", "moving"}:
                raise ValueError("profile must be still or moving")
            profile = int(parts[3].lower() == "moving")
            if not 1 <= node <= 4 or not 1000 <= value <= 67108864:
                raise ValueError("node must be 1..4; threshold must be 1000..67108864")
            ip = self.robot_ip(robot)
            tx = self.next_transaction()
            frame = struct.pack("<HBBBBBII", MAGIC, V2, FRAME_ARMOR_THRESHOLD_SET, robot, node, profile, value, tx)
            with self.stats_lock:
                if any(command.robot == robot and command.result == "PENDING"
                       for command in self.threshold_commands.values()):
                    raise ValueError("wait for the previous threshold command ACK before changing this robot again")
                self.threshold_commands = {key: command for key, command in self.threshold_commands.items()
                                           if command.result == "PENDING" or command.robot != robot or
                                           (command.node, command.profile) != (node, profile)}
                self.threshold_commands[tx] = ThresholdCommand(robot, node, profile, value, ip, frame, time.monotonic())
            self.send(ip, frame, f"ARMOR_THRESHOLD target={robot} node={node} {parts[3]}={value} tx={tx}")
        elif name in {"reassign", "renumber"} and len(parts) in {3, 4}:
            old_robot_id = int(parts[1])
            new_robot_id = int(parts[2])
            if not 1 <= old_robot_id <= 255 or not 1 <= new_robot_id <= 255:
                raise ValueError("robot IDs must be 1..255")
            if old_robot_id == new_robot_id:
                raise ValueError("old and new robot IDs must differ")
            entry = self.online_robot_device(old_robot_id, "reassign")
            if entry is None:
                raise ValueError(f"robot {old_robot_id} has no online ESP32 registration")
            conflict = self.online_robot_device(new_robot_id, "reassign")
            if conflict is not None and conflict.device_mac != entry.device_mac:
                raise ValueError(f"robot {new_robot_id} is already assigned to ESP32 {conflict.device_mac}")
            device = mac_bytes(entry.device_mac)
            controller = bytes(6) # Actual controller comes only from DEVICE_ANNOUNCE.
            controller_text = entry.controller_mac or "disconnected"
            tx = self.next_transaction()
            frame = struct.pack("<HBBB6s6sI", MAGIC, V2, FRAME_ASSIGNMENT,
                                new_robot_id, device, controller, tx)
            self.send(entry.ip, frame,
                      f"REASSIGN esp={entry.device_mac} ip={entry.ip} "
                      f"robot={old_robot_id}->{new_robot_id} controller={controller_text} tx={tx}")
            if len(parts) == 4:
                self.output("Legacy controller argument ignored; actual MAC is reported by ESP32")
            entry.robot_id = new_robot_id
        elif name == "assign" and len(parts) in {2, 3}:
            robot_id = int(parts[1])
            if not 1 <= robot_id <= 255:
                raise ValueError("robot ID must be 1..255")
            entry, is_reassignment = self.assignment_target(robot_id)
            device = mac_bytes(entry.device_mac)
            ip = entry.ip
            tx = self.next_transaction()
            controller = bytes(6) # Never replay a cached controller binding.
            frame = struct.pack("<HBBB6s6sI", MAGIC, V2, FRAME_ASSIGNMENT,
                                robot_id, device, controller, tx)
            controller_text = entry.controller_mac or "disconnected"
            mode = "reassign" if is_reassignment else "auto-esp"
            self.send(ip, frame, f"ASSIGN {mode}={entry.device_mac} ip={ip} robot={robot_id} controller={controller_text} tx={tx}")
            # Keep the next command from choosing the same board while its
            # persistent assignment ACK is in flight.  A later announce is
            # authoritative and corrects this optimistic display if needed.
            if len(parts) == 3:
                self.output("Legacy controller argument ignored; actual MAC is reported by ESP32")
            entry.robot_id = robot_id
        elif name == "revive" and len(parts) == 2:
            raise ValueError("赛事规则5.4不设局内复活；开始新局使用 start")
        elif name in {"start", "end"} and len(parts) == 2:
            robot_id = int(parts[1])
            ip = self.robot_ip(robot_id)
            frame_type = FRAME_GAME_START if name == "start" else FRAME_GAME_END
            tx = self.next_transaction()
            frame = struct.pack("<HBBBI", MAGIC, V2, frame_type, robot_id, tx)
            self.send(ip, frame, f"{name.upper()} target={robot_id} tx={tx}")
        elif name == "hp" and len(parts) == 3:
            robot_id = int(parts[1])
            ip = self.robot_ip(robot_id)
            tx = self.next_transaction()
            hp = int(parts[2])
            if not 0 <= hp <= 300:
                raise ValueError("HP must be 0..300")
            frame = struct.pack("<HBBBHI", MAGIC, V2, FRAME_SET_HP, robot_id, hp, tx)
            self.send(ip, frame, f"SET_HP target={robot_id} hp={hp} tx={tx}")
        elif name == "status" and len(parts) == 2:
            robot_id = int(parts[1])
            ip = self.robot_ip(robot_id)
            frame = struct.pack("<HBBB", MAGIC, V2, FRAME_STATUS_REQUEST, robot_id)
            self.send(ip, frame, f"STATUS_REQUEST target={robot_id}")
        elif name in {"yellow", "yellow_card"} and len(parts) == 2:
            raise ValueError("赛事规则第8章不采用黄牌自动扣血；由裁判处理违规")
        elif name in {"power_off", "force_power_off", "shutdown"} and len(parts) == 2:
            robot_id = int(parts[1])
            ip = self.robot_ip(robot_id)
            tx = self.next_transaction()
            frame = struct.pack("<HBBBI", MAGIC, V2, FRAME_FORCE_POWER_OFF, robot_id, tx)
            self.send(ip, frame, f"FORCE_POWER_OFF target={robot_id} tx={tx}")
        elif name in {"power_on", "force_power_on", "startup"} and len(parts) == 2:
            robot_id = int(parts[1])
            ip = self.robot_ip(robot_id)
            tx = self.next_transaction()
            frame = struct.pack("<HBBBI", MAGIC, V2, FRAME_FORCE_POWER_ON, robot_id, tx)
            self.send(ip, frame, f"FORCE_POWER_ON target={robot_id} tx={tx}")
        else:
            self.output("Invalid command. Type help.")
    except (ValueError, OSError, struct.error) as exc:
        self.output(f"Command error: {exc}")
    return True


CliServer.command = server_command


def receive_loop(server: CliServer) -> None:
    while True:
        try:
            data, peer = server.sock.recvfrom(256)
        except OSError:
            return
        server.record_packet(data, peer)
        server.acknowledge_reliable_event(data, peer)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="0.0.0.0", help="local IPv4 address")
    parser.add_argument("--port", type=int, default=5005, help="local server UDP port")
    parser.add_argument("--robot-port", type=int, default=5006, help="ESP32 downlink UDP port")
    parser.add_argument("--watch", action="store_true",
                        help="print one receive summary per second; no interactive commands")
    parser.add_argument("--ota", action="store_true", help="open the ESP32 wireless update menu")
    parser.add_argument("--penalty-log", type=Path,
                        default=Path(__file__).resolve().parents[1] / "logs" / "server" / "penalties.jsonl",
                        help="append cumulative overheat damage changes as UTF-8 JSONL")
    parser.add_argument("--ui-hz", type=float, default=10.0,
                        help="interactive UI refresh rate in Hz (default: 10; statistics remain 1-second windows)")
    args = parser.parse_args()
    if args.ota:
        import ota_lan
        try:
            ota_lan.main([])
        except (ValueError, OSError, KeyError) as exc:
            parser.exit(1, f"OTA：{exc}\n")
        return 0

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((args.bind, args.port))
    args.penalty_log.parent.mkdir(parents=True, exist_ok=True)
    server = CliServer(sock=sock, robot_port=args.robot_port, penalty_log=args.penalty_log)
    threading.Thread(target=receive_loop, args=(server,), daemon=True).start()
    server.output(f"Formal V2 CLI listening on {args.bind}:{args.port}; robot downlink port={args.robot_port}")
    server.output(f"Data source: ESP32 match authority + CAN nodes; penalty log: {args.penalty_log}")
    try:
        if args.watch:
            while True:
                time.sleep(1.0)
                server.output(server.summary())
        else:
            if not 1.0 <= args.ui_hz <= 30.0:
                parser.error("--ui-hz must be between 1 and 30")
            run_prompt_toolkit_ui(server, args.ui_hz)
    except (EOFError, KeyboardInterrupt):
        server.output("Stopping.")
    finally:
        server.running = False
        sock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
