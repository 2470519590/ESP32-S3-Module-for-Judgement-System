"""Generate test-only button substitution and LED observation in an ignored copy."""
from pathlib import Path
import runpy
ROOT = Path(__file__).resolve().parents[2]
runpy.run_path(str(ROOT / 'tests/can_tx_diagnosis/prepare.py'))
DEST = ROOT / 'build/stress_sources/main'

def replace(path, old, new):
    text = path.read_text(encoding='utf-8')
    if text.count(old) != 1:
        raise RuntimeError(f'anchor changed: {path}: {old}')
    path.write_text(text.replace(old, new), encoding='utf-8')

replace(DEST/'main.c', '#include "stress.h"',
        '#include "stress.h"\nextern int selftest_bench_button(int actual);')
replace(DEST/'main.c', 'gpio_get_level(BOARD_BUTTON_GPIO)==BOARD_BUTTON_ACTIVE_LEVEL',
        'selftest_bench_button(gpio_get_level(BOARD_BUTTON_GPIO)==BOARD_BUTTON_ACTIVE_LEVEL)')
with (DEST/'main.c').open('a', encoding='utf-8') as f:
    f.write('''
size_t selftest_bench_json(char *text, size_t size) {
    uint8_t rgb[3];
    xSemaphoreTake(s_status_rgb_mutex,portMAX_DELAY);
    memcpy(rgb,s_status_rgb_data,3);
    xSemaphoreGive(s_status_rgb_mutex);
    return snprintf(text,size,"\\\"selftest\\\":[%u,%u,%u,%u,%u,%lu,%u],\\\"rgb\\\":[%u,%u,%u],",
        s_comm_test_active,s_comm_test_flash,s_comm_test_result,s_comm_test_seen,
        s_comm_test_missing,(unsigned long)s_comm_test_runs,RefereeMatch_IsPaused(),rgb[0],rgb[1],rgb[2]);
}
''')
replace(DEST/'stress.c', 'static stats_t s;', '''static stats_t s;
static volatile int button_override=-1;
int selftest_bench_button(int actual) { return button_override<0 ? actual : button_override; }
''')
replace(DEST/'stress.c', '    pos+=tx_diagnosis_json(text+pos,sizeof(text)-pos);',
        '    extern size_t selftest_bench_json(char*,size_t);\n    pos+=selftest_bench_json(text+pos,sizeof(text)-pos);\n    pos+=tx_diagnosis_json(text+pos,sizeof(text)-pos);')
replace(DEST/'stress.c', '        if(sscanf(text,"RUN %u %u %u",&run,&fps,&bps)==3) {',
        '        int level;\n        if(sscanf(text,"BUTTON %d",&level)==1) {button_override=level;}\n        else if(sscanf(text,"RUN %u %u %u",&run,&fps,&bps)==3) {')
print('Self-test instrumentation: test-only BUTTON -1/0/1 on UDP5010; formal sources untouched')
