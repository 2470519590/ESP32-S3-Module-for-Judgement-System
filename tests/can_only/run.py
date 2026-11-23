"""ESP32 与真实 L431 电管的 CAN 台架测试；分析仪模拟两块装甲板和枪管。"""

import argparse
from binascii import crc_hqx
from collections import Counter, defaultdict
import csv
from datetime import datetime
from pathlib import Path
import random
from statistics import median
import struct
import sys
import time


ROOT = Path(__file__).resolve().parents[2]
DURATIONS = (30, 60, 180, 300)
POWER_POLLS = {
    0x300: ("电管探测", 1), 0x310: ("电管故障", 1), 0x330: ("电管状态", 1),
    0x332: ("底盘电压/电流/功率", 10), 0x334: ("非底盘电压/电流/功率", 10),
    0x336: ("底盘缓冲能量", 10),
}
POWER_COMMANDS = {0x320: "电管参数读取", 0x322: "电管参数设置",
                  0x338: "电管比赛状态", 0x33A: "电管输出开关"}


def armor_base(node):
    return 0x130 + 0x10 * (node - 1)


def uid_signature(uid):
    token = 2166136261
    for byte in uid:
        token = ((token ^ byte) * 16777619) & 0xFFFFFFFF
    return (token & 0xFFFFFF).to_bytes(3, "little") + struct.pack("<H", crc_hqx(uid, 0xFFFF))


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


def choose_duration():
    print("测试时长：[1] 30 秒（默认）  [2] 60 秒  [3] 3 分钟  [4] 5 分钟")
    choices = dict(zip("1234", DURATIONS))
    while True:
        choice = input("输入档位并回车，直接回车选 30 秒：").strip() or "1"
        if choice in choices:
            return choices[choice]
        print("请输入 1、2、3 或 4。")


def run_bench(can, channel, frame_type, log, duration):
    slaves = Slaves()
    rng = random.Random(431)
    rx, tx = Counter(), Counter()
    poll_times = defaultdict(list)
    rejected = 0
    start = time.monotonic()
    next_progress = 0
    next_shot = rng.uniform(4, 7)
    hit_interval_scale = min(duration, 60) / 60
    next_hit = rng.uniform(8, 11) * hit_interval_scale
    hit_index = 0
    pending = [(0x212, b"")]
    while (elapsed := time.monotonic() - start) < duration:
        for frame in can.receive(channel, max_frames=256):
            log.writerow((f"{elapsed:.6f}", "RX", f"{frame.id:03X}", frame.dlc, frame.data.hex(" "),
                          frame.timestamp if frame.time_flag else "", int(frame.extended), int(frame.remote)))
            if frame.extended or frame.remote:
                continue
            rx[frame.id] += 1
            poll_times[frame.id].append((elapsed, frame.timestamp if frame.time_flag else None))
            pending.extend(slaves.on_frame(frame.id, frame.data))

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
            for index, (ident, data) in enumerate(pending):
                queued = index < accepted
                if queued:
                    tx[ident] += 1
                log.writerow((f"{elapsed:.6f}", "TX_QUEUED" if queued else "TX_REJECTED",
                              f"{ident:03X}", len(data), data.hex(" "), "", 0, 0))
            pending.clear()

        if elapsed >= next_progress:
            progress(elapsed, duration, len(slaves.nodes), rx, tx)
            next_progress = int(elapsed) + 1
        time.sleep(0.001)
    progress(duration, duration, len(slaves.nodes), rx, tx)
    print()
    return slaves, rx, tx, poll_times, rejected


def progress(elapsed, duration, nodes, rx, tx):
    filled = int(30 * elapsed / duration)
    bar = "#" * filled + "-" * (30 - filled)
    print(f"\r[{bar}] {int(elapsed):3d}/{duration}s  已编号装甲板 {nodes}/2  "
          f"RX {sum(rx.values()):5}  TX {sum(tx.values()):5}  电管状态 {rx[0x331]:3}", end="", flush=True)


