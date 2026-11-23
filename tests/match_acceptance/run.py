"""Bench acceptance: real ESP/L431, simulated gun/armor, existing CAN/server APIs.

Do not run with real gun/armor nodes on the same bus. Power outputs must be unloaded.
No power-node response is simulated. Raw captures distinguish injection from replies.
"""
from __future__ import annotations
import argparse
from collections import Counter
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import socket
import struct
import sys
import time
import serial

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'host'))
sys.path.insert(0, str(ROOT / 'tests/can_wifi_stress'))
from test_server_cli import CliServer, decode
from xbox_uart_monitor import decode as uart_decode
from business import Slaves


class Bench:
    def __init__(self, args):
        sys.path.insert(0, args.can_tools)
        from canlib import CanDevice, CanFrame
        self.Frame = CanFrame
        self.args = args
        args.out.mkdir(parents=True, exist_ok=True)
        self.raw = (args.out/'raw.jsonl').open('w', encoding='utf-8')
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((args.bind, 5005)); self.sock.setblocking(False)
        self.server = CliServer(sock=self.sock, robot_port=5006)
        self.can = CanDevice(); self.can.open()
        self.can.init_channel(1, 500000, 'normal'); self.can.start_channel(1)
        self.uart = serial.Serial(port=None, baudrate=115200, timeout=0)
        self.uart.port=args.port; self.uart.dtr=False; self.uart.rts=False; self.uart.open()
        self.slaves=Slaves(armor_count=2); self.emulate=False
        self.start=time.monotonic(); self.results=[]; self.acks={}; self.frames={}
        self.rx=Counter(); self.stats=Counter(); self.buf=bytearray(); self.prev=None
        self.robot=None; self.ip=None; self.last_uart=None; self.uart_recent=[]
        self.output_intents=[]; self.next_hold_report=0

    def log(self, **record):
        self.raw.write(json.dumps(dict(t=round(time.monotonic()-self.start,6), **record))+'\n')

    def send_can(self, ident, data=b''):
        if self.can.transmit(1,[self.Frame(id=ident,data=data,dlc=len(data))]) != 1:
            raise RuntimeError(f'CAN transmit failed: {ident:03X}')
        self.log(can_tx=f'{ident:03X}',data=data.hex())

    def pump(self, seconds):
        until=time.monotonic()+seconds
        while time.monotonic()<until:
            for f in self.can.receive(1):
                self.rx[f'{f.id:03X}']+=1; self.frames[f.id]=(time.monotonic(), f.data)
                if f.id==0x33a:self.output_intents.append(f.data.hex())
                self.log(can_rx=f'{f.id:03X}',data=f.data.hex(),hw_timestamp=f.timestamp)
                # Never emulate a power slave: L431 responses must be physical.
                if self.emulate and f.id < 0x300:
                    for ident,data in self.slaves.on_frame(f.id,f.data): self.send_can(ident,data)
            while True:
                try: data,peer=self.sock.recvfrom(65535)
                except BlockingIOError: break
                self.server.record_packet(data,peer)
                self.server.acknowledge_reliable_event(data,peer)
                self.log(udp_rx=data.hex(),peer=peer,decoded=decode(data))
                if len(data)==10 and data[3]==0xf0:
                    _,_,_,kind,tx,result=struct.unpack('<HBBBIB',data)
                    self.acks[kind,tx]=result
            received=self.uart.read(self.uart.in_waiting)
            if received:self.log(uart_hex=received.hex())
            self.buf.extend(received)
            while len(self.buf)>=14:
                pos=self.buf.find(b'\xc3\x3c')
                if pos<0: del self.buf[:-1]; break
                if pos: del self.buf[:pos]
                if len(self.buf)<14: break
                state=uart_decode(bytes(self.buf[:14]))
                if state is None:
                    self.stats['uart_crc_errors']+=1; del self.buf[0]; continue
                del self.buf[:14]; self.stats['uart_valid']+=1
                self.stats[f'uart_flags_{state.flags}']+=1
                if self.prev is not None: self.stats['uart_missing']+=(state.sequence-self.prev-1)&255
                self.prev=state.sequence; self.last_uart=state
                self.uart_recent.append((time.monotonic(),state))
                if len(self.uart_recent)>1000: del self.uart_recent[:500]
            time.sleep(.001)

    def check(self,name,passed,**details):
        row=dict(name=name,passed=bool(passed),**details); self.results.append(row)
        self.log(check=row); print(json.dumps(row,ensure_ascii=False),flush=True)

    def cmd(self,name,expected=0,tx=None):
        kind={'start':0x81,'end':0x82,'hp':0x85,'yellow':0x86,'off':0x87,'on':0x88}[name.split()[0]]
        tx=self.server.next_transaction() if tx is None else tx
        frame=struct.pack('<HBBB',0x5254,2,kind,self.robot)
        if kind==0x85: frame+=struct.pack('<H',int(name.split()[1]))
        frame+=struct.pack('<I',tx)
        self.sock.sendto(frame,(self.ip,5006)); self.log(udp_tx=frame.hex(),command=name)
        self.pump(.6)
        self.check('command '+name,self.acks.get((kind,tx))==expected,ack=self.acks.get((kind,tx)),expected=expected,tx=tx)
        return tx

    def status(self): return self.server.last_status.get(self.robot)
    def hp(self): return self.status()[0]
    def power_outputs(self,name,expected):
        # Explicit query gives a new physical L431 status, independent of cached UDP.
        started=time.monotonic();self.send_can(0x330);self.pump(.35)
        frame=self.frames.get(0x331)
        bits=(frame[1][0]>>2)&3 if frame else None
        self.check(name,frame is not None and frame[0]>=started and bits==expected,
                   expected=expected,actual=bits,status=frame[1].hex() if frame else None)

    def power_parameters(self):
        for ident,channel,value in ((8,0,self.args.mode),(2,0,6000),(2,1,6000),(6,0,1),(6,1,0)):
            self.send_can(0x320,bytes((ident,channel,0,0,0,0,201,0)));self.pump(.15)
            frame=self.frames.get(0x321);data=frame[1] if frame else b''
            actual=int.from_bytes(data[2:6],'little') if data else None
            self.check(f'L431 parameter {ident:02X} channel{channel}',len(data)==8 and data[:2]==bytes((ident,channel)) and data[6]==201 and data[7]==0 and actual==value,actual=actual,expected=value)
    def hit(self,node=1,duplicate=False,wait=.55):
        frames=self.slaves.hit(node,time.monotonic())
        ident,data=frames[0]; self.send_can(ident,data)
        if duplicate: self.send_can(ident,data)
        self.pump(wait)

    def shot(self,count=1):
        self.slaves.shots+=count
        self.send_can(0x230,struct.pack('<IHBB',self.slaves.shots,123,0,199))

    def main(self):
        self.pump(4)
        if not self.server.devices: raise RuntimeError('No ESP DEVICE_ANNOUNCE')
        entry=next(iter(self.server.devices.values()));self.robot=entry.robot_id;self.ip=entry.ip
        if not self.robot:
            self.server.command('assign 7');self.pump(3);self.robot=7
        self.check('registration + BLE identity',True,device=asdict(entry))
        # Passive detection precedes any emulated IDs.
        physical_ids=[k for k in self.rx if k=='121' or k=='123' or k in ('230','232') or
                      0x130<=int(k,16)<=0x16f and (int(k,16)-0x130)%16 in (0,1,2,3,5,7,9,13)]
        if physical_ids: raise RuntimeError(f'Real armor/gun traffic detected; no emulation: {physical_ids}')
        self.emulate=True
        deadline=time.monotonic()+12
        while len(self.slaves.nodes)<2 and time.monotonic()<deadline:self.pump(.2)
        self.pump(2)
        self.check('two emulated armor assigned',len(self.slaves.nodes)==2,nodes=list(self.slaves.nodes))
        self.check('health gun+two armor',self.server.last_health.get(self.robot,0)&0x0e==0x0e,
                   health=self.server.last_health.get(self.robot))
        self.check('real L431 replies',self.rx['301']>0 and self.rx['331']>0,rx301=self.rx['301'],rx331=self.rx['331'])
        mode=self.server.last_mode.get(self.robot)
        self.check('firmware mode',mode is not None and mode[0]==self.args.mode,mode=mode)
        self.check('real L431 configuration applied',mode is not None and mode==(self.args.mode,self.args.mode,0,0),mode=mode)
        self.check('initial status alive',self.status() is not None and self.hp()==300,status=self.status())
        if self.rx['331']:self.power_parameters()
        if self.args.mode:
            self.pump(10) # power-on counts as START; ensure initial command can be accepted
        self.cmd('start'); self.check('START resets state',self.hp()==300 and self.status()[1]==0,status=self.status())
        if self.rx['331']:self.power_outputs('START L431 outputs ON',3)
        wrong_tx=self.server.next_transaction()
        wrong=struct.pack('<HBBBHI',0x5254,2,0x85,(self.robot%255)+1,1,wrong_tx)
        self.sock.sendto(wrong,(self.ip,5006));self.pump(.5)
        self.check('foreign target HP command ignored',self.hp()==300 and (0x85,wrong_tx) not in self.acks,hp=self.hp())
        self.hit(1,True); self.check('HIT + duplicate once',self.hp()==280,hp=self.hp())
        self.pump(.2); self.check('HIT application ACK',self.slaves.counts['hit_ack_frames']>=2,counts=dict(self.slaves.counts))
        tx=self.cmd('start',3 if self.args.mode else 0)
        self.check('START interval / normal refresh',self.hp()==(280 if self.args.mode else 300),hp=self.hp())
        self.cmd('yellow',1);self.cmd('hp 260',3 if self.args.mode else 0)
        if not self.args.mode:
            self.check('SET_HP',self.hp()==260,hp=self.hp());self.cmd('start')
        self.shot(); self.pump(.55)
        heat=self.status()[1]; self.check('one shot heat, ignores gun legacy heat',3<=heat<=10,heat=heat)
        self.send_can(0x230,struct.pack('<IHBB',self.slaves.shots,123,0,199));self.pump(.2)
        self.check('duplicate shot no extra heat',self.status()[1]<=heat,heat=self.status()[1])
        self.slaves.shots+=2
        # UDP may arrive in batches on Windows; wait for evidence of the +20,
        # bounded below one second so cooling cannot erase the increment.
        query_deadline=time.monotonic()+.8
        while self.status()[1]<12 and time.monotonic()<query_deadline:self.pump(.05)
        self.check('query recovers missing shot events',self.status()[1]>=12,status=self.status())
        before=self.hp();self.shot(30);self.pump(2.4)
        self.check('overheat punishment / bypass',self.hp()==before if self.args.mode else self.hp()<=before-20,
                   hp=self.hp(),before=before,heat=self.status()[1],penalty=self.server.last_penalty.get(self.robot))
        old_hp=self.hp();self.cmd('end',3 if self.args.mode else 0)
        self.check('END mode behavior',self.status()[4]==(1 if self.args.mode else 0),status=self.status())
        if self.rx['331']:self.power_outputs('END L431 actual outputs',3 if self.args.mode else 1)
        if not self.args.mode:self.cmd('start')
        self.hit(2); self.check('second armor HIT',self.hp()==(old_hp-20 if self.args.mode else 280),status=self.status())
        # Real output commands only if L431 actually replied, never synthesize an ACK.
        if self.args.mode or self.rx['331']:
            self.cmd('off',3 if self.args.mode else 0)
            if self.rx['331']:self.power_outputs('server OFF actual outputs',3 if self.args.mode else 0)
            self.cmd('on',3 if self.args.mode else 0)
            if self.rx['331']:self.power_outputs('server ON actual outputs',3)
        else:
            self.check('physical power commands',False,reason='L431 has no CAN reply; deferred')
            self.cmd('off',2);self.cmd('on',2);self.cmd('start')
            self.check('missing power ACK does not block START',self.hp()==300 and self.status()[4]==1,status=self.status())
        # Fresh round then exactly15 valid hits distributed across two armor nodes.
        if self.args.mode:self.pump(10)
        self.cmd('start');tx_start=self.server.transaction_id-1
        for i in range(15):self.hit(i%2+1,wait=.05)
        self.pump(.7)
        self.check('15 HIT -> 0HP',self.hp()==0 and not self.status()[3] and not self.status()[4],status=self.status())
        if self.rx['331']:self.power_outputs('0HP L431 actual outputs',0 if self.args.mode else 1)
        self.hit(1); self.check('extra HIT after death no underflow',self.hp()==0,hp=self.hp())
        self.check('death output intent on real CAN',bool(self.output_intents) and bytes.fromhex(self.output_intents[-1])[:2]==bytes((3,0 if self.args.mode else 1)),last=self.output_intents[-1] if self.output_intents else None)
        self.cmd('hp 300',3 if self.args.mode else 1)
        self.check('SET_HP cannot revive',self.hp()==0,hp=self.hp())
        recent=[s for t,s in self.uart_recent if t>time.monotonic()-.4]
        self.check('death UART axes/triggers/buttons zero',bool(recent) and all(not any((s.lx,s.ly,s.rx,s.ry,s.lt,s.rt,s.dpad,s.buttons_1,s.buttons_2)) for s in recent),samples=len(recent))
        if self.args.mode:
            self.cmd('start',3);self.check('ignored START does not revive',self.hp()==0,hp=self.hp());self.pump(10)
            self.cmd('start',0,tx=tx_start);self.check('accepted START transaction replay no revive',self.hp()==0,hp=self.hp())
        self.cmd('start');self.check('new round restores 300HP',self.hp()==300 and self.status()[1]==0,status=self.status())
        if self.rx['331']:self.power_outputs('new round L431 actual outputs ON',3)
        if self.args.mode and not self.rx['331']:
            self.check('new round output intent on real CAN',False,reason='L431 mode08 ACK missing; ON remains pending as designed')
        else:
            self.check('new round output intent on real CAN',bool(self.output_intents) and bytes.fromhex(self.output_intents[-1])[:2]==bytes((3,3)),last=self.output_intents[-1] if self.output_intents else None)
        hold_start=time.monotonic(); before_uart=self.stats['uart_valid'];before_missing=self.stats['uart_missing']
        hold_until=hold_start+self.args.hold
        while time.monotonic()<hold_until:
            self.pump(min(10,max(.01,hold_until-time.monotonic())))
            print(f'Hold {time.monotonic()-hold_start:.0f}/{self.args.hold:.0f}s HP={self.hp()} UART={self.stats["uart_valid"]} mode={self.server.last_mode.get(self.robot)}',flush=True)
        span=time.monotonic()-hold_start;rate=(self.stats['uart_valid']-before_uart)/span
        self.check('sustained match + controller timing',self.hp()==300 and 98<=rate<=102 and self.stats['uart_missing']==before_missing,duration=span,uart_hz=rate,status=self.status())
        self.check('UART continuous CRC/sequence',self.stats['uart_crc_errors']==0 and self.stats['uart_missing']==0,stats=dict(self.stats))

    def close(self):
        summary=dict(mode=self.args.mode,duration=time.monotonic()-self.start,results=self.results,
                     stats=dict(self.stats),can_ids=dict(self.rx),last_status=self.status(),
                     last_mode=self.server.last_mode.get(self.robot),can_errors=self.can.err_info(1),
                     firmware_sha256=hashlib.sha256((ROOT/('build_emergency' if self.args.mode else 'build')/'esp32_wifi_quality.bin').read_bytes()).hexdigest())
        (self.args.out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
        self.raw.close();self.uart.close();self.can.close();self.sock.close()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bind',required=True);p.add_argument('--port',default='COM37')
    p.add_argument('--can-tools',default='E:/py_proj_new/canCheckin')
    p.add_argument('--mode',type=int,choices=(0,1),required=True);p.add_argument('--out',type=Path,required=True)
    p.add_argument('--hold',type=float,default=5,help='additional steady match seconds; use300 for five minutes')
    b=Bench(p.parse_args())
    try:b.main()
    finally:b.close()
    raise SystemExit(0 if all(row['passed'] for row in b.results) else 1)
