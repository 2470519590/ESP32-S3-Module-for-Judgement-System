"""Read GPIO44 FSK measurements from an OTA bench image over Wi-Fi."""
import argparse
from ipaddress import IPv4Address
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'host'))
from ota_lan import KEYS, discover, interfaces
from vehicle_diag import Session


def summarize(first, last):
    duration = (last['ms'] - first['ms']) / 1000
    if duration <= 0 or last['edges'] < first['edges']:
        raise ValueError('采样未推进，或设备在采样期间重启')
    delta = {k: last[k] - first[k] for k in (
        'edges', 'frames', 'outside', 'ring', 'missing', 'dups', 'crc8', 'crc16',
        'format', 'framing', 'bad')}
    for k in ('pulses', 'restarts'):
        if k in last:
            delta[k] = last[k] - first[k]
    counts = [b - a for a, b in zip(first['hist'], last['hist'])]
    base, hz = last['base'], last['hz']
    tones = []
    for bit in (0, 1):
        values = [(base + i, n) for i, n in enumerate(counts) if n > 0 and
                  int((base + i) * 30000 < hz) == bit]
        total = sum(n for _, n in values)
        if total:
            # Report period bins including intermediate periods at tone transitions.
            peak = max(values, key=lambda pair: pair[1])[0]
            tones.append({'bit': bit, 'count': total, 'peak_hz': round(hz / peak, 2),
                          'mean_hz': round(hz * total / sum(p * n for p, n in values), 2),
                          'hist': values})
    return dict(seconds=duration, capture_hz=hz, edges_per_s=round(delta['edges']/duration, 2),
                commands=[b-a for a,b in zip(first['cmd'], last['cmd'])], tones=tones, **delta)


def capture(key, board, seconds, on_progress, *, require_dma=False):
    s = Session(key, board)
    samples = []
    read_timeouts = 0
    try:
        d, _ = s.request('START')
        if not isinstance(d, dict):
            raise ValueError('ESP32 的诊断已被占用，请关闭另一个测试或诊断窗口' if d == 'BUSY'
                             else f'无法开始采样：{d}')
        first = d['fsk']
        if require_dma and 'restarts' not in first:
            raise ValueError('这块 ESP32 运行的是旧测频镜像，请先 OTA 烧入 RMT DMA 测试版')
        if not first['ms']:
            time.sleep(1.1)
            first = s.request('READ')[0]['fsk']
        samples.append(first)
        on_progress(0.0, 0, 0)
        while samples[-1]['ms'] - first['ms'] < seconds * 1000:
            time.sleep(1)
            for attempt in range(4):
                try:
                    d, _ = s.request('READ', timeout=1.2)
                    if d == 'IDLE':
                        d, _ = s.request('START', timeout=1.2)
                    break
                except TimeoutError:
                    read_timeouts += 1
                    if attempt == 3:
                        raise
            if not isinstance(d, dict):
                raise ValueError(f'无法继续采样：{d}')
            current = d['fsk']
            if current['ms'] < samples[-1]['ms']:
                raise ValueError('设备在采样期间重启')
            if current['ms'] != samples[-1]['ms']:
                samples.append(current)
                on_progress((current['ms'] - first['ms']) / 1000,
                            current['edges'] - first['edges'], current['frames'] - first['frames'])
        report = summarize(first, samples[-1])
        report['read_timeouts'] = read_timeouts
        return report, samples
    finally:
        s.close()


def progress_bar(seconds):
    def show(elapsed, edges, frames):
        fraction = min(1.0, elapsed / seconds)
        ticks = int(24 * fraction)
        row = (f"[{'#' * ticks}{'-' * (24 - ticks)}] {int(100 * fraction):3d}%  "
               f"{min(elapsed, seconds):4.1f}/{seconds} s  |  {edges:,} 边沿  {frames:,} 有效帧")
        print('\r' + row.ljust(76), end='', flush=True)
    return show


def show_result(report):
    seconds = report['seconds']
    issues = []
    observations = []
    capture_issues = []
    if not report['edges']:
        issues.append('未收到 PC0 边沿：检查电管是否上电、PC0 是否接到 GPIO44，以及两板是否共地')
    elif not report['frames']:
        issues.append('有波形，但未收到有效业务帧')
    else:
        for i, (count, expected) in enumerate(zip(report['commands'], (1, 10, 10, 10)), 1):
            rate = count / seconds
            if abs(rate - expected) > expected * 0.1:
                issues.append(f'命令 0x{i:02X} 帧率 {rate:.2f} Hz，标称 {expected} Hz')
    expected_frames = 31 * seconds
    # A bench screen allows isolated errors; an exact zero-error run is still visible.
    frame_budget = max(1, int(expected_frames * 0.005))
    for key, label in (
        ('missing', '序号缺口'), ('dups', '重复帧'), ('crc8', 'CRC8 错误'), ('crc16', 'CRC16 错误'),
        ('format', '格式错误'), ('framing', '停止位错误'), ('bad', '解调异常周期'),
    ):
        count = report.get(key, 0)
        if count > frame_budget:
            issues.append(f'{label}：{count}（本轮筛查上限 {frame_budget}）')
        elif count:
            observations.append(f'{label}：{count}')
    if report.get('outside'):
        observations.append(f"超出统计范围的周期：{report['outside']}")
    for key, label in (('ring', 'DMA 软件缓冲丢弃'), ('restarts', 'RMT 接收重启')):
        if report.get(key):
            capture_issues.append(f"{label}：{report[key]}")
    if capture_issues and report['frames']:
        print('采集有中断，建议重测')
    elif issues:
        print('测试不通过')
    else:
        print('测试通过（有少量异常）' if observations else '测试通过')
    if report['tones']:
        tones = ' / '.join(f"{tone['mean_hz']:,.2f}" for tone in report['tones'])
        print(f'  载波估计：{tones} Hz')
    print(f"  实测 {seconds:.2f} s，有效帧 {report['frames']:,}（{report['frames'] / seconds:.2f} 帧/秒，标称 31）")
    for issue in issues + capture_issues:
        print(f'  - {issue}')
    if observations:
        print('  记录：' + '；'.join(observations))
    if report.get('read_timeouts'):
        print(f"  Wi-Fi 诊断超时 {report['read_timeouts']} 次，已续读累计计数")