def show_result(slaves, rx, tx, poll_times, rejected, duration):
    rows = [("枪管状态", 0x231, 10)]
    rows.extend((label, ident, hz) for ident, (label, hz) in POWER_POLLS.items())
    rows.extend((f"装甲板 NodeID {node} 状态", armor_base(node) + 4, 10)
                for node in sorted(slaves.assigned))
    issues = []
    details = []
    if len(set(slaves.nodes.values())) != 2:
        issues.append("结束时未完成两块模拟装甲板的编号")
    for label, ident, target in rows:
        times = poll_times[ident]
        intervals = [((b[1] - a[1]) & 0xFFFFFFFF) * 0.1
                     if a[1] is not None and b[1] is not None else (b[0] - a[0]) * 1000
                     for a, b in zip(times, times[1:])]
        # 用首末查询间隔算频率，避免上电枚举时间被算进装甲板轮询周期。
        hz = (len(intervals) * 1000 / sum(intervals)) if sum(intervals) > 0 else 0
        cadence = f"实测 {hz:.2f} Hz，间隔中值 {median(intervals):.1f} ms，最大 {max(intervals):.1f} ms" if intervals else "采样不足"
        real_power = ident in POWER_POLLS
        replies = (rx if real_power else tx)[ident + 1]
        reply_label = "实收应答" if real_power else "模拟应答入队"
        details.append(f"  {label} {ident:03X}/{ident + 1:03X}：查询 {rx[ident]} / {reply_label} {replies}，"
                       f"目标 {target} Hz，{cadence}")
        if rx[ident] < 2 or not replies or (not real_power and not hz):
            issues.append(f"{label}（0x{ident:03X}）查询或应答不足")
        elif real_power and not (0.9 * target <= replies / duration <= 1.1 * target):
            issues.append(f"{label}（0x{ident + 1:03X}）应答 {replies / duration:.2f} 帧/秒，目标 {target} 帧/秒")
        elif not real_power and not (0.9 * target <= hz <= 1.1 * target):
            issues.append(f"{label}（0x{ident:03X}）{hz:.2f} Hz，目标 {target} Hz")
    if not tx[0x230]:
        issues.append("未发送射击事件")
    if any(not slaves.acked_hits[node] for node in slaves.nodes) or slaves.pending_hits:
        issues.append("两块装甲板的受击 ACK 未全部收到")
    if rejected:
        issues.append(f"适配器拒绝了 {rejected} 帧模拟发送")

    print(f"\n{duration} 秒测试结论：{'发现异常' if issues else '快速检查通过'}")
    for issue in issues:
        print(f"  异常：{issue}")
    power_queries = sum(rx[ident] for ident in POWER_POLLS)
    power_replies = sum(rx[ident + 1] for ident in POWER_POLLS)
    print(f"  电管周期查询 / 实收应答：{power_queries} / {power_replies}（查询数含补发，差值不是最终丢包数）")
    print(f"  装甲板受击 ACK：{sum(slaves.acked_hits.values())}/{sum(slaves.hit_sequence.values())}")
    print("  快检允许目标频率上下浮动 10%；电管按实收应答频率检查。")
    print("\n明细（模拟应答入队仅表示适配器接受发送）：")
    print("\n".join(details))
    print(f"  枚举 {rx[0x120]} 轮，分配 ACK {tx[0x123]} 帧，"
          f"识别到的模拟 UID {len(set(slaves.assigned.values()))}/2")
    print(f"  射击事件发送 {tx[0x230]} 帧；枪管控制请求/应答 {rx[0x233]}/{tx[0x234]}")
    for node in sorted(slaves.assigned):
        print(f"  装甲板 NodeID {node} 受击发送/收到 ACK：{tx[armor_base(node) + 3]}/{slaves.acked_hits[node]}")
    for ident, label in POWER_COMMANDS.items():
        counts = "本轮未观测到请求或应答" if not (rx[ident] or rx[ident + 1]) else f"请求/实收应答 {rx[ident]}/{rx[ident + 1]}"
        print(f"  {label} {ident:03X}/{ident + 1:03X}：{counts}")
    print(f"  适配器未接受 TX：{rejected} 帧")
    return int(bool(issues))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", type=int, choices=(1, 2), default=2, help="分析仪物理通道，默认 CAN2")
    parser.add_argument("--device-index", type=int, default=0, help="适配器编号，默认 0")
    parser.add_argument("--can-tools", type=Path, default=Path("E:/py_proj_new/canCheckin"))
    parser.add_argument("--yes", action="store_true", help="直接开始，适用于命令行自动运行")
    parser.add_argument("--duration", type=int, choices=DURATIONS, help="直接按指定秒数运行，跳过档位菜单")
    args = parser.parse_args()
    sys.path.insert(0, str(args.can_tools.resolve()))
    try:
        from canlib import CanDevice, CanError, CanFrame
    except ImportError as exc:
        parser.error(f"无法从 {args.can_tools} 加载 canCheckin 的 canlib.py：{exc}")

    print(f"ESP32 CAN 台架测试 · CAN{args.channel} · 500 kbit/s")
    print("CAN 总线接 ESP32、L431 电管和 USB-CAN 分析仪。分析仪模拟两块装甲板和枪管。")
    print("关闭占用分析仪的其他软件。保持 ESP32 和 L431 电管上电，电管输出可空载测试。")
    trace = None
    try:
        duration = args.duration or (DURATIONS[0] if args.yes else choose_duration())
        print(f"开始 {duration} 秒测试。")
        trace = ROOT / "logs" / "can_only" / f"can_{datetime.now():%Y%m%d_%H%M%S_%f}.csv"
        trace.parent.mkdir(parents=True, exist_ok=True)
        with CanDevice(dev_index=args.device_index) as can:
            channel = args.channel - 1
            can.setup_channels([channel], 500000)
            with trace.open("w", newline="", encoding="utf-8-sig") as f:
                log = csv.writer(f)
                log.writerow(("elapsed_s", "direction", "id_hex", "dlc", "data_hex",
                              "adapter_tick_0.1ms", "extended", "remote"))
                result = run_bench(can, channel, CanFrame, log, duration)
        code = show_result(*result, duration)
        print(f"  CAN 帧日志：{trace}")
        return code
    except (CanError, OSError) as exc:
        print(f"\n测试中断：{exc}", file=sys.stderr)
        if hint := getattr(exc, "hint", ""):
            print(hint, file=sys.stderr)
        if trace is not None and trace.is_file():
            print(f"  CAN 帧日志：{trace}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\n测试已取消。")
        return 130


if __name__ == "__main__":
    sys.exit(main())
