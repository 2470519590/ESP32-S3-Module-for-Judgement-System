"""列出当前正在使用的蓝牙手柄, 并打印它的 MAC 地址。

数据来源:
  1. Get-PnpDevice  - 已连接蓝牙手柄的实例 ID 里带 MAC:
       BTHLEDEVICE\\{...}_DEV_VID&02045E_PID&0B13_REV&0023_3322CB9E6FD2  ->  33:22:CB:9E:6F:D2
       HID\\{...}&DEV&VID_045E&PID_0B13&REV_0023&3322CB9E6FD2&IG_00      ->  同上
       BTHENUM\\{服务}\\7&xxx&0&30302C1A5BEE_C00000000                    ->  30:30:2C:1A:5B:EE
  2. XInput         - Windows 里"真正在用"的槽位(0-3), 用来剔除系统里残留的旧配对记录

用法(conda py310 环境):
    conda run -n py310 python host\\bluetooth_gamepad_mac.py
    conda run -n py310 python host\\bluetooth_gamepad_mac.py --all   # 列出所有候选和来源节点
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import tempfile
from ctypes import wintypes

PS_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Get-PnpDevice -PresentOnly | Where-Object {
    $_.InstanceId -like 'BTHLEDEVICE*' -or
    $_.InstanceId -like 'BTHENUM*' -or
    ($_.InstanceId -like 'HID*' -and $_.InstanceId -like '*VID_045E*')
} | ForEach-Object {
    [pscustomobject]@{ n = $_.FriendlyName; id = $_.InstanceId }
} | ConvertTo-Json -Compress
"""

# 手柄名称关键词(含 Windows 给 Xbox 手柄起的中文/英文名)
NAME_KEYWORDS = ("controller", "gamepad", "xbox", "xinput", "手柄", "控制器", "摇杆",
                 "dualsense", "dualshock", "8bitdo", "joy-con")
# 排除非手柄设备
SKIP_WORDS = ("touch", "mouse", "keyboard", "触控", "触摸", "鼠标", "键盘")


class DeviceQueryError(Exception):
    """读取设备列表失败。"""


# --------------------------------------------------------------------------
# XInput: 判断哪个槽位真的连着手柄
# --------------------------------------------------------------------------


class _XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", wintypes.WORD), ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte), ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short), ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class _XINPUT_STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", _XINPUT_GAMEPAD)]


def xinput_slots() -> list[int]:
    """返回当前在线的 XInput 槽位号, 例如 [0] 表示只连着一只手柄。"""
    for dll_name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            xinput = ctypes.WinDLL(dll_name)
        except OSError:
            continue
        get_state = xinput.XInputGetState
        get_state.argtypes = [wintypes.DWORD, ctypes.POINTER(_XINPUT_STATE)]
        get_state.restype = wintypes.DWORD
        connected: list[int] = []
        for index in range(4):
            state = _XINPUT_STATE()
            if get_state(index, ctypes.byref(state)) == 0:   # ERROR_SUCCESS
                connected.append(index)
        return connected
    return []


# --------------------------------------------------------------------------
# 设备名 / MAC
# --------------------------------------------------------------------------


def _is_hex12(text: str) -> bool:
    return len(text) == 12 and all(c in "0123456789ABCDEFabcdef" for c in text)


def format_mac(hex12: str) -> str:
    hex12 = hex12.upper()
    return ":".join(hex12[i:i + 2] for i in range(0, 12, 2))


def extract_mac(instance_id: str) -> str | None:
    """从实例 ID 取出 12 位十六进制 MAC(按 "_" 切段查找, 不依赖正则)。"""
    segments = instance_id.split("_")
    for segment in segments:
        head = segment.split("\\")[0].split("&")[0]
        if _is_hex12(head):
            return format_mac(head)
    # BTHENUM 经典蓝牙: ...&0&30302C1A5BEE_C00000000
    for segment in segments:
        if segment.endswith("C") and _is_hex12(segment[:-1]):
            return format_mac(segment[:-1])
    return None