def select_board(key, addr):
    adapters = interfaces()
    boards = discover(key, adapters, timeout=2, direct=addr)
    eligible = [b for b in boards if b.variant == 'fsk-bench/usb']
    if not eligible:
        if boards:
            raise ValueError('发现 ESP32，但它未运行 fsk-bench/usb；请先 OTA 烧入模拟信道测试镜像')
        if addr:
            raise ValueError(f'{addr} 未回应；请核对 ESP32 与电脑的 Wi-Fi 和设备 IP')
        ip = input('未自动发现测频板。输入 ESP32 的 IPv4 直接查找，或回车返回 > ').strip()
        return select_board(key, str(IPv4Address(ip))) if ip else None
    if len(eligible) == 1:
        return eligible[0]
    for index, board in enumerate(eligible, 1):
        print(f'  [{index}] {board.label()}')
    while True:
        choice = input('选择 ESP32（Q 返回）> ').strip().lower()
        if choice == 'q':
            return None
        selected = next((b for i, b in enumerate(eligible, 1) if choice == str(i)), None)
        if selected:
            return selected
        print('请输入列表中的编号。')


def run_menu(key, addr):
    print('\n=== L431 电管模拟信道测试 ===')
    print('1. ESP32 和电脑连到同一个可互访的 Wi-Fi；ESP32 须已刷 RMT DMA 测试版。')
    print('2. 电管上电，PC0 接 ESP32 手柄口 RX（GPIO44），两板 GND 共地。')
    print('3. 拔掉手柄接线，保持 PC0 信号线接好后开始。')
    configured_addr = addr
    round_no = 1
    while True:
        choice = input(f'\n【等待开始第 {round_no} 轮】回车/1：30 秒  2：60 秒  Q：退出 > ').strip().lower()
        if choice == 'q':
            return 0
        if choice not in ('', '1', '2'):
            print('请选择 1、2 或 Q。')
            continue
        seconds = 60 if choice == '2' else 30
        print(f'第 {round_no} 轮：正在查找测频 ESP32…', flush=True)
        try:
            board = select_board(key, addr)
            if board is None:
                continue
            addr = board.ip
            print(f'ESP32：{board.label()}')
            try:
                report, _ = capture(key, board, seconds, progress_bar(seconds), require_dma=True)
            finally:
                print()
            print(f'第 {round_no} 轮：', end='')
            show_result(report)
            round_no += 1
        except (OSError, ValueError, KeyError) as exc:
            print(f'第 {round_no} 轮未完成：{exc or type(exc).__name__}')
            addr = configured_addr


def main():
    p = argparse.ArgumentParser(description='L431 模拟信道无线测试')
    p.add_argument('serial', nargs='?', help='指定序列号时直接采样，输出 JSON')
    p.add_argument('--ip', type=IPv4Address, help='已知 ESP32 IP 时直接查找')
    p.add_argument('--seconds', type=int, default=60)
    p.add_argument('--save', type=Path)
    args = p.parse_args()
    key = (KEYS / 'control.key').read_bytes()
    addr = str(args.ip) if args.ip else None
    if args.serial is None:
        return run_menu(key, addr)
    if args.seconds <= 0:
        p.error('--seconds 必须为正数')
    board = next((b for b in discover(key, interfaces(), timeout=2, direct=addr)
                  if b.serial == args.serial.lower() and b.variant == 'fsk-bench/usb'), None)
    if board is None:
        raise ValueError('指定的测频板未上线')
    print(f'{board.serial} · {board.ip} · GPIO44 · 采样 {args.seconds} 秒', flush=True)
    def status(elapsed, edges, frames):
        if elapsed >= 1 and (int(elapsed) == 3 or int(elapsed) % 10 == 0):
            print(f'{elapsed:.1f}s：{edges} 边沿，{frames} 有效帧', flush=True)
    report, samples = capture(key, board, args.seconds, status)
    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(json.dumps({'serial': board.serial, 'elf': board.elf,
                                         'report': report, 'samples': samples}, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except EOFError:
        sys.exit(0)
    except KeyboardInterrupt:
        print('\n已停止测试。')
        sys.exit(0)
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f'模拟信道测试：{exc or type(exc).__name__}')
