"""Capture real ESP/L431 and emulate armor/gun; use instrumented diagnostic image."""
import argparse,json,socket,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tests/match_acceptance'))
from run import Bench

class Diagnosis(Bench):
    def pump(self,seconds):
        if not getattr(self,'load_active',False):return super().pump(seconds)
        until=time.monotonic()+seconds
        while time.monotonic()<until:
            now=time.monotonic()
            if now>=self.load_due:
                count=max(1,int((now-self.load_due)*self.args.load_fps)+1)
                batch=[self.Frame(id=0x080,data=(self.load_sequence+i).to_bytes(4,'little')+bytes(4),dlc=8) for i in range(count)]
                sent=self.can.transmit(1,batch)
                if sent!=count:raise RuntimeError(f'competition batch only accepted {sent}/{count}')
                for frame in batch:self.log(can_tx='080',data=frame.data.hex())
                self.load_sequence+=count;self.load_due+=count/self.args.load_fps
            super().pump(min(.001,max(.0001,until-time.monotonic())))
    def snapshot(self):
        self.diag.sendto(b'STATUS',(self.ip,5010))
        deadline=time.monotonic()+3;retry_due=time.monotonic()+.5
        while time.monotonic()<deadline:
            self.pump(.01)
            if time.monotonic()>=retry_due:
                self.diag.sendto(b'STATUS',(self.ip,5010));retry_due=time.monotonic()+.5
            try:data,_=self.diag.recvfrom(8192)
            except BlockingIOError:continue
            s=json.loads(data);self.log(tx_diagnosis=s);return s
        raise RuntimeError('diagnostic UDP snapshot timeout')
    def maintenance(self,enter):
        seq=171+enter
        self.send_can(0x110,bytes((0xa5,seq,enter,0,0,0,0,0)))
        self.pump(.5)
        frame=self.frames.get(0x111)
        if not frame or frame[1][:3]!=bytes((0x5a,seq,enter)):raise RuntimeError('maintenance ACK missing')
    def main(self):
        self.pump(4)
        entry=next(iter(self.server.devices.values()));self.robot=entry.robot_id;self.ip=entry.ip
        self.diag=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);self.diag.setblocking(False)
        # Bound capture with acknowledged pause and empty TX queue, so submissions
        # cannot be mistaken for frames outside the observation window.
        self.maintenance(1);before=self.snapshot()
        self.emulate=True;self.maintenance(0)
        self.load_active=bool(self.args.load_fps);self.load_due=time.monotonic();self.load_sequence=0
        start=time.monotonic();next_snapshot=start
        while time.monotonic()-start<self.args.hold:
            self.pump(.05)
            if time.monotonic()>=next_snapshot:
                s=self.snapshot();next_snapshot+=1
                if int(time.monotonic()-start)%10==0:print(f'{time.monotonic()-start:.1f}s failed={s["tx_failed"]} arb={s["arb_lost"]} buserr={s["bus_errors"]}',flush=True)
        self.load_active=False
        self.maintenance(1);after=self.snapshot()
        self.log(diagnosis_window=dict(before=before,after=after))
        self.maintenance(0);self.diag.close()
        (self.args.out/'diagnosis.json').write_text(json.dumps(dict(before=before,after=after),indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--bind',required=True)
    p.add_argument('--port',default='COM37');p.add_argument('--can-tools',default='E:/py_proj_new/canCheckin')
    p.add_argument('--hold',type=float,default=180);p.add_argument('--out',type=Path,required=True)
    p.add_argument('--load-fps',type=int,default=0,help='controlled higher-priority ID080 traffic; default none')
    args=p.parse_args();args.mode=0;b=Diagnosis(args)
    try:b.main()
    finally:b.close()
