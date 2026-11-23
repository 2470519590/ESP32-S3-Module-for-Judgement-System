"""Summarize saved bench captures; receive timing is not an MCU deadline proof."""
from collections import Counter, defaultdict
import argparse
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'host'))
from xbox_uart_monitor import decode


def distribution(values):
    values=sorted(values)
    if not values:return None
    return dict(count=len(values),min=values[0],median=values[len(values)//2],
                p99=values[min(len(values)-1,int(len(values)*.99))],max=values[-1])


def analyze(folder):
    summary=json.loads((folder/'summary.json').read_text(encoding='utf-8'))
    ids=Counter();types=Counter();flags=Counter();pending={};delays=[]
    can_times=defaultdict(list);udp_times=defaultdict(list);ann=[]
    power_writes=[];power_acks=[];output_writes=[];output_acks=[];power_states=[]
    buf=bytearray();uart_ok=uart_bad=uart_missing=0;previous=None;last_t=0
    with (folder/'raw.jsonl').open(encoding='utf-8') as f:
        for line in f:
            r=json.loads(line);t=r['t'];last_t=t
            if 'can_rx' in r:
                ident=int(r['can_rx'],16);data=bytes.fromhex(r['data']);ids[r['can_rx']]+=1
                can_times[ident].append(r['hw_timestamp'])
                if ident==0x322:power_writes.append(data.hex())
                if ident==0x323:power_acks.append(data.hex())
                if ident==0x33a:output_writes.append(data.hex())
                if ident==0x33b:output_acks.append(data.hex())
                if ident==0x331 and len(data)==8:
                    state=dict(outputs=(data[0]>>2)&3,mode=data[6],configured=data[7])
                    if not power_states or any(power_states[-1][k]!=v for k,v in state.items()):
                        power_states.append(dict(t=t,**state))
                if 0x13a<=ident<=0x16a and (ident-0x13a)%16==0 and len(data)==1:
                    key=((ident-0x13a)//16+1,data[0])
                    if key in pending:delays.append((t-pending.pop(key))*1000)
            if 'can_tx' in r:
                ident=int(r['can_tx'],16);data=bytes.fromhex(r['data'])
                if 0x133<=ident<=0x163 and (ident-0x133)%16==0:
                    pending.setdefault(((ident-0x133)//16+1,data[0]),t)
            if 'udp_rx' in r:
                data=bytes.fromhex(r['udp_rx']);kind=data[3];types[f'{kind:02X}']+=1
                udp_times[kind].append(t)
                if len(data)==25 and kind==10:
                    ann.append(dict(t=t,controller=data[11:17].hex(':'),
                                    drops=int.from_bytes(data[17:21],'little'),
                                    udp_failures=int.from_bytes(data[21:25],'little')))
            if 'uart_hex' in r:
                buf.extend(bytes.fromhex(r['uart_hex']))
                while len(buf)>=14:
                    pos=buf.find(b'\xc3\x3c')
                    if pos<0:del buf[:-1];break
                    if pos:del buf[:pos]
                    if len(buf)<14:break
                    state=decode(bytes(buf[:14]))
                    if state is None:uart_bad+=1;del buf[0];continue
                    del buf[:14];uart_ok+=1;flags[str(state.flags)]+=1
                    if previous is not None:uart_missing+=(state.sequence-previous-1)&255
                    previous=state.sequence
    result=dict(duration_s=last_t,passed=sum(x['passed'] for x in summary['results']),
                checks=len(summary['results']),failures=[x for x in summary['results'] if not x['passed']],
                hit_ack_host_ms=distribution(delays),pending_hits=len(pending),
                can_ids=dict(ids),udp_types=dict(types),uart_raw_frames=uart_ok,
                uart_raw_available=bool(uart_ok),
                uart_crc_errors=uart_bad if uart_ok else None,
                uart_sequence_missing=uart_missing if uart_ok else None,uart_flags=dict(flags),
                announcements_first_last=ann[:1]+ann[-1:],
                queue_drops_delta=ann[-1]['drops']-ann[0]['drops'] if ann else None,
                udp_failure_delta=ann[-1]['udp_failures']-ann[0]['udp_failures'] if ann else None,
                power_parameter_writes=power_writes,power_parameter_acks=power_acks,
                power_unmatched_writes=sorted(set(power_writes)-set(power_acks)),
                output_writes=output_writes,output_acks=output_acks,
                output_unmatched_commands=sorted({x[:6] for x in output_writes}-{x[:6] for x in output_acks}),
                power_state_changes=power_states,
                udp_status_host_intervals_ms=distribution([(b-a)*1000 for a,b in zip(udp_times[1],udp_times[1][1:])]),
                can_poll_hardware_intervals_ms={f'{kind:03X}':distribution([((b-a)&0xffffffff)*.1 for a,b in zip(can_times[kind],can_times[kind][1:])]) for kind in (0x134,0x144,0x154,0x164,0x231,0x332)})
    (folder/'analysis.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k not in ('can_ids','udp_types','can_poll_hardware_intervals_ms')},ensure_ascii=False,indent=2))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('folder',type=Path)
    analyze(p.parse_args().folder)
