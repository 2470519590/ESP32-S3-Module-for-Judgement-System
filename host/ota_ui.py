"""Keyboard-driven OTA console with background discovery and a fixed result pane."""
import asyncio
from datetime import datetime
from pathlib import Path

from prompt_toolkit.application import Application
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import ConditionalContainer, FormattedTextControl, HSplit, Layout, Window
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import Frame, Label, TextArea

import flash_history
from ota_lan import BUILDS, REFRESH_SECONDS, discover, image, interfaces, update


class Screen:
    def __init__(self, key, **terminal):
        self.key = key
        self.boards = {}
        self.online = set()
        self.conflicts = set()
        self.selected = 0
        self.mode = 'browse'
        self.package = None
        self.history = flash_history.read_all()
        self.result = '还没有执行升级。'
        self.progress = ''
        self.notice = ''
        self.last_scan = '正在搜索…'
        self.scanning = False
        self.path = TextArea(height=1, prompt='构建目录 > ', multiline=False)
        self.home = Window(FormattedTextControl(self.hint, focusable=True, show_cursor=False),
                           height=1, style='class:hint')
        self.bindings = KeyBindings()
        self.bind()
        self.app = Application(layout=Layout(HSplit([
            Frame(Label(self.rows, dont_extend_height=False, wrap_lines=False), title='ESP32 无线升级'),
            Frame(Label(self.details, dont_extend_height=False), title='当前操作', height=6),
            Frame(Label(lambda: self.result, dont_extend_height=False), title='上次结果', height=5),
            ConditionalContainer(self.path, filter=Condition(lambda: self.mode == 'path')),
            self.home,
        ]), focused_element=self.home), key_bindings=self.bindings, full_screen=True,
            style=Style.from_dict({'selected': 'reverse', 'offline': 'ansibrightblack', 'hint': 'bold'}), **terminal)

    def rows(self):
        status = f'{self.last_scan} · 每 {REFRESH_SECONDS}s 搜索' if self.mode == 'browse' else f'{self.last_scan} · 列表已暂停'
        lines = [('', f'{status}\n')]
        if self.boards:
            lines.append(('', '     板号              状态      版本 / 类型    上次烧录\n'))
        height = max(1, self.app.output.get_size().rows - 16 - (self.mode == 'path'))
        first = max(0, self.selected - height + 1)
        for i, (serial, board) in enumerate(list(self.boards.items())[first:first+height], first):
            state = '板号冲突' if serial in self.conflicts else board.mode_label if serial in self.online else '离线'
            style = 'class:selected' if i == self.selected else 'class:offline' if serial not in self.online else ''
            marker = '>' if i == self.selected else ' '
            flavor = '应急' if board.variant.startswith('emergency/') else '普通'
            last = flash_history.label(serial, self.history)
            lines.append((style, f'{marker} {i+1:2} {serial.upper()}  {state:<4}  {board.version:9} {flavor}  {last}'))
            lines.append(('', '\n'))
        if not self.boards:
            text = '等待首次扫描结果…' if self.last_scan == '正在搜索…' else '未发现设备。确认板子上电、与电脑处于可互访的局域网。'
            lines.append(('', text))
        return lines

    def target(self):
        return list(self.boards.values())[self.selected] if self.boards else None

    def details(self):
        board = self.target()
        if not board:
            return '等待设备上线'
        target = f'目标 {board.serial.upper()} · {board.ip} · {board.slot}'
        if self.mode == 'done':
            return f'{target}\n最近读到的固件 {board.version} {board.variant} · {board.elf[:12]}'
        if self.package:
            _, version, variant, elf = self.package
            return (f'{target}\n'
                    f'当前 {board.version} {board.variant} · {board.elf[:12]}\n'
                    f'镜像 {version} {variant} · {elf[:12]}\n'
                    f'{self.progress or ("已是目标构建" if board.elf == elf else "确认后开始升级")}')
        return f'{target}\n当前固件 {board.version} {board.variant} · {board.elf[:12]}\n{self.notice}'

    def hint(self):
        return {
            'browse': '↑↓ 选板 | Enter 普通版 | 2 应急版 | 3 自选 | F5 重扫 | Q 退出',
            'path': 'Enter 确定目录 | Esc 返回',
            'confirm': '1 开始升级 | Esc 返回选板',
            'busy': '升级进行中 · 请等待结果',
            'done': 'Enter / Esc 返回选板 | Q 退出',
        }[self.mode]

    def scan_data(self):
        adapters = interfaces()
        groups = {}
        for board in discover(self.key, adapters, keep_conflicts=True):
            groups.setdefault(board.serial, []).append(board)
        return adapters, groups

    async def scan(self):
        if self.scanning or self.mode != 'browse':
            return
        self.scanning = True
        self.app.invalidate()
        try:
            _, groups = await asyncio.to_thread(self.scan_data)
            if self.mode != 'browse':
                return
            self.online = set(groups)
            self.conflicts = {serial for serial, boards in groups.items() if len(boards) > 1}
            for serial, boards in groups.items():
                self.boards[serial] = boards[0]  # Appends new boards; existing rows never shift.
            self.history = flash_history.read_all()
            self.last_scan = f'在线 {len(self.online)} 台 · 最近扫描 {datetime.now():%H:%M:%S}'
        except (OSError, ValueError) as exc:
            if self.mode == 'browse':
                self.last_scan = f'扫描失败：{exc}（保留上次列表）'
        finally:
            self.scanning = False
            self.app.invalidate()

    def choose(self, build):
        board = self.target()
        if not board or board.serial not in self.online or board.serial in self.conflicts:
            self.notice = '请选择在线且板号唯一的设备。'
            return
        try:
            self.package = image(build)
        except (OSError, ValueError, KeyError) as exc:
            self.notice = f'无法读取构建：{exc}'
            return
        self.build = build
        self.progress = ''
        self.mode = 'confirm'
        self.app.layout.focus(self.home)

    async def perform(self, board, build, package):
        loop = asyncio.get_running_loop()
        def progress(message):
            self.progress = message
            self.app.invalidate()
        def work():
            adapters, groups = self.scan_data()
            matches = groups.get(board.serial, [])
            if len(matches) != 1:
                raise ValueError('目标未响应' if not matches else '多台设备回复同一板号')
            return update(matches[0], build, self.key, adapters, switch=True, package=package,
                          report=lambda message: loop.call_soon_threadsafe(progress, message))
        try:
            outcome = await asyncio.to_thread(work)
            message, current = outcome
            self.result = message
            self.boards[current.serial] = current
            self.progress = message
            self.history = flash_history.read_all()
        except TimeoutError as exc:
            self.result = f'{board.serial.upper()} · 结果未确认：{exc}'
        except (OSError, ValueError, KeyError) as exc:
            self.result = f'{board.serial.upper()} · 升级未成功：{exc}'
        finally:
            self.mode = 'done'
            self.app.invalidate()

    def back(self):
        self.mode = 'browse'
        self.package = None
        self.notice = ''
        self.app.layout.focus(self.home)
        self.app.create_background_task(self.scan())

    def bind(self):
        keys = self.bindings
        browse = Condition(lambda: self.mode == 'browse')
        def move(delta):
            self.selected = max(0, min(len(self.boards)-1, self.selected + delta))
            self.notice = ''
        keys.add('up', filter=browse)(lambda event: move(-1))
        keys.add('down', filter=browse)(lambda event: move(1))
        keys.add('f5', filter=browse)(lambda event: self.app.create_background_task(self.scan()))

        keys.add('enter', filter=browse)(lambda event: self.choose(BUILDS['普通版']))

        @keys.add('1', filter=Condition(lambda: self.mode == 'confirm'))
        def confirm(event):
            self.mode = 'busy'
            self.progress = '正在重新确认目标板…'
            self.app.create_background_task(self.perform(self.target(), self.build, self.package))

        keys.add('2', filter=browse)(lambda event: self.choose(BUILDS['应急版']))
        @keys.add('3', filter=browse)
        def enter_path(event):
            self.notice = ''
            self.mode = 'path'
            self.path.text = ''
            self.app.layout.focus(self.path)
        @keys.add('enter', filter=Condition(lambda: self.mode == 'path'))
        def finish_path(event):
            text = self.path.text.strip().strip('"')
            if text:
                self.choose(Path(text).expanduser().resolve())
        keys.add('enter', filter=Condition(lambda: self.mode == 'done'))(lambda event: self.back())
        keys.add('escape', filter=Condition(lambda: self.mode in {'path', 'confirm', 'done'}), eager=True)(lambda event: self.back())
        keys.add('q', filter=Condition(lambda: self.mode in {'browse', 'done'}))(lambda event: self.app.exit())
        @keys.add('c-c', eager=True)
        def quit_screen(event):
            if self.mode != 'busy':
                self.app.exit()

    async def periodic(self):
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            await self.scan()
            await asyncio.sleep(max(0, REFRESH_SECONDS - (loop.time() - started)))


def run(key):
    screen = Screen(key)
    async def main():
        await screen.app.run_async(pre_run=lambda: screen.app.create_background_task(screen.periodic()))
    asyncio.run(main())
