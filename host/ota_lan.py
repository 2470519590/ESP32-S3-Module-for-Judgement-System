"""Find ESP32 boards on the LAN and install a signed application over Wi-Fi."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import secrets
import select
import socket
import ssl
import subprocess
import sys
import threading
import time

from ota_esp32 import KEYS, ROOT, image
import flash_history

PORT = 5016
REFRESH_SECONDS = 8
MAINTENANCE_HINT = "请断电，按住板载自检按钮（GPIO6）重新上电，启动后松开，再刷新列表"
BUILDS = {name: ROOT / path for name, path in (("普通版", "build_ota_release"), ("应急版", "build_ota_emergency"))}


def sign(body, key):
    raw = body.encode("ascii")
    return raw + b" " + hmac.digest(key, raw, "sha256").hex().encode("ascii")


def check(wire, key):
    body, _, mac = wire.rpartition(b" ")
    if not hmac.compare_digest(hmac.digest(key, body, "sha256").hex().encode("ascii"), mac):
        return []
    try:
        return body.decode("ascii").split(" ")
    except UnicodeError:
        return []


@dataclass(frozen=True)
class Board:
    serial: str
    nonce: str
    ip: str
    slot: str
    state: str
    version: str
    variant: str
    elf: str
    failed_elf: str
    mode: str = "unknown"

    @property
    def mode_label(self):
        return {"ready": "OTA 已启用", "maintenance": "可升级", "match": "旧版比赛模式", "unknown": "模式未知"}[self.mode]

    def label(self):
        return (f"{self.serial}  {self.ip:15}  {self.version}  {self.variant}  "
                f"{self.slot}  {self.elf[:12]}  {self.mode_label}")


def interfaces():
    if sys.platform != "win32":
        return [("0.0.0.0", "255.255.255.255")]
    query = ("ConvertTo-Json -Compress -InputObject @(Get-NetIPAddress -AddressFamily IPv4 | Where-Object "
             "{ $_.AddressState -eq 'Preferred' -and $_.PrefixLength -lt 31 } | "
             "Select-Object IPAddress,PrefixLength)")
    try:
        result = subprocess.check_output(["powershell", "-NoProfile", "-Command", query], timeout=8)
    except subprocess.SubprocessError as exc:
        raise OSError(f"无法读取 Windows IPv4 网卡：{exc}") from exc
    adapters = []
    for candidate in json.loads(result or b"[]"):
        address = ipaddress.IPv4Interface(f"{candidate['IPAddress']}/{candidate['PrefixLength']}")
        if not address.ip.is_loopback and not address.ip.is_link_local:
            adapters.append((str(address.ip), str(address.network.broadcast_address)))
    return adapters or [("0.0.0.0", "255.255.255.255")]


def discover(key, adapters, timeout=1.0, direct=None, *, keep_conflicts=False):
    request = secrets.token_hex(16)
    wire = sign(f"OTA1 FIND {request}", key)
    wire_mode = sign(f"OTA1 FIND2 {request}", key)
    found = {}
    with discovery_sockets() as sockets:
        for src, broadcast in adapters:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.bind((src, 0))
                sock.sendto(wire, (direct or broadcast, PORT))
                sock.sendto(wire_mode, (direct or broadcast, PORT))
            except OSError:
                sock.close()
            else:
                sockets.append(sock)
        if not sockets:
            raise OSError("没有可用于发现设备的 IPv4 接口")
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            readable, _, _ = select.select(sockets, [], [], left)
            for sock in readable:
                data, peer = sock.recvfrom(1024)
                parts = check(data, key)
                if len(parts) in (11, 12) and parts[:3] == ["OTA1", "STATUS", request] and peer[1] == PORT:
                    serial, nonce, slot, state, version, variant, elf, failed = parts[3:11]
                    mode = parts[11] if len(parts) == 12 else "unknown"
                    if mode not in ("ready", "maintenance", "match", "unknown"):
                        continue
                    identity = (serial, nonce) if keep_conflicts else serial
                    previous = found.get(identity)
                    if previous and previous.nonce == nonce and previous.mode != "unknown" and mode == "unknown":
                        continue
                    found[identity] = Board(serial, nonce, peer[0], slot, state, version, variant, elf, failed, mode)
    return sorted(found.values(), key=lambda board: board.serial)


@contextmanager
def discovery_sockets():
    sockets = []
    try:
        yield sockets
    finally:
        for sock in sockets:
            sock.close()


def source_ip(target):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((target, PORT))
        return sock.getsockname()[0]


@contextmanager
def serve(app, elf, address, truncate=False):
    route = f"/ota/{elf}.bin"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path != route:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(app)))
            self.end_headers()
            try:
                data = memoryview(app)[:len(app) // 2] if truncate else memoryview(app)
                for offset in range(0, len(data), 16 * 1024):
                    self.wfile.write(data[offset:offset + 16 * 1024])
            except (ConnectionError, OSError):
                pass  # Client aborted; the ESP32 reports the OTA outcome.

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(KEYS / "server.pem", KEYS / "server-key.pem")
    class HttpsServer(ThreadingHTTPServer):
        def get_request(self):
            conn, peer = super().get_request()
            try:
                conn.settimeout(8)
                return context.wrap_socket(conn, server_side=True, do_handshake_on_connect=False), peer
            except OSError:
                conn.close()
                raise

    with HttpsServer((address, 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def update(board, build, key, adapters, *, switch=False, expect="updated", truncate=False, bad_signature=False,
           package=None, report=None):
    if report is None:
        report = lambda message: print(message, flush=True)
    app, version, variant, elf = image(build) if package is None else package
    if board.state != "2":
        raise ValueError("这块板没有已确认的 OTA 基线")
    current_flavor, current_console = board.variant.split("/", 1)
    next_flavor, next_console = variant.split("/", 1)
    if next_console != current_console and not (expect == "rollback" and next_console == current_console + "-fault"):
        raise ValueError("构建的控制台类型与目标不匹配")
    if expect == "updated" and elf == board.elf:
        message = f"已是目标构建：{board.serial} · {board.elf[:12]}"
        report(message)
        return message, board
    if next_flavor != current_flavor and not switch:
        raise ValueError("切换普通/应急版需要显式确认")
    if board.mode == "match":
        raise ValueError(f"{board.serial} 当前在比赛模式，尚未写入固件。{MAINTENANCE_HINT}")
    if bad_signature:
        pos = len(app) - 4096
        if app[pos:pos+2] != b"\xe7\x02":
            raise ValueError("没有找到 RSA 签名块")
        app = app[:pos] + bytes([app[pos] ^ 1]) + app[pos+1:]

    addr = source_ip(board.ip)
    report(f"正在联系 {board.serial} · {board.ip}（电脑 {addr}）")
    request = secrets.token_hex(16)
    phase = None
    error = None
    with serve(app, elf, addr, truncate) as port, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((addr, 0))
        wire = sign(f"OTA1 INSTALL {request} {board.serial} {board.nonce} {elf} {int(time.time())} {port}", key)
        started = time.monotonic()
        next_retry = started
        accepted = False
        sock.settimeout(0.6)
        while time.monotonic() - started < (150 if accepted else 4):
            if not accepted and time.monotonic() >= next_retry:
                sock.sendto(wire, (board.ip, PORT))
                next_retry = time.monotonic() + 0.6
            try:
                data, peer = sock.recvfrom(1024)
            except TimeoutError:
                continue
            parts = check(data, key)
            if peer[1] != PORT or len(parts) != 7 or parts[:4] != ["OTA1", "EVENT", request, board.serial]:
                continue
            phase, detail, total = parts[4:]
            had_accepted = accepted
            accepted = accepted or phase in ("ACCEPTED", "PROGRESS", "STAGED")
            if phase == "ACCEPTED":
                report("设备已接收，正在连接 HTTPS 服务")
            elif phase == "PROGRESS":
                percent = min(100, int(detail)*100//int(total))
                bar = "#" * (percent // 5) + "-" * (20 - percent // 5)
                report(f"写入 [{bar}] {percent:3d}%  {int(detail):,}/{int(total):,} B")
            elif phase == "STAGED":
                report("验签通过，等待设备重启并确认新固件")
                break
            elif phase == "ERROR":
                error = int(detail)
                if error == 0x103 and total == "1":
                    raise ValueError(f"{board.serial} 当前在比赛模式，尚未写入固件。{MAINTENANCE_HINT}")
                if error == 0x103 and not had_accepted and board.mode == "unknown":
                    raise ValueError(f"{board.serial} 未确认进入 OTA 安装（0x103）。旧固件不报告启动模式。{MAINTENANCE_HINT}")
                break

    # After boot use discovery again. Do not assume DHCP handed back the same IP.
    deadline = time.monotonic() + (40 if accepted else 8)
    while time.monotonic() < deadline:
        entries = discover(key, adapters)
        after = next((entry for entry in entries if entry.serial == board.serial), None)
        if not after:
            after = next((entry for entry in discover(key, adapters, 0.5, board.ip) if entry.serial == board.serial), None)
        if not after:
            continue
        old = after.slot == board.slot and after.elf == board.elf and after.state == "2"
        if error is not None:
            code = "ESP_FAIL" if error == -1 else f"0x{error:x}"
            if expect == "rejected" and old:
                print(f"通过：镜像被拒绝（{code}），原槽仍运行：{after.label()}")
                return
            stage = "安装阶段失败" if accepted else "设备未受理升级"
            raise ValueError(f"{stage}（{code}）；{after.label()}")
        if after.slot != board.slot and after.state == "2" and after.elf == elf and after.variant == variant:
            if expect != "updated":
                raise ValueError("故障测试意外确认了新镜像")
            flash_history.record(after.serial, "无线 OTA")
            message = f"升级成功：{after.serial} · {after.slot} · {after.elf[:12]}"
            report(message)
            return message, after
        new_failure = after.failed_elf != board.failed_elf and after.nonce != board.nonce
        if old and after.failed_elf == elf and (phase == "STAGED" or new_failure):
            if expect == "rollback":
                print(f"通过：试运行失败，已回退：{after.label()}")
                return
            raise ValueError(f"试运行失败并已回退：{after.label()}")
        if not accepted and after.nonce == board.nonce:
            raise ValueError("未收到升级受理，设备保留原固件")
    raise TimeoutError("未取得升级结果；用 list 重新确认当前槽和构建哈希，不要直接判定成功")


def board_label(board, history):
    return f"{board.label()}  上次烧录：{flash_history.label(board.serial, history)}"


def select_board(key):
    boards = discover(key, interfaces())
    history = flash_history.read_all()
    print("\nESP32 无线升级")
    for n, board in enumerate(boards, 1):
        print(f"{n}. {board_label(board, history)}")
    if not boards:
        print("未发现设备；确认同一局域网、设备已有无线 OTA 基线。")
    choice = input("编号=选板，Enter=刷新，Q=退出 > ").strip().lower()
    if choice == "q":
        return None, True
    if choice.isdecimal() and 1 <= int(choice) <= len(boards):
        return boards[int(choice)-1], False
    return None, False


def confirm_upgrade():
    if sys.platform == "win32" and sys.stdin.isatty():
        import msvcrt
        print("按 1 开始升级，Esc 取消 > ", end="", flush=True)
        while True:
            char = msvcrt.getwch()
            if char in ("\0", "\xe0"):
                msvcrt.getwch()
            elif char in ("1", "\x1b", "q", "Q", "\r"):
                print("1" if char == "1" else "取消")
                return char == "1"
    return input("输入 1 确认升级，回车取消 > ").strip() == "1"


def menu(key):
    if sys.stdin.isatty() and sys.stdout.isatty():
        try:
            import prompt_toolkit
        except ModuleNotFoundError:
            print("当前 Python 未安装 prompt_toolkit，使用手动刷新菜单。", file=sys.stderr)
        else:
            from ota_ui import run
            return run(key)
    return basic_menu(key)


def basic_menu(key):
    while True:
        board, quit_menu = select_board(key)
        if quit_menu:
            return
        if board is None:
            continue
        for n, (name, path) in enumerate(BUILDS.items(), 1):
            print(f"{n}. {name}（{path.name}）")
        print("3. 输入构建目录")
        selection = input("固件 > ").strip()
        if selection not in ("1", "2", "3"):
            continue
        build = Path(input("构建目录 > ").strip().strip('"')) if selection == "3" else list(BUILDS.values())[int(selection)-1]
        try:
            _, version, variant, elf = image(build)
            print(f"目标：{board_label(board, flash_history.read_all())}\n镜像：{version} {variant} {elf[:12]}")
            if confirm_upgrade():
                latest = next((b for b in discover(key, interfaces()) if b.serial == board.serial), None)
                if not latest:
                    raise ValueError("目标已离线，刷新后再试")
                update(latest, build, key, interfaces(), switch=True)
        except (ValueError, OSError, KeyError) as exc:
            print(f"升级未成功：{exc}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ip", type=ipaddress.IPv4Address, help="known device IPv4 if broadcast is blocked")
    sub = parser.add_subparsers(dest="op")
    sub.add_parser("list")
    install = sub.add_parser("install")
    install.add_argument("serial", help="16-digit hashed board serial")
    install.add_argument("build", type=Path)
    install.add_argument("--switch-variant", action="store_true")
    install.add_argument("--expect", choices=("updated", "rejected", "rollback"), default="updated")
    fault = install.add_mutually_exclusive_group()
    fault.add_argument("--truncate", action="store_true")
    fault.add_argument("--bad-signature", action="store_true")
    args = parser.parse_args(argv)
    key = (KEYS / "control.key").read_bytes()
    if len(key) != 32:
        raise ValueError("control.key 内容无效")
    if not args.op:
        menu(key)
        return
    direct = str(args.ip) if args.ip else None
    adapters = [(source_ip(direct), direct)] if direct else interfaces()
    boards = discover(key, adapters, direct=direct)
    if args.op == "list":
        history = flash_history.read_all()
        for board in boards:
            print(board_label(board, history))
        if not boards:
            print("未发现支持无线 OTA 的设备。")
        return
    if (args.truncate or args.bad_signature) and args.expect != "rejected":
        parser.error("故障注入需指定 --expect rejected")
    target = next((b for b in boards if b.serial == args.serial.lower()), None)
    if target is None:
        raise ValueError("目标板未响应，先用 list 核对板号和网络")
    update(target, args.build, key, interfaces(), switch=args.switch_variant, expect=args.expect,
           truncate=args.truncate, bad_signature=args.bad_signature)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError) as exc:
        sys.exit(f"OTA：{exc}")
    except (KeyboardInterrupt, EOFError):
        sys.exit(130)
