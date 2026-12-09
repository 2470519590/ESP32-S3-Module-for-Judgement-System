"""ESP32 与真实 L431 电管的 CAN 台架测试；分析仪模拟两块装甲板和枪管。"""

import argparse
from binascii import crc_hqx
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
import random
import secrets
import struct
import sys
import time


DURATIONS = (30, 60, 180, 300)
VERSION_QUERY, VERSION_REPLY = 0x4E0, 0x4E1
SERIAL_QUERY, SERIAL_REPLY = 0x4E2, 0x4E3
IDENTITY_QUERY, IDENTITY_REPLY = 0x4E4, 0x4E5
POWER_POLLS = {
    0x300: ("电管探测", 1), 0x310: ("电管故障", 1), 0x330: ("电管状态", 1),
    0x332: ("底盘电压/电流/功率", 10), 0x334: ("非底盘电压/电流/功率", 10),
    0x336: ("底盘缓冲能量", 10),
}


def armor_base(node):
    return 0x130 + 0x10 * (node - 1)


def uid_signature(uid):
    token = 2166136261
    for byte in uid:
        token = ((token ^ byte) * 16777619) & 0xFFFFFFFF
    return (token & 0xFFFFFF).to_bytes(3, "little") + struct.pack("<H", crc_hqx(uid, 0xFFFF))


def identity_digest(challenge, serial, version):
    crc = 0
    for byte in challenge + bytes.fromhex(serial) + version:
        crc ^= byte << 56
        for _ in range(8):
            crc = ((crc << 1) & 0xFFFFFFFFFFFFFFFF) ^ (0x42F0E1EBA9EA3693 if crc >> 63 else 0)
    return crc.to_bytes(8, "big")


def identity_issues(identity, expected_version, expected_serial):
    serials, versions = identity["serials"], identity["versions"]
    if len(serials) != 1:
        return ["有线 CAN 同一条总线只允许一台 ESP32 参加本测试" if serials else "未收到有效的 ESP32 哈希序列号"]
    serial = next(iter(serials))
    issues = []
    if expected_serial and serial != expected_serial:
        issues.append(f"板号不匹配，预期 {expected_serial}")
    if not versions:
        return issues + ["未收到固件版本"]
    expected = expected_version.encode("ascii").ljust(8, b"\0")
    if versions != {expected}:
        readable = ", ".join(v.rstrip(b"\0").decode("ascii", errors="replace") for v in sorted(versions))
        return issues + [f"固件版本：预期 {expected_version}，实读 {readable}"]
    valid = {identity_digest(challenge, serial, expected) for challenge in identity["challenges"]}
    proofs = identity["proofs"]
    if not proofs:
        issues.append("未收到 CAN 联合身份回复（0x4E5），请确认已更新 ESP32 固件")
    elif not proofs <= valid:
        issues.append("CAN 联合身份不匹配：有回复不属于本轮板号与版本组合")
    return issues


class Slaves:
    def __init__(self):
        self.uids = {uid_signature(uid): uid for uid in (b"CAN-ARMOR-01", b"CAN-ARMOR-02")}
        self.nodes = {}
        self.assigned = {}
        self.session = None
        self.shots = 0
        self.hit_sequence = Counter()
        self.pending_hits = set()
        self.acked_hits = Counter()

    def shot_data(self):
        return struct.pack("<IHBB", self.shots, 100 if self.shots else 0xFFFF, 0, 0)

    def hit(self, node):
        seq = self.hit_sequence[node] & 0xFF
        self.hit_sequence[node] += 1
        self.pending_hits.add((node, seq))
        return armor_base(node) + 3, struct.pack("<BBBH", seq, 0xFF, 100, 1000) + b"\x20\x4e\x00"

    def on_frame(self, ident, data):
        if ident == 0x120 and len(data) == 1:
            self.session = data[0]
            self.nodes.clear()
            return [(0x121, data + bytes([part]) + uid[part * 3:part * 3 + 3] + sig[:3])
                    for sig, uid in self.uids.items() for part in range(4)]
        if ident == 0x122 and len(data) == 8:
            session, node = data[:2]
            sig = data[2:7]
            if session == self.session and 1 <= node <= 4 and sig in self.uids and data[7] == 0:
                first_assignment = sig not in self.assigned.values()
                self.nodes[node] = sig
                self.assigned[node] = sig
                replies = [(0x123, data[:7] + b"\xA5")]
                if first_assignment:
                    replies.append((armor_base(node) + 2, b""))
                return replies
        if 0x130 <= ident < 0x170:
            slot, offset = divmod(ident - 0x130, 16)
            if slot + 1 in self.nodes:
                if offset == 4:
                    return [(ident + 1, b"\x01" + bytes(7))]
                if offset == 6 and len(data) == 8:
                    return [(ident + 1, data)]
                if offset == 8 and not data:
                    return [(ident + 1, bytes([slot + 1]) + self.nodes[slot + 1] + bytes(2))]
                if offset == 10 and len(data) == 1 and (slot + 1, data[0]) in self.pending_hits:
                    self.pending_hits.remove((slot + 1, data[0]))
                    self.acked_hits[slot + 1] += 1
        if ident == 0x231:
            return [(0x232, self.shot_data())]
        if ident == 0x233 and len(data) == 8:
            return [(0x234, data)]
        return []


