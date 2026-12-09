"""ESP32-S3 烧录工具：交互换板或指定多个 COM 口批量烧录。"""

import argparse
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import flash_history


ROOT = Path(__file__).resolve().parents[1]
NORMAL = ROOT / "build_ota_release"
EMERGENCY = ROOT / "build_ota_emergency"


def valid_port(value):
    value = value.strip().upper()
    if not re.fullmatch(r"COM[1-9][0-9]*", value):
        raise ValueError(f"串口格式错误：{value}，例如 COM7")
    return value


def esptool_python(explicit):
    if explicit:
        candidates = [Path(explicit).expanduser()]
    else:
        candidates = []
        if os.environ.get("IDF_PYTHON_ENV_PATH"):
            candidates.append(Path(os.environ["IDF_PYTHON_ENV_PATH"]) / "Scripts/python.exe")
        candidates.append(Path(sys.executable))
        for tools_root in (Path(os.environ.get("IDF_TOOLS_PATH", "C:/Espressif")),
                           Path.home() / ".espressif"):
            candidates.extend(sorted(tools_root.glob("tools/python/*/venv/Scripts/python.exe"), reverse=True))
            candidates.extend(sorted(tools_root.glob("python_env/*/Scripts/python.exe"), reverse=True))
    for candidate in dict.fromkeys(path.resolve() for path in candidates):
        if candidate.is_file() and subprocess.run(
            [str(candidate), "-c", "import esptool, serial.tools.list_ports"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).returncode == 0:
            return candidate
    raise ValueError("找不到带 esptool 和 pyserial 的 Python。请打开 ESP-IDF 终端，或用 --python 指定其 python.exe。")


def check_app(path):
    with path.open("rb") as image:
        header = image.read(36)
    if (len(header) != 36 or header[0] != 0xE9 or header[12:14] != b"\x09\x00"
            or header[32:36] != b"\x32\x54\xcd\xab"):
        raise ValueError(f"不是 ESP32-S3 应用镜像（不能选 bootloader 或合并镜像）：{path}")


@dataclass(frozen=True)
class Firmware:
    name: str
    directory: Path
    app: Path
    reset_options: tuple
    options: tuple
    segments: tuple
    app_only: bool

    @classmethod
    def load(cls, selection):
        presets = {"normal": (NORMAL, "普通版"), "emergency": (EMERGENCY, "应急版")}
        path, name = presets.get(selection, (Path(selection).expanduser().resolve(), "手选固件"))
        app_only = path.suffix.lower() == ".bin" and not path.is_dir()
        directory = NORMAL if app_only else path
        variant = directory / "ota_variant.txt"
        if variant.is_file() and variant.read_text(encoding="ascii").strip().endswith("-fault"):
            raise ValueError("故障镜像只能从已验证的固件通过 OTA 试运行，不能用来建立 USB 首刷基线。")
        manifest = directory / "flasher_args.json"
        if not manifest.is_file():
            raise ValueError(f"没有找到 ESP-IDF 烧录清单：{manifest}。请先构建，或选择其他构建目录。")
        args = json.loads(manifest.read_text(encoding="utf-8"))
        extra = args["extra_esptool_args"]
        if extra["chip"] != "esp32s3":
            raise ValueError(f"构建目标不是 ESP32-S3：{manifest}")
        reset_options = ("--before", extra["before"], "--after", extra["after"])
        if not extra.get("stub", True):
            reset_options += ("--no-stub",)
        offset = args["app"]["offset"]
        app = path if app_only else directory / args["app"]["file"]
        check_app(app)
        if app_only:
            if "otadata" in args:
                raise ValueError("OTA 应用请用 host/ota_esp32.py；USB 安装或救援请选择完整构建目录。")
            table = (directory / args["partition-table"]["file"]).read_bytes()
            sizes = [int.from_bytes(entry[8:12], "little")
                     for start in range(0, len(table) - 31, 32)
                     if (entry := table[start:start + 32])[:3] == b"\xaa\x50\x00"
                     and int.from_bytes(entry[4:8], "little") == int(offset, 0)]
            if not sizes or app.stat().st_size > sizes[0]:
                raise ValueError("应用镜像放不进普通版的应用分区，请选择对应的完整构建目录。")
            segments = (offset, str(app))
            options = ()
        else:
            segments = tuple(word for address, file in args["flash_files"].items()
                             for word in (address, str(directory / file)))
            for file in segments[1::2]:
                if not Path(file).is_file():
                    raise ValueError(f"烧录清单中的文件不存在：{file}")
            options = tuple(args["write_flash_args"])
        return cls(name, directory, app, reset_options, options, segments, app_only)

    def label(self):
        date = datetime.fromtimestamp(self.app.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        scope = "仅 App，目标须已有同布局分区" if self.app_only else "完整固件"
        return f"{self.name} | {scope} | {self.app.name} | {date}"

    def command(self, python, port, baud):
        return [str(python), "-m", "esptool", "--chip", "esp32s3", "--port", port,
                "--baud", str(baud), *self.reset_options,
                "write-flash", *self.options, *self.segments]


def ports_now(python):
    code = "import json; from serial.tools.list_ports import comports; print(json.dumps([(p.device,p.description) for p in sorted(comports())]))"
    output = subprocess.check_output([str(python), "-c", code], encoding="utf-8")
    return [(port, desc) for port, desc in json.loads(output) if re.fullmatch(r"COM[1-9][0-9]*", port)]


def flash(python, firmware, port, baud, dry_run):
    command = firmware.command(python, port, baud)
    print(f"\n▶ {port} · {firmware.label()} · {baud} baud", flush=True)
    if dry_run:
        print(subprocess.list2cmdline(command))
        return True
    started = time.monotonic()
    factory_mac = None
    try:
        with subprocess.Popen(command, cwd=firmware.directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace") as process:
            for line in process.stdout:
                print(line, end="", flush=True)
                match = re.search(r"^\s*MAC:\s*([0-9a-fA-F:]{17})\s*$", line)
                if match:
                    factory_mac = match[1].replace(":", "")
            ok = process.wait() == 0
    except OSError as error:
        print(f"{port} 无法启动 esptool：{error}", file=sys.stderr)
        ok = False
    print(f"\n{port} {'烧录成功' if ok else '烧录失败，请检查上方 esptool 输出'} · {time.monotonic()-started:.1f} 秒")
    if ok and factory_mac:
        serial = hashlib.sha256(bytes.fromhex(factory_mac)).hexdigest()[:16]
        flash_history.record(serial, "USB")
    return ok


def choose_firmware():
    print("\n1. 最新普通版  2. 最新应急版  3. 输入构建目录或单独 App .bin  Enter. 返回")
    choice = input("固件 > ").strip()
    if not choice:
        return None
    if choice in {"1", "2"}:
        return {"1": "normal", "2": "emergency"}[choice]
    if choice == "3":
        return input("路径 > ").strip().strip('"') or None
    raise ValueError("请输入 1、2 或 3。")


def menu(python, opts):
    selection = opts.firmware
    success = failed = 0
    print("ESP32-S3 批量烧录 | 每次接好一块，烧录结束后换下一块")
    while True:
        firmware = None
        try:
            firmware = Firmware.load(selection)
            print(f"\n当前固件：{firmware.label()}\n         {firmware.app}")
        except (OSError, ValueError, KeyError) as error:
            print(f"\n固件不可用：{error}")
        ports = ports_now(python)
        for number, (port, desc) in enumerate(ports, 1):
            print(f"  {number}. {port}  {desc}")
        if not ports:
            print("  未找到 COM 口，接上 USB 后按 Enter 刷新。")
        default = f"Enter={ports[0][0]}" if len(ports) == 1 and firmware else "Enter=刷新"
        print(f"  {default}  |  F=切换固件  R=刷新  Q=结束")
        choice = input("输入编号或 COM 口 > ").strip()
        try:
            if choice.lower() == "q":
                print(f"本次烧录：成功 {success}，失败 {failed}")
                return int(failed > 0)
            if choice.lower() == "f":
                selection = choose_firmware() or selection
            elif choice.lower() == "r" or (not choice and (len(ports) != 1 or not firmware)):
                continue
            elif firmware:
                if not choice:
                    port = ports[0][0]
                elif choice.isdecimal() and 1 <= int(choice) <= len(ports):
                    port = ports[int(choice) - 1][0]
                else:
                    port = valid_port(choice)
                if firmware.app_only and not opts.dry_run:
                    if input("已确认目标板有匹配的 bootloader 和分区？[y/N] ").strip().lower() != "y":
                        continue
                if flash(python, firmware, port, opts.baud, opts.dry_run):
                    success += not opts.dry_run
                else:
                    failed += 1
        except (OSError, ValueError) as error:
            print(f"错误：{error}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-p", "--port", nargs="+", metavar="COM", help="按顺序烧录指定串口；不指定则打开菜单")
    parser.add_argument("-f", "--firmware", default="normal", metavar="固件",
                        help="normal（默认）、emergency、构建目录或应用 .bin")
    parser.add_argument("--baud", default=460800, type=int, help="烧录波特率（默认 460800）")
    parser.add_argument("--python", help="带有 esptool 的 Python 路径")
    parser.add_argument("--dry-run", action="store_true", help="只显示命令，不打开串口或写 Flash")
    opts = parser.parse_args()
    if opts.baud <= 0:
        parser.error("--baud 必须大于 0")
    try:
        python = esptool_python(opts.python)
        if not opts.port:
            return menu(python, opts)
        ports = list(dict.fromkeys(valid_port(port) for port in opts.port))
        firmware = Firmware.load(opts.firmware)
        results = [(port, flash(python, firmware, port, opts.baud, opts.dry_run)) for port in ports]
        if not opts.dry_run:
            failures = [port for port, ok in results if not ok]
            print(f"\n本次烧录：成功 {len(results)-len(failures)}，失败 {len(failures)}"
                  + (f"（{', '.join(failures)}）" if failures else ""))
        return int(not all(ok for _, ok in results))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\n已退出烧录工具。")
        return 130


if __name__ == "__main__":
    sys.exit(main())
