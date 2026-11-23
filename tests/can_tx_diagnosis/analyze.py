"""Compare MCU TX submissions with analyzer frames between drained snapshots."""
import argparse,json
from collections import Counter
from pathlib import Path
IDS=('300','310','330','332','334','336')
def analyze(folder):
    rows=[json.loads(x) for x in (folder/'raw.jsonl').open()]
    snapshots=[x for x in rows if 'tx_diagnosis' in x]
    first,last=snapshots[0],snapshots[-1]
    before,after=first['tx_diagnosis'],last['tx_diagnosis']
    frames=Counter(x['can_rx'] for x in rows if first['t']<x['t']<=last['t'] and 'can_rx' in x)
    queries=[]
    for i,ident in enumerate(IDS):
        delta=[b-a for a,b in zip(before['query_tx'][i],after['query_tx'][i])]
        queries.append(dict(id=ident,attempts=delta[0],accepted=delta[1],rejected=delta[2],
                            bus_frames=frames[ident],accepted_not_observed=delta[1]-frames[ident]))
    keys=['tx_failed','arb_lost','bus_errors','tx_errors_total','rx_drop_total','bus_off_total']
    keys += [k for k in ('query_retries','query_recovered','query_unanswered') if k in before]
    result=dict(duration=last['t']-first['t'],queries=queries,
                driver_delta={k:after[k]-before[k] for k in keys},
                start_pending=before['tx_pending'],end_pending=after['tx_pending'])
    (folder/'tx_analysis.json').write_text(json.dumps(result,indent=2))
    print(json.dumps(result,indent=2))
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('folder',type=Path)
    analyze(p.parse_args().folder)
