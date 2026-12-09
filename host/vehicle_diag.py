"""Read-only LAN vehicle diagnosis; reuses the OTA discovery and authentication."""
import argparse
from contextlib import suppress
import json
import secrets
import socket
import sys
import time

from ota_lan import KEYS, PORT, check, discover, interfaces, sign

NEVER = 0xFFFFFFFF
QUERY_NAMES = ('探测', '故障', '状态', '底盘采样', '非底盘采样', '缓冲')
REFRESH = 1.0


class Session:
    def __init__(self, key, board):
        self.key, self.board = key, board
        self.token = secrets.token_hex(16)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.connect((board.ip, PORT))
        except OSError:
            self.sock.close()
            raise

    def request(self, action, timeout=0.8):
        request = secrets.token_hex(16)
        self.sock.send(sign(f'OTA1 DIAG {request} {self.board.serial} {action} {self.token}', self.key))
        sent = time.monotonic()
        while (left := sent + timeout - time.monotonic()) > 0:
            self.sock.settimeout(left)
            parts = check(self.sock.recv(2048), self.key)
            if parts[:4] != ['OTA1', 'DIAG', request, self.board.serial] or len(parts) != 5:
                continue
            elapsed = (time.monotonic() - sent) * 1000
            payload = parts[4]
            if not payload.startswith('{'):
                return payload, elapsed
            data = json.loads(payload)
            if data.get('v') != 1:
                raise ValueError(f"诊断格式版本不支持：{data.get('v')}")
            return data, elapsed
        raise TimeoutError('未收到诊断回复')

    def close(self):
        try:
            with suppress(OSError):
                self.request('STOP', timeout=0.3)
        finally:
            self.sock.close()


def report_age(ms):
    return '未收到' if ms == NEVER else f'{ms} ms' if ms < 1000 else f'{ms / 1000:.1f} s'


def health(data, uart_hz, uart_errors, delta=None):
    """Return actionable failures; the three-second check uses deltas, not history."""
    ready, state, flags, silent, *_ = data['can']
    issues = []
    if silent:
        issues.append('CAN 维护静默中')
    if not ready or state != 1 or flags:
        issues.append('主控 CAN 未正常运行')
    arm = [row for row in data['arm'] if row[1] and row[3] <= 1000]
    if delta is not None:
        old_counts = {row[2]: row[4] for row in delta['arm']}
        arm = [row for row in arm if row[4] > old_counts.get(row[2], 0)]
    count = len({row[2] for row in arm})
    if count < data['need']:
        issues.append(f"装甲板状态回包 {count}/{data['need']}")
    if any(row[5] or row[6] or row[7] for row in arm):
        issues.append('装甲板报告故障')
    gun = data['gun']
    if gun[0] > 1000 or (delta is not None and gun[1] <= delta['gun'][1]):
        issues.append('未收到枪管状态 0x232')
    elif gun[2] or gun[3]:
        issues.append('枪管报告故障')
    missing = [name for i, (name, (age, count)) in enumerate(zip(QUERY_NAMES, data['p']))
               if age > (2000 if i < 3 else 1000) or (delta is not None and count <= delta['p'][i][1])]
    if missing:
        issues.append('电管缺回包：' + '、'.join(missing))
    if data['p'][2][0] <= 2000 and (data['power'][1] or data['power'][0] & 3 != 1):
        issues.append('电管报告故障')
    connected, _, age = data['ble']
    if not connected:
        issues.append('蓝牙手柄未连接')
    elif age > 100:
        issues.append('蓝牙已连，手柄输入没有及时刷新')
    if uart_hz is None or uart_hz <= 0:
        issues.append('未观察到 UART0 控制帧发送')
    if uart_errors:
        issues.append(f'UART0 本次写入失败 {uart_errors} 帧')
    return issues


def rate(start, end):
    elapsed = (end['up'] - start['up']) / 1000 if start else 0
    if elapsed <= 0:
        return None
    return (end['uart'][1] - start['uart'][1]) / elapsed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(dest='op')
    cmd.add_parser('list')
    probe = cmd.add_parser('check', help='run a read-only three-second check for one serial')
    probe.add_argument('serial')
    args = parser.parse_args(argv)
    key = (KEYS / 'control.key').read_bytes()
    if len(key) != 32:
        raise ValueError('control.key 长度错误')
    if args.op is None:
        from vehicle_diag_ui import run
        return run(key)
    boards = discover(key, interfaces(), keep_conflicts=True)
    if args.op == 'list':
        for board in boards:
            print(board.label())
        return 0
    matches = [board for board in boards if board.serial == args.serial.lower()]
    if len(matches) != 1:
        raise ValueError('目标未发现，或有重复序列号')
    session = Session(key, matches[0])
    try:
        first, _ = session.request('START')
        if not isinstance(first, dict):
            raise ValueError(f'无法开始诊断：{first}')
        now = first
        for _ in range(3):
            time.sleep(REFRESH)
            now, rtt = session.request('READ')
            if not isinstance(now, dict):
                raise ValueError(f'诊断会话结束：{now}')
        issues = health(now, rate(first, now), now['uart'][2] - first['uart'][2], first)
        print(json.dumps({'serial': matches[0].serial, 'rtt_ms': round(rtt, 1), 'issues': issues,
                          'snapshot': now}, ensure_ascii=False))
        return 1 if issues else 0
    finally:
        session.close()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, ImportError) as exc:
        sys.exit(f'整车诊断：{exc}')
