"""ESP32 测试入口：有线 CAN 台架或无线固件核验。"""

import argparse
from collections import defaultdict
from pathlib import Path
import re
import runpy
import sys

from ota_lan import BUILDS, KEYS, ROOT, discover, interfaces
from ota_esp32 import image


def wired(args):
    entry = ROOT / "tests/can_only/run.py"
    return runpy.run_path(str(entry))["main"](args)


def group(boards):
    result = defaultdict(list)
    for board in boards:
        result[board.serial].append(board)
    return result


def verify(board, references):
    if not re.fullmatch(r"[0-9a-f]{16}", board.serial) or int(board.serial, 16) == 0:
        return "设备没有有效序列号"
    if board.state != "2" or board.slot not in {"ota_0", "ota_1"}:
        return f"槽位 {board.slot}、OTA 状态 {board.state}，应为已确认的 A/B 槽"
    expected = references.get(board.variant)
    if expected is None or board.variant not in {"normal/usb", "emergency/usb"}:
        return f"没有可验收的正式构建：{board.variant}"
    version, elf = expected
    issues = []
    if board.version != version:
        issues.append(f"版本实读 {board.version}，预期 {version}")
    if board.elf != elf:
        issues.append(f"构建实读 {board.elf[:12]}，预期 {elf[:12]}")
    return "；".join(issues)


def wireless(args, round_no=None):
    references = {}
    for build in args.build or BUILDS.values():
        try:
            _, version, variant, elf = image(build)
        except (ValueError, OSError, KeyError) as exc:
            print(f"参考固件不可用：{build}（{exc}）")
            continue
        if variant in references:
            raise ValueError(f"每种版本类型只选一个参考构建：{variant}")
        references[variant] = version, elf
    key = (KEYS / "control.key").read_bytes()
    if len(key) != 32:
        raise ValueError("control.key 内容无效")
    prefix = f"第 {round_no} 轮 · " if round_no is not None else ""
    print(f"【{prefix}无线核验】自动搜索 ESP32…", flush=True)
    adapters = interfaces()
    first = group(discover(key, adapters, timeout=2.0, keep_conflicts=True))
    second = group(discover(key, adapters, timeout=2.0, keep_conflicts=True))
    wanted = sorted(set(args.serial) if args.serial else first.keys() | second.keys())
    if not wanted:
        print("[序列号未识别] 测试不通过：未发现支持无线 OTA 的 ESP32")
        return 1

    # Recheck late arrivals in one additional window; it does not expand this round's roster.
    late = (second.keys() - first.keys()) & set(wanted)
    third = group(discover(key, adapters, timeout=2.0, keep_conflicts=True)) if late else {}
    failed = 0
    for serial in wanted:
        initial, current = first.get(serial, []), second.get(serial, [])
        if serial in late:
            initial, current = current, third.get(serial, [])
        board = current[0] if len(current) == 1 else None
        if len(initial) > 1 or len(current) > 1:
            issue = "多个启动实例返回同一序列号，无法确认设备身份"
        elif not board:
            issue = "未收到本轮复核响应（设备掉线或不在当前局域网）"
        elif initial[0].nonce != board.nonce:
            issue = "检测到设备重启或正在升级，待启动稳定后重测"
        else:
            issue = verify(board, references)
        label = serial.upper()
        if issue:
            failed += 1
            print(f"[{label}] 测试不通过：{issue}")
        else:
            print(f"[{label}] 测试通过 · {board.version} {board.variant} · {board.slot} · {board.elf[:12]}")
    print(f"【{prefix}结果】共 {len(wanted)} 台，通过 {len(wanted) - failed} 台，未通过 {failed} 台")
    return int(failed != 0)


def serial_number(text):
    if not re.fullmatch(r"[0-9a-fA-F]{16}", text):
        raise argparse.ArgumentTypeError("序列号必须是 16 位十六进制")
    return text.lower()


def main(argv=None):
    raw = list(sys.argv[1:] if argv is None else argv)
    # Preserve the existing CAN bench automation flags.
    if raw and raw[0] == "wired":
        return wired(raw[1:])
    if raw and raw[0] not in {"wireless", "-h", "--help"}:
        return wired(raw)
    parser = argparse.ArgumentParser(description=__doc__, epilog="有线参数：wired --help")
    sub = parser.add_subparsers(dest="mode")
    sub.add_parser("wired", help="有线 CAN 台架")
    lan = sub.add_parser("wireless", help="无线固件核验")
    lan.add_argument("--serial", type=serial_number, action="append", help="只核验指定的板号，可重复")
    lan.add_argument("--build", type=lambda text: Path(text).resolve(), action="append",
                     help="参考构建目录，可分别指定普通版和应急版")
    args = parser.parse_args(raw)
    if args.mode == "wireless":
        return wireless(args)

    round_no = 1
    while True:
        print("\nESP32 测试： [1] 有线 CAN  [2] 无线固件核验  [Q] 退出")
        choice = input("选择模式 > ").strip().lower()
        if choice == "q":
            return 0
        if choice == "1":
            wired([])
        elif choice == "2":
            while True:
                choice = input(f"\n【等待开始第 {round_no} 轮】Enter 自动搜索并核验，Q 返回模式选择 > ").strip().lower()
                if choice == "q":
                    break
                if not choice:
                    try:
                        wireless(argparse.Namespace(build=None, serial=None), round_no)
                    except (ValueError, OSError, KeyError) as exc:
                        print(f"[序列号未识别] 测试不通过：{exc}")
                    round_no += 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError) as exc:
        sys.exit(f"[序列号未识别] 测试不通过：{exc}")
    except (KeyboardInterrupt, EOFError):
        sys.exit(130)
