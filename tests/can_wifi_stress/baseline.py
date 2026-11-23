"""Read-only concurrent CAN, UART controller and formal V2 server capture."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import socket
import sys
import time

import serial

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "host"))
from test_server_cli import CliServer, decode as decode_udp
from xbox_uart_monitor import decode as decode_uart


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--can-tools", default="E:/py_proj_new/canCheckin")
    parser.add_argument("--port", default="COM37")
    parser.add_argument("--bind", required=True)
    parser.add_argument("--duration", type=float, default=60)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, args.can_tools)
    from canlib import CanDevice

    args.out.mkdir(parents=True, exist_ok=True)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((args.bind, 5005))
    sock.setblocking(False)
    server = CliServer(sock=sock, robot_port=5006)
    uart = serial.Serial(port=None, baudrate=115200, timeout=0)
    uart.port, uart.dtr, uart.rts = args.port, False, False
    can = CanDevice()
    stats = {"uart_valid": 0, "uart_sequence_missing": 0, "uart_crc_errors": 0}
    flags, ids, types = Counter(), Counter(), Counter()
    can_times = defaultdict(list)
    previous_sequence = None
    buf = bytearray()
    start = time.monotonic()
    next_progress = start + 10
    try:
        can.open()
        can.init_channel(1, 500000, "normal")
        can.start_channel(1)
        uart.open()
        with (args.out / "raw.jsonl").open("w", encoding="utf-8") as raw:
            while time.monotonic() - start < args.duration:
                now = time.monotonic() - start
                for frame in can.receive(1):
                    ids[f"{frame.id:03X}"] += 1
                    if frame.time_flag:
                        can_times[f"{frame.id:03X}"].append(frame.timestamp)
                    raw.write(json.dumps({"t": now, "can": asdict(frame) | {"data": frame.data.hex()}}) + "\n")
                while True:
                    try:
                        data, peer = sock.recvfrom(65535)
                    except BlockingIOError:
                        break
                    server.record_packet(data, peer)
                    server.acknowledge_reliable_event(data, peer)
                    types[f"{data[3]:02X}" if len(data) >= 4 else "short"] += 1
                    raw.write(json.dumps({"t": now, "udp_peer": peer, "data": data.hex(), "decoded": decode_udp(data)}) + "\n")
                received = uart.read(uart.in_waiting)
                if received:
                    raw.write(json.dumps({"t": now, "uart_hex": received.hex()}) + "\n")
                    buf.extend(received)
                while len(buf) >= 14:
                    pos = buf.find(b"\xc3\x3c")
                    if pos < 0:
                        del buf[:-1]
                        break
                    if pos:
                        del buf[:pos]
                    if len(buf) < 14:
                        break
                    state = decode_uart(bytes(buf[:14]))
                    if state is None:
                        stats["uart_crc_errors"] += 1
                        del buf[0]
                        continue
                    del buf[:14]
                    stats["uart_valid"] += 1
                    flags[str(state.flags)] += 1
                    if previous_sequence is not None:
                        stats["uart_sequence_missing"] += (state.sequence - previous_sequence - 1) & 255
                    previous_sequence = state.sequence
                if time.monotonic() >= next_progress:
                    print(f"{now:.0f}s UART={stats['uart_valid']} CAN={sum(ids.values())} UDP={sum(types.values())}", flush=True)
                    next_progress += 10
                time.sleep(0.001)
        stats.update(duration_s=time.monotonic() - start, uart_flags=dict(flags), can_ids=dict(ids),
                     udp_types=dict(types), devices={key: asdict(value) for key, value in server.devices.items()},
                     can_status=can.can_status(1), can_errors=can.err_info(1))
        timing = {}
        for key, times in can_times.items():
            intervals = sorted(((b - a) & 0xffffffff) * 0.1 for a, b in zip(times, times[1:]))
            if intervals:
                timing[key] = {"intervals": len(intervals), "min_ms": intervals[0],
                               "median_ms": intervals[len(intervals)//2], "max_ms": intervals[-1]}
        stats["can_hardware_intervals"] = timing
        stats["firmware_sha256"] = hashlib.sha256((ROOT / "build/esp32_wifi_quality.bin").read_bytes()).hexdigest()
        (args.out / "summary.json").write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(stats, indent=2, ensure_ascii=False))
    finally:
        uart.close()
        can.close()
        sock.close()


if __name__ == "__main__":
    main()