def choose_duration(round_no):
    print(f"\n【等待开始第 {round_no} 轮】")
    print("测试时长：[1] 30 秒（默认）  [2] 60 秒  [3] 3 分钟  [4] 5 分钟  [Q] 退出")
    choices = dict(zip("1234", DURATIONS))
    while True:
        choice = input("请选择（直接回车选 30 秒）：").strip().lower() or "1"
        if choice == "q":
            return None
        if choice in choices:
            return choices[choice]
        print("请输入 1、2、3、4 或 Q。")


def run_bench(can, channel, frame_type, duration, identity):
    slaves = Slaves()
    rng = random.Random(431)
    rx, tx = Counter(), Counter()
    poll_times = defaultdict(list)
    rejected = 0
    version = serial = None
    identity_shown = False
    start = time.monotonic()
    next_progress = 0
    next_shot = rng.uniform(4, 7)
    hit_interval_scale = min(duration, 60) / 60
    next_hit = rng.uniform(8, 11) * hit_interval_scale
    hit_index = 0
    pending = [(0x212, b"")]
    next_identity_query = 0.0
    while (elapsed := time.monotonic() - start) < duration:
        for frame in can.receive(channel, max_frames=256):
            if frame.extended or frame.remote:
                continue
            if len(frame.data) == 8:
                if frame.id == VERSION_REPLY:
                    version = frame.data.rstrip(b"\0").decode("ascii", errors="replace")
                    identity["versions"].add(bytes(frame.data))
                elif frame.id == SERIAL_REPLY:
                    serial = frame.data.hex().upper()
                    if serial != "0000000000000000":
                        identity["serials"].add(serial)
                elif frame.id == IDENTITY_REPLY:
                    identity["proofs"].add(bytes(frame.data))
            rx[frame.id] += 1
            poll_times[frame.id].append((elapsed, frame.timestamp if frame.time_flag else None))
            pending.extend(slaves.on_frame(frame.id, frame.data))

        if elapsed >= next_identity_query:
            pending.extend(((VERSION_QUERY, b""), (SERIAL_QUERY, b""), (IDENTITY_QUERY, secrets.token_bytes(8))))
            next_identity_query = elapsed + 2.0

        if elapsed >= next_shot and rx[0x231]:
            slaves.shots += 1
            pending.append((0x230, slaves.shot_data()))
            next_shot = elapsed + rng.uniform(5, 9)
        if elapsed >= next_hit and slaves.nodes and hit_index < 4:
            nodes = sorted(slaves.nodes)
            pending.append(slaves.hit(nodes[hit_index % len(nodes)]))
            hit_index += 1
            next_hit = elapsed + rng.uniform(8, 11) * hit_interval_scale

        if pending:
            accepted = can.transmit(channel, [frame_type(id=ident, data=data) for ident, data in pending])
            rejected += len(pending) - accepted
            tx.update(ident for ident, _ in pending[:accepted])
            identity["challenges"].update(payload for ident, payload in pending[:accepted] if ident == IDENTITY_QUERY)
            pending.clear()

        if not identity_shown and version and serial:
            print_identity(version, serial)
            identity_shown = True
        if elapsed >= next_progress:
            progress(elapsed, duration, len(slaves.nodes), rx, tx)
            next_progress = int(elapsed) + 1
        time.sleep(0.001)
    progress(duration, duration, len(slaves.nodes), rx, tx)
    print()
    if not identity_shown:
        print_identity(version, serial)
    return slaves, rx, tx, poll_times, rejected


def print_identity(version, serial):
    print(f"\nESP32 固件版本：{version or '未收到'}；哈希序列号：{serial or '未收到'}", flush=True)


def progress(elapsed, duration, nodes, rx, tx):
    filled = int(30 * elapsed / duration)
    bar = "#" * filled + "-" * (30 - filled)
    print(f"\r[{bar}] {int(elapsed):3d}/{duration}s  已编号装甲板 {nodes}/2  "
          f"RX {sum(rx.values()):5}  TX {sum(tx.values()):5}  电管状态 {rx[0x331]:3}", end="", flush=True)


