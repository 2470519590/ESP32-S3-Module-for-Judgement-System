"""Local record of successful installations, indexed by ESP32 serial."""

from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
import sys
import time


DATABASE = Path(__file__).resolve().parents[1] / "logs/ota/flash_history.sqlite3"


def record(serial, method, *, when=None):
    if not serial:
        return
    try:
        DATABASE.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(DATABASE)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS last_flash (serial TEXT PRIMARY KEY, stamp REAL, method TEXT)")
            db.execute("INSERT INTO last_flash VALUES (?, ?, ?) ON CONFLICT(serial) DO UPDATE SET "
                       "stamp=excluded.stamp, method=excluded.method WHERE excluded.stamp >= last_flash.stamp",
                       (serial.lower(), time.time() if when is None else when, method))
    except (OSError, sqlite3.Error) as exc:
        print(f"烧录已成功，保存本机烧录时间失败：{exc}", file=sys.stderr)


def read_all():
    if not DATABASE.is_file():
        return {}
    try:
        with closing(sqlite3.connect(DATABASE)) as db:
            return {serial: (stamp, method) for serial, stamp, method in db.execute("SELECT * FROM last_flash")}
    except sqlite3.Error:
        return {}


def label(serial, history):
    saved = history.get(serial.lower())
    if saved is None:
        return "本机无记录"
    stamp, method = saved
    return f"{datetime.fromtimestamp(stamp):%Y-%m-%d %H:%M:%S} · {method}"
