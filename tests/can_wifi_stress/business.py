"""Exercise formal ESP firmware with six CAN slave emulators and real BLE input.

Only use on the ESP + analyzer bench. No real slave nodes may share this bus.
"""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import random
import socket
import struct
import sys
import time

import serial

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "host"))
from test_server_cli import CliServer, decode as decode_udp
from xbox_uart_monitor import decode as decode_uart


def token(uid):
    h = 2166136261
    for byte in uid:
        h = ((h ^ byte) * 16777619) & 0xffffffff
    return h & 0xffffff


class Slaves:
    def __init__(self, armor_count=4):
        self.uids = [bytes([0xee, 0x54, i, 0x45, 0x53, 0x54, 0, 0, 0, 0, 0, i]) for i in range(1, armor_count+1)]
        self.by_token = {token(uid): uid for uid in self.uids}
        self.nodes = {}
        self.shots = 0
        self.robot_state = 0
        self.hit_seq = Counter()
        self.pending = {}
        self.counts = Counter()
        self.rounds = 0

    def on_frame(self, ident, data):
        responses = []
        if ident == 0x120 and len(data) == 1:
            self.rounds += 1
            for uid in self.uids:
                for frag in range(4):
                    responses.append((0x121, bytes([data[0], frag])+uid[frag*3:frag*3+3]+token(uid).to_bytes(3, "little")))
        elif ident == 0x122 and len(data) == 8:
            tok = int.from_bytes(data[2:5], "little")
            if tok in self.by_token:
                self.nodes[data[1]] = self.by_token[tok]
                responses.append((0x123, data[:7]+b"\xa5"))
        elif 0x130 <= ident <= 0x16c:
            node, off = (ident-0x130)//16+1, (ident-0x130)%16
            if node in self.nodes:
                if off == 4:
                    responses.append((ident+1, bytes([1, 0, 0, 0, 0, 0, 0, 0])))
                elif off == 6 and len(data) == 8:
                    responses.append((ident+1, data))
                elif off == 10 and len(data) == 1:
                    key = (node, data[0])
                    if key in self.pending:
                        del self.pending[key]
                        self.counts["hit_unique_acked"] += 1
                    self.counts["hit_ack_frames"] += 1
        elif ident == 0x231:
            responses.append((0x232, struct.pack("<IHBB", self.shots, 100, 0, 10)))
        elif ident == 0x233 and len(data) == 8:
            responses.append((0x234, data))
        elif ident == 0x300:
            responses.append((0x301, bytes([1, 0, 3, 0, 0, 0, 0, 0])))
        elif ident == 0x310:
            responses.append((0x311, bytes(8)))
        elif ident == 0x330:
            responses.append((0x331, bytes([4 | self.robot_state << 4])+bytes(7)))
        elif ident in (0x332, 0x334):
            ch = ident == 0x334
            responses.append((ident+1, struct.pack("<HHI", 24000, 500 if ch else 1000, 12000 if ch else 24000)))
        elif ident == 0x336:
            responses.append((0x337, struct.pack("<BBHHH", 0, 0, 25, 600, 500)))
        elif ident == 0x338 and len(data) == 8:
            self.robot_state = data[0]
            responses.append((0x339, bytes([data[0], data[1], 0, data[0]])+bytes(4)))
        elif ident == 0x322 and len(data) == 8:
            responses.append((0x323, data[:7]+b"\x00"))
        return responses

    def hit(self, node, now):
        seq = self.hit_seq[node] & 255
        self.hit_seq[node] += 1
        data = bytes([seq, 0, 100])+struct.pack("<H", 1000)+(20000).to_bytes(3,"little")
        self.pending[node, seq] = now
        self.counts["hit_unique_sent"] += 1
        frames = [(0x133+(node-1)*16, data)]
        if self.counts["hit_unique_sent"] % 10 == 0:
            frames.append(frames[0])
            self.counts["hit_duplicate_sent"] += 1
        return frames


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bind", required=True)
    p.add_argument("--port", default="COM37")
    p.add_argument("--duration", type=float, default=300)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--can-tools", default="E:/py_proj_new/canCheckin")
    args = p.parse_args()
    sys.path.insert(0, args.can_tools)
    from canlib import CanDevice, CanFrame
    args.out.mkdir(parents=True, exist_ok=True)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((args.bind,5005)); sock.setblocking(False)
    server = CliServer(sock=sock,robot_port=5006)
    uart = serial.Serial(port=None,baudrate=115200,timeout=0)
    uart.port,uart.dtr,uart.rts=args.port,False,False
    can=CanDevice(); slaves=Slaves(); rng=random.Random(20261110)
    rx_ids=Counter(); tx_ids=Counter(); udp_types=Counter(); flags=Counter()
    counts=Counter(); can_times=defaultdict(list)
    start=time.monotonic(); measure=None; ending=None; next_progress=0
    next_hit=next_shot=next_hp=0; pending=[]; prev=None; buf=bytearray()
    robot=None; next_node=1
    raw=(args.out/'raw.jsonl').open('w',encoding='utf-8')
    def event(record):
        raw.write(json.dumps({'t':time.monotonic()-start,**record})+'\n')
    try:
        can.open();can.init_channel(1,500000,'normal');can.start_channel(1);uart.open()
        while True:
            now=time.monotonic(); elapsed=now-start
            if measure is None and elapsed>35:
                raise RuntimeError('Six simulated slaves did not become online within 35s')
            for frame in can.receive(1):
                rx_ids[f'{frame.id:03X}']+=1
                event({'can_rx':asdict(frame)|{'data':frame.data.hex()}})
                if frame.time_flag and measure is not None and ending is None:
                    can_times[f'{frame.id:03X}'].append(frame.timestamp)
                pending.extend(slaves.on_frame(frame.id,frame.data))
            while True:
                try:data,source=sock.recvfrom(65535)
                except BlockingIOError:break
                server.record_packet(data,source);server.acknowledge_reliable_event(data,source)
                event({'udp_peer':source,'data':data.hex(),'decoded':decode_udp(data)})
                if measure is not None and ending is None:
                    udp_types[f'{data[3]:02X}']+=1
                    if data[3]==0x0c and len(data)==6:
                        counts['health_reports']+=1
                        counts['health_not_all_online']+=data[5]!=0x3f
            uart_data=uart.read(uart.in_waiting)
            if uart_data:event({'uart_hex':uart_data.hex()})
            buf.extend(uart_data)
            while len(buf)>=14:
                pos=buf.find(b'\xc3\x3c')
                if pos<0:del buf[:-1];break
                if pos:del buf[:pos]
                if len(buf)<14:break
                state=decode_uart(bytes(buf[:14]))
                if state is None:
                    counts['uart_crc_errors']+=measure is not None and ending is None
                    del buf[0];continue
                del buf[:14]
                if measure is not None and ending is None:
                    counts['uart_valid']+=1;flags[str(state.flags)]+=1
                    if prev is not None:counts['uart_sequence_missing']+=(state.sequence-prev-1)&255
                prev=state.sequence
            if measure is None and len(slaves.nodes)==4 and server.devices:
                entry=next(iter(server.devices.values()))
                if server.last_health.get(entry.robot_id)==0x3f:
                    robot,peer=entry.robot_id,entry.ip
                    server.command(f'start {robot}')
                    measure=now; next_hit=now+0.5; next_shot=now+0.1; next_hp=now+2
                    next_progress=now+10
                    print('All six simulated nodes online. Starting 300s business window.',flush=True)
                    event({'business_start':True,'robot':robot,'esp_ip':peer})
            if measure is not None and ending is None:
                age=now-measure
                if age>=args.duration:
                    ending=now;server.command(f'end {robot}');event({'business_end':True,'measured_duration_s':age})
                else:
                    if now>=next_hp:
                        event({'server_command':'hp','value':300})
                        server.command(f'hp {robot} 300');counts['hp_refresh_commands']+=1;next_hp+=2
                    if now>=next_hit:
                        pending.extend(slaves.hit(next_node,now))
                        next_node=next_node%4+1;next_hit=now+rng.uniform(.18,.32)
                    # 10Hz shooting for 5s, then 5s idle exercises attack/end events.
                    if now>=next_shot:
                        if int(age)%10<5:
                            slaves.shots+=1;counts['shot_events_sent']+=1
                            pending.append((0x230,struct.pack('<IHBB',slaves.shots,100,0,10)))
                        next_shot+=.1
                    if now>=next_progress:
                        sample={'elapsed_s':age,'uart':counts['uart_valid'],'can_rx':sum(rx_ids.values()),'can_tx':sum(tx_ids.values()),'hits':slaves.counts['hit_unique_sent'],'hit_acks':slaves.counts['hit_unique_acked'],'udp':sum(udp_types.values()),'health_bad':counts['health_not_all_online']}
                        event({'window':sample})
                        print(json.dumps(sample),flush=True);next_progress+=10
            if pending:
                frames=[CanFrame(id=i,data=d,dlc=len(d)) for i,d in pending]
                accepted=can.transmit(1,frames)
                counts['adapter_rejected']+=len(frames)-accepted
                for i,d in pending[:accepted]:
                    tx_ids[f'{i:03X}']+=1;event({'can_tx':{'id':i,'data':d.hex()}})
                pending=[]
            if ending is not None and now-ending>=3:break
            time.sleep(.001)
        stats=dict(counts)|{'duration_s':ending-measure,'wall_duration_s':time.monotonic()-start,
            'uart_flags':dict(flags),'can_rx_ids':dict(rx_ids),'can_tx_ids':dict(tx_ids),'udp_types':dict(udp_types),
            'simulation':dict(slaves.counts),'hit_acks_pending':len(slaves.pending),
            'devices':{k:asdict(v) for k,v in server.devices.items()},'can_status':can.can_status(1),'can_errors':can.err_info(1),
            'host_bin_sha256':hashlib.sha256((ROOT/'build/esp32_wifi_quality.bin').read_bytes()).hexdigest(),
            'coverage':'Real ESP and BLE controller, emulated four armor nodes + gun + power; no real slave validation'}
        timing={}
        for ident,times in can_times.items():
            intervals=sorted(((b-a)&0xffffffff)*.1 for a,b in zip(times,times[1:]))
            if intervals:timing[ident]={'count':len(times),'p50_ms':intervals[len(intervals)//2],'p99_ms':intervals[min(len(intervals)-1,int(len(intervals)*.99))],'max_ms':intervals[-1]}
        stats['can_hardware_intervals']=timing
        (args.out/'summary.json').write_text(json.dumps(stats,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(stats,ensure_ascii=False,indent=2))
    finally:
        if robot is not None and ending is None:server.command(f'end {robot}')
        raw.close();uart.close();can.close();sock.close()


if __name__=='__main__':main()
