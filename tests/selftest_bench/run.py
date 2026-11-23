"""Unloaded ESP + real L431 bench; gun and two armor nodes are emulated."""
import argparse
import hashlib
import json
from pathlib import Path
import socket
import sys
import time
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tests/match_acceptance'))
from run import Bench
from business import Slaves

class TwoSlaves(Slaves):
    def __init__(self):
        super().__init__(armor_count=2)
        self.drop=None
    def on_frame(self,ident,data):
        return [(i,d) for i,d in super().on_frame(ident,data) if i!=self.drop]

class Test(Bench):
    def close(self):
        super().close()
        path=self.args.out/'summary.json'
        summary=json.loads(path.read_text(encoding='utf-8'))
        image=ROOT/'build/can_wifi_stress/esp32_can_wifi_stress.bin'
        summary['firmware_image']='build/can_wifi_stress/esp32_can_wifi_stress.bin'
        summary['firmware_sha256']=hashlib.sha256(image.read_bytes()).hexdigest()
        path.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    def snapshot(self,command='GET'):
        self.diag.sendto(command.encode(),(self.ip,5010))
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            # Continue replying to real CAN queries while waiting for UDP.
            self.pump(.005)
            try:packet=self.diag.recv(8192)
            except BlockingIOError:continue
            result=json.loads(packet);self.log(diagnostic=result,command=command)
            return result
        raise TimeoutError(f'diagnostic UDP snapshot timeout: {command}')
    def case(self,name,drop,expected_mask):
        self.slaves.drop=drop
        self.snapshot('BUTTON 0');self.pump(.2)
        baseline=self.status()[:2];rgb=self.snapshot()['rgb']
        runs=self.snapshot()['selftest'][5]
        self.snapshot('BUTTON 1');self.pump(1.5)
        self.check(name+' hold <2 seconds',self.snapshot()['selftest'][5]==runs)
        self.pump(.7);snapshot=self.snapshot();state=snapshot['selftest']
        self.check(name+' entered pause',state[0]==1 and state[6]==1 and state[5]==runs+1,state=state)
        self.check(name+' LED off during test',snapshot['rgb']==[0,0,0],rgb=snapshot['rgb'])
        if not drop:
            self.hit(1,wait=.1);self.shot(3);self.pump(.2)
            self.cmd('end',expected=3)
            self.check('test HIT/SHOT/END preserve HP and heat',self.status()[:2]==baseline,status=self.status(),baseline=baseline)
        self.pump(2.1)
        limit=time.monotonic()+2
        state=self.snapshot()['selftest']
        while state[0] and time.monotonic()<limit:
            self.pump(.1);state=self.snapshot()['selftest']
        self.check(name+' result',state[2]==(2 if expected_mask else 1) and state[4]==expected_mask and state[6]==0,state=state)
        if not drop:
            self.check('test events not replayed on resume',self.status()[:2]==baseline,status=self.status())
            self.hit(1);self.check('fresh HIT after resume',self.hp()==baseline[0]-20,hp=self.hp())
        colors=[];until=time.monotonic()+3.4
        while time.monotonic()<until:
            colors.append(self.snapshot()['rgb']);self.pump(.06)
        if expected_mask:
            self.check(name+' red/off flash observed',[0,0,0] in colors and any(c[0]==0 and c[1]>0 and c[2]==0 for c in colors),colors=list({tuple(c) for c in colors}))
        final=self.snapshot()
        self.check(name+' LED profile restored',final['selftest'][1]==0 and final['rgb']==rgb,before=rgb,after=final['rgb'])
        self.pump(.2);self.check(name+' held button does not retrigger',self.snapshot()['selftest'][5]==runs+1)
        self.snapshot('BUTTON 0');self.pump(.1)
    def main(self):
        self.diag=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);self.diag.setblocking(False)
        self.pump(4)
        if not self.server.devices:raise RuntimeError('No ESP registration')
        entry=next(iter(self.server.devices.values()));self.robot=entry.robot_id;self.ip=entry.ip
        if any(k=='121' or k=='123' or k in ('230','232') or 0x130<=int(k,16)<=0x16f for k in self.rx):
            raise RuntimeError('Physical gun/armor detected; refusing emulator collision')
        self.slaves=TwoSlaves();self.emulate=True
        until=time.monotonic()+12
        while len(self.slaves.nodes)<2 and time.monotonic()<until:self.pump(.2)
        self.pump(2)
        self.check('two armor assigned, real L431 status',len(self.slaves.nodes)==2 and self.rx['331']>0,nodes=list(self.slaves.nodes),power_replies=self.rx['331'])
        self.cmd('start');self.case('all communicating',None,0)
        self.case('gun status suppressed',0x232,4)
        self.case('second armor status suppressed',0x145,2)
        self.slaves.drop=None;self.case('communication restored',None,0)
        self.snapshot('BUTTON -1');self.diag.close()
        self.check('UART CRC/sequence maintained',not self.stats['uart_crc_errors'] and not self.stats['uart_missing'],stats=dict(self.stats))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bind',required=True);p.add_argument('--port',default='COM37')
    p.add_argument('--can-tools',default='E:/py_proj_new/canCheckin');p.add_argument('--out',type=Path,required=True)
    args=p.parse_args();args.mode=0
    b=Test(args)
    try:b.main()
    finally:b.close()
    raise SystemExit(0 if b.results and all(r['passed'] for r in b.results) else 1)