def show_result(slaves, rx, tx, poll_times, rejected, duration, identity, expected_version, expected_serial=None):
    rows = [("枪管状态", 0x231, 10)]
    rows.extend((label, ident, hz) for ident, (label, hz) in POWER_POLLS.items())
    rows.extend((f"装甲板 NodeID {node} 状态", armor_base(node) + 4, 10)
                for node in sorted(slaves.assigned))
    issues = identity_issues(identity, expected_version, expected_serial)
    if len(set(slaves.nodes.values())) != 2:
        issues.append("结束时未完成两块模拟装甲板的编号")
    for label, ident, target in rows:
        times = poll_times[ident]
        # 按查询间隔计算，排除上电枚举所用时间。
        span_ms = sum(((b[1] - a[1]) & 0xFFFFFFFF) * 0.1
                      if a[1] is not None and b[1] is not None else (b[0] - a[0]) * 1000
                      for a, b in zip(times, times[1:]))
        hz = (len(times) - 1) * 1000 / span_ms if span_ms > 0 else 0
        real_power = ident in POWER_POLLS
        replies = (rx if real_power else tx)[ident + 1]
        if rx[ident] < 2 or not replies or (not real_power and not hz):
            issues.append(f"{label}（0x{ident:03X}）查询或应答不足")
        elif real_power and not (0.9 * target <= replies / duration <= 1.1 * target):
            issues.append(f"{label}（0x{ident + 1:03X}）应答 {replies / duration:.2f} 帧/秒，目标 {target} 帧/秒")
        elif not real_power and not (0.9 * target <= hz <= 1.1 * target):
            issues.append(f"{label}（0x{ident:03X}）{hz:.2f} Hz，目标 {target} Hz")
    if not tx[0x230]:
        issues.append("未发送射击事件")
    for node in sorted(slaves.assigned):
        sent = tx[armor_base(node) + 3]
        acked = slaves.acked_hits[node]
        if not sent or acked != sent:
            issues.append(f"装甲板 NodeID {node} 受击 ACK：收到 {acked} / 模拟发送 {sent}")
    if rejected:
        issues.append(f"适配器拒绝了 {rejected} 帧模拟发送")

    print(f"[{identity_label(identity, expected_serial)}] " + ("测试不通过：" if issues else "测试通过"))
    for issue in issues:
        print(f"  - {issue}")
    return int(bool(issues))


def identity_label(identity, expected_serial=None):
    return ", ".join(sorted(identity["serials"])) or (f"预期 {expected_serial}，未收到板号" if expected_serial else "序列号未识别")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", type=int, choices=(1, 2), default=2, help="分析仪物理通道，默认 CAN2")
    parser.add_argument("--device-index", type=int, default=0, help="适配器编号，默认 0")
    parser.add_argument("--can-tools", type=Path, default=Path("E:/py_proj_new/canCheckin"))
    parser.add_argument("--yes", action="store_true", help="直接开始，适用于命令行自动运行")
    parser.add_argument("--duration", type=int, choices=DURATIONS, help="直接按指定秒数运行，跳过档位菜单")
    parser.add_argument("--version", default=None, help="预期 CAN 固件版本，默认读取工程 version.txt")
    parser.add_argument("--serial", type=str.upper, help="可选：要求有线设备返回指定的哈希序列号")
    args = parser.parse_args(argv)
    expected_version = args.version or (Path(__file__).resolve().parents[2] / "version.txt").read_text(encoding="utf-8").strip()
    if not expected_version.isascii() or not 1 <= len(expected_version) <= 8:
        parser.error("预期版本必须为 1–8 个 ASCII 字符")
    sys.path.insert(0, str(args.can_tools.resolve()))
    try:
        from canlib import CanDevice, CanError, CanFrame
    except ImportError as exc:
        parser.error(f"无法从 {args.can_tools} 加载 canCheckin 的 canlib.py：{exc}")

    print(f"ESP32 CAN 台架测试 · CAN{args.channel} · 500 kbit/s")
    print(f"CAN 总线接一台 ESP32、L431 电管和 USB-CAN 分析仪。分析仪模拟两块装甲板和枪管。预期版本 {expected_version}。")
    print("关闭占用分析仪的其他软件。保持 ESP32 和 L431 电管上电，电管输出可空载测试。")
    one_shot_duration = args.duration or (DURATIONS[0] if args.yes else None)
    channel = args.channel - 1
    round_no = 1
    while True:
        try:
            duration = one_shot_duration or choose_duration(round_no)
        except (KeyboardInterrupt, EOFError):
            print()
            return 0
        if duration is None:
            return 0

        print(f"\n【第 {round_no} 轮已启动】{datetime.now():%H:%M:%S} · {duration} 秒 · 正在打开 CAN{args.channel}…",
              flush=True)
        identity = {"versions": set(), "serials": set(), "challenges": set(), "proofs": set()}
        try:
            with CanDevice(dev_index=args.device_index) as can:
                can.setup_channels([channel], 500000)
                print(f"【第 {round_no} 轮测试中】", flush=True)
                result = run_bench(can, channel, CanFrame, duration, identity)
            print(f"【第 {round_no} 轮结束】{datetime.now():%H:%M:%S}", flush=True)
            code = show_result(*result, duration, identity, expected_version, args.serial)
        except (CanError, OSError) as exc:
            print(f"\n【第 {round_no} 轮中断】{datetime.now():%H:%M:%S} · [{identity_label(identity, args.serial)}] 测试不通过：{exc}",
                  file=sys.stderr, flush=True)
            code = 1
        except KeyboardInterrupt:
            print(f"\n【第 {round_no} 轮已取消】{datetime.now():%H:%M:%S}", flush=True)
            code = 130
        if one_shot_duration is not None:
            return code
        round_no += 1


if __name__ == "__main__":
    sys.exit(main())
