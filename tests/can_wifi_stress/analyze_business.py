"""Summarize business.py evidence and plot measured 1-second host windows."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'host'))
from xbox_uart_monitor import decode


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('capture',type=Path)
    p.add_argument('--out',required=True,type=Path)
    args=p.parse_args()
    records=[]
    for l in (args.capture/'raw.jsonl').open(encoding='utf-8'):
        records.append(json.loads(l))
    begin=next(r['t'] for r in records if r.get('business_start'))
    end=next(r['t'] for r in records if r.get('business_end'))
    counts=Counter(); flags=Counter(); bins=defaultdict(Counter); announcements=[]
    health=Counter(); ack_results=Counter(); buf=bytearray(); previous=None
    invalid_intervals=[]; invalid_start=None; last_uart_time=begin
    raw_uart=bytearray(); ack_latencies=[]; pending={}; last_sequence={}
    udp_bytes=0; ctrl_changes=0; previous_controls=None; udp_all=Counter()
    for r in records:
        t=r['t']; active=begin<=t<end; sec=int(t-begin)
        if 'uart_hex'in r:
            data=bytes.fromhex(r['uart_hex']);raw_uart.extend(data);buf.extend(data)
            while len(buf)>=14:
                pos=buf.find(b'\xc3\x3c')
                if pos<0:del buf[:-1];break
                if pos:del buf[:pos]
                if len(buf)<14:break
                packet=bytes(buf[:14]);s=decode(packet)
                if s is None:
                    if active:counts['uart_crc_errors']+=1
                    del buf[0];continue
                del buf[:14]
                if active:
                    counts['uart_frames']+=1;flags[str(s.flags)]+=1;bins[sec]['uart']+=1
                    if previous is not None:counts['uart_sequence_missing']+=(s.sequence-previous-1)&255
                    if s.flags!=3 and invalid_start is None:invalid_start=t
                    elif s.flags==3 and invalid_start is not None:
                        invalid_intervals.append([invalid_start-begin,t-begin]);invalid_start=None
                    last_uart_time=t
                    controls=packet[4:13]
                    if previous_controls is not None and controls!=previous_controls:ctrl_changes+=1
                    previous_controls=controls
                previous=s.sequence
        if 'can_tx'in r:
            f=r['can_tx'];ident=f['id'];data=bytes.fromhex(f['data'])
            if 0x133<=ident<=0x163 and (ident-0x133)%16==0:
                node=(ident-0x133)//16+1;key=(node,data[0])
                if last_sequence.get(node)!=data[0]:pending[key]=t;last_sequence[node]=data[0]
            if active:counts['can_host_tx_frames']+=1;bins[sec]['can_tx']+=1
        if 'can_rx'in r:
            f=r['can_rx'];ident=f['id'];data=bytes.fromhex(f['data'])
            if 0x13a<=ident<=0x16a and (ident-0x13a)%16==0 and len(data)==1:
                key=((ident-0x13a)//16+1,data[0])
                if key in pending:
                    elapsed=(t-pending.pop(key))*1000
                    if active:ack_latencies.append(elapsed)
            if active:counts['can_esp_rx_frames']+=1;bins[sec]['can_rx']+=1
        if 'udp_peer'in r:
            data=bytes.fromhex(r['data'])
            udp_all[f'{data[3]:02X}']+=1
            if len(data)==25 and data[3]==10:
                _,_,_,robot,device,controller,drops,errors=struct.unpack('<HBBB6s6sII',data)
                announcements.append({'t':t-begin,'drops':drops,'send_failures':errors,'controller':controller.hex(':')})
            if active:
                counts[f'udp_type_{data[3]:02X}']+=1;bins[sec]['udp']+=1;udp_bytes+=len(data)
                if data[3]==12 and len(data)==6:health[f'{data[5]:02X}']+=1
                if data[3]==240 and len(data)==10:
                    ack_results[f'{data[4]:02X}:{data[9]}']+=1
    if invalid_start is not None:invalid_intervals.append([invalid_start-begin,last_uart_time-begin])
    ack_latencies.sort()
    def pct(q):
        return ack_latencies[min(len(ack_latencies)-1,int(q*len(ack_latencies)))] if ack_latencies else None
    info={'business_begin_s':begin,'business_end_s':end,'duration_s':end-begin,
          'counts':dict(counts),'uart_flags':dict(flags),'uart_invalid_intervals_s':invalid_intervals,
          'control_value_changes':ctrl_changes,'rom_boot_markers_entire_capture':raw_uart.count(b'ESP-ROM'),
          'health_masks':dict(health),'command_ack_results_type_result':dict(ack_results),
          'udp_types_entire_capture_including_drain':dict(udp_all),
          'hit_ack_host_latency_ms':{'count':len(ack_latencies),'p50':pct(.5),'p95':pct(.95),'p99':pct(.99),'max':ack_latencies[-1] if ack_latencies else None},
          'udp_payload_average_kbit_s':udp_bytes*8/(end-begin)/1000,
          'announcements':announcements,'per_second':{str(k):dict(v) for k,v in bins.items() if 0<=k<300}}
    args.out.mkdir(parents=True,exist_ok=True)
    (args.out/'业务5分钟统计.json').write_text(json.dumps(info,ensure_ascii=False,indent=2),encoding='utf-8')
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    t=sorted(k for k in bins if 0<=k<300)
    fig,ax=plt.subplots(3,1,figsize=(10,7),sharex=True)
    ax[0].plot(t,[bins[k]['can_rx'] for k in t],label='ESP -> host')
    ax[0].plot(t,[bins[k]['can_tx'] for k in t],label='Emulated slaves -> ESP')
    ax[0].set_ylabel('CAN frames/s');ax[0].legend()
    ax[1].plot(t,[bins[k]['udp'] for k in t],label='Server UDP received');ax[1].set_ylabel('UDP packets/s');ax[1].legend()
    ax[2].plot(t,[bins[k]['uart'] for k in t],label='UART valid output');ax[2].set_ylabel('UART frames/s');ax[2].set_xlabel('Business elapsed (s)')
    for a,b in invalid_intervals:ax[2].axvspan(a,b,color='orange',alpha=.25)
    ax[2].legend()
    for a in ax:a.grid(alpha=.3)
    fig.suptitle('5-minute business load: real ESP + BLE; six CAN slave emulators\nOrange: BLE/HID flags not both valid; host windows are not MCU task timing')
    fig.tight_layout();fig.savefig(args.out/'业务5分钟时序.png',dpi=150)
    print(json.dumps({k:v for k,v in info.items() if k not in ('announcements','per_second')},ensure_ascii=False,indent=2))


if __name__=='__main__':main()
