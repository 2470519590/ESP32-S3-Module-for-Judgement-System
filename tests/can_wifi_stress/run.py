"""Single-owner USB-CAN + Wi-Fi load + controller capture for stress image."""
from __future__ import annotations
import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
import socket
import struct
import sys
import time
import ctypes

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "host"))
from test_server_cli import CliServer
from xbox_uart_monitor import decode
import serial


def crc16(data):
    crc = 0xffff
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xffff if crc & 0x8000 else (crc << 1) & 0xffff
    return crc


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bind", required=True)
    p.add_argument("--esp", required=True)
    p.add_argument("--port", default="COM37")
    p.add_argument("--can-tools", default="E:/py_proj_new/canCheckin")
    p.add_argument("--stages", required=True, help="name:seconds:ESP_CAN_fps:PC_CAN_fps:WiFi_TX_bps;...")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--drain", type=float, default=3)
    p.add_argument("--emulate-slaves", action="store_true")
    p.add_argument("--can-only-gate", action="store_true", help="Record controller faults but only gate escalation on CAN integrity/reset")
    args = p.parse_args()
    sys.path.insert(0, args.can_tools)
    from canlib import CanDevice, CanFrame
    from business import Slaves
    assert crc16(b"123456789") == 0x29b1
    args.out.mkdir(parents=True, exist_ok=True)
    sockets = []
    for port in (5005, 5011, 5012):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        sock.bind((args.bind, port))
        sock.setblocking(False)
        sockets.append(sock)
    business, command, load = sockets
    server = CliServer(sock=business, robot_port=5006)
    can = CanDevice()
    uart = serial.Serial(port=None, baudrate=115200, timeout=0)
    uart.port, uart.dtr, uart.rts = args.port, False, False
    raw = (args.out / "samples.jsonl").open("w", encoding="utf-8")
    results = []
    buf = bytearray()
    previous_uart = None
    # Improve Windows generator pacing; balanced in finally, firmware unchanged.
    timer_started = ctypes.windll.winmm.timeBeginPeriod(1) == 0
    try:
        can.open(); can.init_channel(1, 500000, "normal"); can.start_channel(1)
        uart.open()
        for stage_index, specification in enumerate(args.stages.split(";")):
            name, seconds, esp_fps, pc_fps, wifi_bps = specification.split(":")
            seconds, esp_fps, pc_fps, wifi_bps = float(seconds), int(esp_fps), int(pc_fps), int(wifi_bps)
            run = (int(time.time()) + stage_index) % 60000 + 1
            stats = dict(name=name, run=run, duration_s=seconds, esp_fps=esp_fps, pc_fps=pc_fps,
                         wifi_bps=wifi_bps, pc_can_accepted=0, pc_can_rejected=0,
                         esp_can_received=0, esp_can_gaps=0, esp_can_crc_bad=0,
                         wifi_received=0, wifi_gaps=0, wifi_duplicates=0, wifi_payload_bad=0,
                         uart_valid=0, uart_missing=0, uart_crc_bad=0)
            flags = Counter(); can_ids = Counter(); snapshots = []
            expected_can = expected_wifi = 0
            seen_wifi = set()
            slaves = Slaves() if args.emulate_slaves else None
            emulated_tx = 0
            begin = time.monotonic(); next_poll = begin + 1
            next_progress = begin + 10
            start_cmd = f"RUN {run} {esp_fps} {wifi_bps}".encode()
            command.sendto(start_cmd, (args.esp, 5010))
            stopping = False; stop_at = begin + seconds; deadline = stop_at + args.drain
            reset_seen = False
            while time.monotonic() < deadline:
                now = time.monotonic(); elapsed = now - begin
                if now >= stop_at and not stopping:
                    command.sendto(b"STOP", (args.esp, 5010)); stopping = True
                # Do not send the first CAN frames before ESP acknowledges RUN.
                if not stopping and snapshots:
                    due = int(elapsed * pc_fps) - stats["pc_can_accepted"]
                    if due > 0:
                        frames = []
                        for seq in range(stats["pc_can_accepted"], stats["pc_can_accepted"] + min(due, 50)):
                            data = struct.pack("<HI", run, seq)
                            frames.append(CanFrame(id=0x6e1, data=data+struct.pack("<H",crc16(data)), dlc=8))
                        count = can.transmit(1, frames)
                        stats["pc_can_accepted"] += count
                        stats["pc_can_rejected"] += len(frames)-count
                for frame in can.receive(1):
                    can_ids[f"{frame.id:03X}"] += 1
                    if slaves:
                        replies = slaves.on_frame(frame.id, frame.data)
                        if replies:
                            count = can.transmit(1, [CanFrame(id=i,data=d,dlc=len(d)) for i,d in replies])
                            emulated_tx += count
                            stats["emulated_rejected"] = stats.get("emulated_rejected",0)+len(replies)-count
                    if frame.id == 0x6e0 and len(frame.data) == 8:
                        r, seq, crc = struct.unpack("<HIH", frame.data)
                        if r == run:
                            stats["esp_can_received"] += 1
                            stats["esp_can_crc_bad"] += crc16(frame.data[:6]) != crc
                            if seq != expected_can: stats["esp_can_gaps"] += 1
                            expected_can = seq + 1
                for sock in sockets:
                    # Bounded service batch lets all three sockets and UART run.
                    for _ in range(256):
                        try: data, peer = sock.recvfrom(65535)
                        except BlockingIOError: break
                        if sock is business:
                            server.record_packet(data, peer); server.acknowledge_reliable_event(data, peer)
                        elif sock is command:
                            snap = json.loads(data)
                            raw.write(json.dumps({"t": elapsed, "stage": name, "esp": snap})+"\n")
                            if snap.get("run") == run: snapshots.append(snap)
                            elif snapshots:
                                stats["unexpected_run_snapshot"] = snap
                                reset_seen = True
                        elif len(data) == 1200:
                            r, seq = struct.unpack_from("<II", data)
                            if r != run: continue
                            stats["wifi_received"] += 1
                            stats["wifi_payload_bad"] += data[8:] != b"\x5a" * 1192
                            if seq in seen_wifi: stats["wifi_duplicates"] += 1
                            seen_wifi.add(seq)
                            if seq > expected_wifi: stats["wifi_gaps"] += seq - expected_wifi
                            expected_wifi = max(expected_wifi, seq+1)
                uart_data = uart.read(uart.in_waiting)
                if uart_data:
                    raw.write(json.dumps({"t": elapsed, "stage": name, "uart_hex": uart_data.hex()})+"\n")
                buf.extend(uart_data)
                while len(buf) >= 14:
                    pos = buf.find(b"\xc3\x3c")
                    if pos < 0: del buf[:-1]; break
                    if pos: del buf[:pos]
                    if len(buf) < 14: break
                    state = decode(bytes(buf[:14]))
                    if state is None:
                        stats["uart_crc_bad"] += 1; del buf[0]; continue
                    del buf[:14]; stats["uart_valid"] += 1; flags[str(state.flags)] += 1
                    if previous_uart is not None: stats["uart_missing"] += (state.sequence-previous_uart-1)&255
                    previous_uart = state.sequence
                if now >= next_poll:
                    command.sendto(b"GET", (args.esp, 5010)); next_poll = now+1
                if now >= next_progress:
                    snap = snapshots[-1] if snapshots else {}
                    print(json.dumps({"stage":name,"elapsed":round(elapsed,1),"pc_accepted":stats['pc_can_accepted'],"esp_received":snap.get('can_rx'),"rx_drops":snap.get('rx_drop_total'),"ctrl_stale":snap.get('ctrl_stale'),"ctrl_disconnected":snap.get('ctrl_disconnected')}),flush=True)
                    next_progress=now+10
                if reset_seen:
                    stats["run_interrupted"] = True
                    break
                time.sleep(0.001)
            stats["uart_flags"] = dict(flags); stats["can_ids"] = dict(can_ids)
            stats["esp_final"] = snapshots[-1] if snapshots else None
            stats["esp_first"] = snapshots[0] if snapshots else None
            stats["telemetry_samples"] = len(snapshots)
            stats["emulated_tx"] = emulated_tx
            stats["drain_s"] = args.drain
            active = [x for x in snapshots if x.get('elapsed_us',0)<seconds*1e6 and x.get('run')==run]
            if len(active)>2:
                a,b=active[1],active[-1]
                stats['measured_esp_rx_fps']=(b['can_rx']-a['can_rx'])*1e6/(b['elapsed_us']-a['elapsed_us'])
                stats['measured_rx_span_s']=(b['elapsed_us']-a['elapsed_us'])/1e6
                stats['rx_queue_pending_peak_sampled']=max(x.get('rx_pending',0) for x in active)
            stats["can_status"] = can.can_status(1); stats["can_errors"] = can.err_info(1)
            stats["devices"] = {k:asdict(v) for k,v in server.devices.items()}
            stats["wifi_goodput_mbps"] = stats["wifi_received"] * 1200 * 8 / seconds / 1e6
            if snapshots:
                final, first = snapshots[-1], snapshots[0]
                stats["wifi_final_missing"] = final["wifi_tx"] - len(seen_wifi)
                stats["can_tx_final_missing"] = final["can_tx"]-stats["esp_can_received"]
                stats["can_rx_final_missing"] = stats["pc_can_accepted"]-final["can_rx"]
                stats["can_rx_drop_delta"] = final["rx_drop_total"]-first["rx_drop_total"]
            results.append(stats)
            (args.out / "results.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf-8")
            print(json.dumps({k:v for k,v in stats.items() if k not in ("esp_final","esp_first","devices")},ensure_ascii=False),flush=True)
            if not snapshots:
                print("No telemetry; stopping subsequent stages",flush=True); break
            if reset_seen:
                print("Run changed/reset observed; final counts are incomplete",flush=True); break
            if (stats["uart_missing"] or stats["uart_crc_bad"] or stats["esp_can_gaps"] or stats["esp_can_crc_bad"] or final["can_tx_fail"] or final["can_gap"] or final["can_bad"] or
                stats["can_tx_final_missing"] or stats["can_rx_final_missing"] or stats["can_rx_drop_delta"] or
                ((final["ctrl_stale"] or final["ctrl_disconnected"]) and not args.can_only_gate) or final["bus_off_total"]):
                print("Failure observed; stopping load escalation",flush=True); break
    finally:
        command.sendto(b"STOP", (args.esp, 5010))
        raw.close(); uart.close(); can.close()
        for sock in sockets: sock.close()
        if timer_started: ctypes.windll.winmm.timeEndPeriod(1)


if __name__ == "__main__": main()
