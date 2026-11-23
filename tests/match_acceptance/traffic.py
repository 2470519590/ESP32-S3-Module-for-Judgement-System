"""Summarize captured CAN load and sequential power query/reply pairing.

USB-CAN injected TX records mean adapter acceptance. RX records have analyzer
hardware timestamps; host timestamps include PC polling and batching latency.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

PAIRS={0x300:0x301,0x310:0x311,0x330:0x331,0x332:0x333,0x334:0x335,0x336:0x337}

def analyze(folder,start,end):
    rows=[json.loads(x) for x in (folder/'raw.jsonl').open(encoding='utf-8')]
    stop=rows[-1]['t'] if end is None else end
    frames=[x for x in rows if start<=x['t']<stop and ('can_rx' in x or 'can_tx' in x)]
    ids=Counter(x.get('can_rx',x.get('can_tx')) for x in frames)
    span=stop-start
    bits=sum(47+8*len(bytes.fromhex(x['data'])) for x in frames)
    pairs=[]
    for query,reply in PAIRS.items():
        pending=None;queries=received=missing=orphan=0
        delays=[]
        for x in rows:
            if 'can_rx' not in x:continue
            ident=int(x['can_rx'],16)
            if ident==query:
                if pending is not None:missing+=1
                pending=x['hw_timestamp'] if start<=x['t']<stop else None
                if pending is not None:queries+=1
            elif ident==reply:
                if pending is not None:
                    received+=1;delays.append(((x['hw_timestamp']-pending)&0xffffffff)*.1)
                    pending=None
                elif start<=x['t']<stop:orphan+=1
        delays.sort()
        pairs.append(dict(query=f'{query:03X}',reply=f'{reply:03X}',queries=queries,
                          matched_replies=received,missing_before_next_query=missing,
                          unmatched_at_capture_end=int(pending is not None),extra_replies=orphan,
                          hardware_reply_ms=dict(median=delays[len(delays)//2],max=max(delays)) if delays else None))
    result=dict(start_s=start,end_s=stop,duration_s=span,frames=len(frames),fps=len(frames)/span,
                no_stuffing_load_percent=bits/span/500000*100,
                conservative_all_dlc8_load_percent=len(frames)*135/span/500000*100,
                ids=dict(ids),power_query_pairs=pairs)
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder',type=Path);p.add_argument('--start',type=float,default=0)
    p.add_argument('--end',type=float)
    args=p.parse_args();result=analyze(args.folder,args.start,args.end)
    (args.folder/'traffic.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result,indent=2))