def is_gamepad(name: str) -> bool:
    lowered = name.lower()
    if any(word in lowered for word in SKIP_WORDS):
        return False
    return any(word in lowered for word in NAME_KEYWORDS)


def query_devices() -> list[dict[str, str]]:
    """把查询脚本写到临时 .ps1 执行(避免命令行转义问题), 按 UTF-8 读回。"""
    script_path = os.path.join(tempfile.gettempdir(), "dsh_bt_gamepad_query.ps1")
    with open(script_path, "w", encoding="utf-8-sig") as handle:
        handle.write(PS_SCRIPT)
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", script_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
    finally:
        try:
            os.remove(script_path)
        except OSError:
            pass
    if result.returncode != 0:
        raise DeviceQueryError(result.stderr.strip() or "Get-PnpDevice 执行失败")
    raw = result.stdout.strip()
    if not raw:
        return []
    rows = json.loads(raw)
    if isinstance(rows, dict):
        rows = [rows]
    return [{"name": r.get("n") or "", "id": r.get("id") or ""} for r in rows]


def scan() -> list[dict[str, object]]:
    """返回每个"候选手柄"(按 MAC 聚合): [{mac, name, nodes}]. """
    grouped: dict[str, dict[str, object]] = {}
    for device in query_devices():
        if not is_gamepad(device["name"]):
            continue
        mac = extract_mac(device["id"])
        if not mac:
            continue
        entry = grouped.setdefault(mac, {"mac": mac, "name": device["name"], "nodes": []})
        entry["nodes"].append(device["name"])
        # XINPUT 节点的名字最能代表设备本身
        if "xinput" in device["name"].lower():
            entry["name"] = device["name"]
    return list(grouped.values())


def _setup_console() -> None:
    """Windows 控制台默认是 GBK(936), 中文输出会乱码; 统一切成 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    if sys.platform == "win32":
        try:
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except Exception:  # noqa: BLE001 - 非控制台环境(重定向到文件)时忽略
            pass


def main() -> int:
    _setup_console()
    parser = argparse.ArgumentParser(description="列出正在使用的蓝牙手柄及其 MAC 地址")
    parser.add_argument("--all", action="store_true", help="列出所有候选设备及其节点, 不做 XInput 过滤")
    args = parser.parse_args()

    if sys.platform != "win32":
        print("本脚本仅适用于 Windows。", file=sys.stderr)
        return 2

    try:
        candidates = scan()
    except (DeviceQueryError, json.JSONDecodeError) as error:
        print(f"ERROR: 读取设备失败: {error}", file=sys.stderr)
        return 1

    slots = xinput_slots()

    # XInput 在线槽位数 = 实际连接的手柄数, 一个槽位对应一只手柄。
    # 候选 MAC 比槽位多, 说明剩下的是系统里残留的旧配对记录。
    active_count = len(slots) if slots else min(1, len(candidates))
    active = candidates[:active_count]
    stale = candidates[active_count:]

    if active:
        print(f"正在使用的蓝牙手柄: {len(active)} 个")
        for item in active:
            print(f"  MAC: {item['mac']}   {item['name']}")
        if stale:
            print(f"\n另有 {len(stale)} 条残留配对记录(不是当前连接, Windows 里还留着):")
            for item in stale:
                print(f"  MAC: {item['mac']}")
    else:
        print("没有检测到已连接的蓝牙手柄。")
        print("请先让手柄进入配对状态, 在 Windows 设置里连上后再运行。")

    if args.all:
        print(f"\nXInput 在线槽位: {slots or '无'}")
        print(f"候选设备(按 MAC 聚合): {len(candidates)} 个")
        for item in candidates:
            print(f"  {item['mac']}   {item['name']}")
            for node in item["nodes"]:
                print(f"      - {node}")

    return 0 if active else 3


if __name__ == "__main__":
    raise SystemExit(main())
