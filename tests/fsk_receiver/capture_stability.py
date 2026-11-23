"""Capture a bounded real-board run without resetting either board."""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import time
import serial


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', required=True)
    parser.add_argument('--seconds', type=float, default=600)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--sender-bin', type=Path)
    parser.add_argument('--clock', default='HSE')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    root = Path(__file__).resolve().parents[3]
    sources = [Path(__file__), *Path(__file__).parent.glob('main/*.[ch]'),
               args.sender_bin.resolve() if args.sender_bin else root / 'L431PM/build/fsk_bench/L431_FSK_BENCH.bin',
               Path(__file__).parent / 'build/fsk_receiver_bench.bin',
               root / 'L431PM/Bsp/bsp_power_link.c', root / 'L431PM/Bsp/power_fsk.c',
               root / 'L431PM/tests/fsk_bench/bench_main.c', root / 'L431PM/Core/Src/main.c']
    if args.clock == 'HSI16':
        sources.append(root / 'L431PM/tests/fsk_bench/clock_hsi.c')
    manifest = {'started': dt.datetime.now().astimezone().isoformat(), 'clock': args.clock,
                'port': args.port, 'requested_seconds': args.seconds,
                'files': {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in sources}}
    (args.output / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    uart = serial.Serial()
    uart.port = args.port
    uart.baudrate = 115200
    uart.timeout = 0.5
    uart.dtr = uart.rts = False
    uart.open()
    first_time = None
    end_after_hist = False
    host_start = time.monotonic()
    count = 0
    try:
        with (args.output / 'receiver.log').open('w', encoding='utf-8') as log:
            while True:
                line = uart.readline().decode(errors='replace').strip()
                if not line:
                    if time.monotonic() - host_start > args.seconds + 45:
                        raise RuntimeError('Capture timed out before the requested device-time interval')
                    continue
                log.write(line + '\n')
                log.flush()
                if line.startswith('FSK '):
                    stamp = int(re.search(r'time_us=(\d+)', line)[1])
                    if first_time is None:
                        first_time = stamp
                    count += 1
                    elapsed = (stamp - first_time) / 1e6
                    if count == 1 or count % 30 == 0:
                        print(f'elapsed={elapsed:.2f}s samples={count} {line}', flush=True)
                    if elapsed >= args.seconds - 0.001:
                        end_after_hist = True
                elif end_after_hist and line.startswith('DATA '):
                    break
    finally:
        uart.close()
        manifest['finished'] = dt.datetime.now().astimezone().isoformat()
        manifest['samples'] = count
        manifest['host_seconds'] = time.monotonic() - host_start
        (args.output / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print('capture complete', args.output, flush=True)


if __name__ == '__main__':
    main()
