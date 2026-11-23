"""Generate an isolated image with per-ID TX submission counters; rates unchanged."""
from pathlib import Path
import runpy
ROOT=Path(__file__).resolve().parents[2]
runpy.run_path(str(ROOT/'tests/can_wifi_stress/prepare.py'))
DEST=ROOT/'build/stress_sources/main'
def replace(path,old,new):
    text=path.read_text(encoding='utf-8')
    if text.count(old)!=1:raise RuntimeError(f'anchor changed: {path}: {old}')
    path.write_text(text.replace(old,new),encoding='utf-8')

transport=DEST/'referee/can_transport.c'
replace(transport,'BSP_CanDiagnostics_t bsp_can_diagnostics;','''BSP_CanDiagnostics_t bsp_can_diagnostics;
static uint32_t query_attempt[6], query_accepted[6], query_rejected[6];
static unsigned query_index(uint16_t id) {
    switch(id) { case 0x300:return 0;case 0x310:return 1;case 0x330:return 2;
    case 0x332:return 3;case 0x334:return 4;case 0x336:return 5;default:return 6; }
}
''')
replace(transport,'    twai_status_info_t status;\n    if (!bsp_can_diagnostics.ready) return 0;','''    unsigned qi=query_index(id);
    if(qi<6)query_attempt[qi]++;
    twai_status_info_t status;
    if (!bsp_can_diagnostics.ready) { if(qi<6)query_rejected[qi]++; return 0; }''')
replace(transport,'        bsp_can_diagnostics.tx_error_count++; return 0;','        if(qi<6)query_rejected[qi]++;\n        bsp_can_diagnostics.tx_error_count++; return 0;')
replace(transport,'    if (err != ESP_OK) { bsp_can_diagnostics.tx_error_count++; return 0; }','    if (err != ESP_OK) { if(qi<6)query_rejected[qi]++; bsp_can_diagnostics.tx_error_count++; return 0; }\n    if(qi<6)query_accepted[qi]++;')
with transport.open('a',encoding='utf-8') as f:f.write('''
#include <stdio.h>
#include "power_client.h"
size_t tx_diagnosis_json(char *text,size_t size) {
    twai_status_info_t s={0};twai_get_status_info_v2(node,&s);
    size_t n=snprintf(text,size,"\\\"tx_failed\\\":%lu,\\\"arb_lost\\\":%lu,\\\"bus_errors\\\":%lu,\\\"tx_pending\\\":%lu,\\\"query_tx\\\":[",
      (unsigned long)s.tx_failed_count,(unsigned long)s.arb_lost_count,
      (unsigned long)s.bus_error_count,(unsigned long)s.msgs_to_tx);
    for(unsigned i=0;i<6;i++)n+=snprintf(text+n,size-n,"%s[%lu,%lu,%lu]",i?",":"",
      (unsigned long)query_attempt[i],(unsigned long)query_accepted[i],(unsigned long)query_rejected[i]);
    n+=snprintf(text+n,size-n,"],");
    n+=snprintf(text+n,size-n,"\\\"query_retries\\\":%lu,\\\"query_recovered\\\":%lu,\\\"query_unanswered\\\":%lu,",
      (unsigned long)power_client.query_retries,(unsigned long)power_client.query_recovered,(unsigned long)power_client.query_unanswered);
    return n;
}
''')
replace(DEST/'stress.c','    char text[4096]; size_t pos=0;','    extern size_t tx_diagnosis_json(char*,size_t);\n    char text[4096]; size_t pos=0;')
replace(DEST/'stress.c','    VALUE(run); VALUE(can_fps);','    pos+=tx_diagnosis_json(text+pos,sizeof(text)-pos);\n    VALUE(run); VALUE(can_fps);')
print('TX diagnosis generated; query order: 300,310,330,332,334,336')
