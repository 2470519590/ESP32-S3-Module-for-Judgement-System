"""Fixed-pane keyboard UI for field diagnosis."""
import asyncio
from datetime import datetime

from prompt_toolkit.application import Application
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import FormattedTextControl, HSplit, Layout, Window
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import Frame, Label

from ota_lan import REFRESH_SECONDS, discover, interfaces
from vehicle_diag import REFRESH, QUERY_NAMES, Session, health, rate, report_age


class Screen:
    def __init__(self, key, **terminal):
        self.key = key
        self.boards = {}
        self.online = set()
        self.conflicts = set()
        self.selected = 0
        self.offset = 0
        self.board = None
        self.scanning = False
        self.scan_info = '正在搜索…'
        self.message = ''
        self.result = '未执行自检'
        self.result_serial = ''
        self.data = self.previous = self.check_from = None
        self.rtt = None
        self.monitoring = False
        self.stop = asyncio.Event()
        self.task = None
        keys = KeyBindings()
        browse = Condition(lambda: self.board is None)
        for key_name, delta in [('up', -1), ('down', 1)]:
            keys.add(key_name, filter=browse)(lambda event, delta=delta: self.move(delta))
        keys.add('f5', filter=browse)(lambda event: self.app.create_background_task(self.scan()))
        keys.add('enter', filter=browse)(lambda event: self.select())
        keys.add('1', filter=~browse)(lambda event: self.start())
        keys.add('t', filter=~browse)(lambda event: self.test())
        keys.add('up', filter=~browse)(lambda event: self.scroll(-1))
        keys.add('down', filter=~browse)(lambda event: self.scroll(1))
        keys.add('escape', filter=~browse, eager=True)(lambda event: self.back())
        keys.add('q')(lambda event: self.app.exit())
        keys.add('c-c', eager=True)(lambda event: self.app.exit())
        footer = Window(FormattedTextControl(self.hint, focusable=True, show_cursor=False),
                        height=1, style='class:hint')
        layout = Layout(HSplit([
            Frame(Label(self.header, dont_extend_height=False), title='ESP32 整车在线诊断', height=4),
            Frame(Label(self.content, dont_extend_height=False, wrap_lines=False), title='设备 / 实时状态'),
            Frame(Label(lambda: self.result, dont_extend_height=False), title='3 秒自检结果', height=5),
            footer,
        ]), focused_element=footer)
        self.app = Application(layout=layout, key_bindings=keys, full_screen=True,
                               style=Style.from_dict({'selected': 'reverse', 'hint': 'bold'}), **terminal)

    def hint(self):
        return ('↑↓ 选车 | Enter 打开 | F5 重扫 | Q 退出' if self.board is None else
                '1 开始 | T 3 秒自检 | ↑↓ 滚动 | Esc 停止返回 | Q 退出')

    def header(self):
        if self.board is None:
            return f'{self.scan_info} · 每 {REFRESH_SECONDS}s 更新\n选中板号后 Enter，按 1 开始实时统计。{self.message}'
        b = self.board
        return f'{b.serial.upper()} · {b.ip} · {b.version} {b.variant}\n{self.message}'

    def visible_lines(self):
        return max(2, self.app.output.get_size().rows - 12)

    def content(self):
        if self.board is None:
            if not self.boards:
                return '等待设备上线。电脑与车上的 ESP32 需在可互访的局域网。'
            limit = self.visible_lines() - 1
            first = max(0, self.selected - limit + 1)
            lines = [('', '  板号              IP               版本 / 类型        状态\n')]
            for i, b in enumerate(list(self.boards.values())[first:first + limit], first):
                state = '板号重复' if b.serial in self.conflicts else '在线' if b.serial in self.online else '离线'
                lines.append(('class:selected' if i == self.selected else '',
                              f'{">" if i == self.selected else " "} {b.serial.upper()}  {b.ip:15}  {b.version} {b.variant:14} {state}'))
                lines.append(('', '\n'))
            return lines
        lines = self.detail_lines()
        limit = self.visible_lines()
        if len(lines) <= limit:
            return '\n'.join(lines)
        limit -= 1  # One row for the scroll position.
        first = min(self.offset, len(lines) - limit)
        return '\n'.join(lines[first:first + limit] + [f'↑↓ {first+1}–{first+limit} / {len(lines)}'])

    def detail_lines(self):
        if self.data is None:
            return ['暂无诊断数据。']
        d = self.data
        ready, state, flags, silent, rx, drops, errors, off, recover = d['can']
        rtt = f'{self.rtt:.0f} ms' if self.rtt is not None else '—'
        srv_age, count, failures = d['srv']
        srv = f'距最近下行 {report_age(srv_age)} ({count} 帧)' if count else '采样期间未见下行'
        connected, mac, age = d['ble']
        baud, tx, err, control = d['uart']
        hz = rate(self.previous, d)
        tx_rate = f'{hz:.1f} Hz' if hz is not None else '等待采样'
        mac = ':'.join(mac[i:i+2] for i in range(0, 12, 2)) if connected else '—'
        holds = '、'.join(name for i, name in enumerate(('阵亡', '结束', '实体自检')) if control & (1 << i))
        twai = {0: '停止', 1: '运行', 2: 'Bus-Off', 3: '恢复中'}.get(state, str(state)) if ready else '未启动'
        lines = [
            f"主控  车号 {d['id'] or '未分配'}  Wi-Fi{d['wifi'][0]} {d['wifi'][1] or '—'} dBm  RTT {rtt}  上电 {d['up']//1000}s",
            f'服务端  {srv} · 本机 UDP 发送失败累计 {failures}',
            f'手柄 BLE  {"已连接" if connected else "未连接"}  {mac}  最近输入 {report_age(age)}',
            f'手柄 UART0 TX  {baud} baud  {tx_rate}  发送 {tx}  失败 {err}' + (f' · 控制置零：{holds}' if holds else ''),
            f'主控 CAN  {twai}{" / 维护静默" if silent else ""}  健康位 {flags:#x}  RX {rx}  丢 {drops}  错 {errors}  Off/恢复 {off}/{recover}',
        ]
        gun_age, _, strong, weak, shots, speed = d['gun']
        speed_text = f'{speed/10:.1f} m/s' if shots and speed != 65535 else '—'
        lines.append(f'枪管  最近状态 {report_age(gun_age)}  射击累计 {shots}  弹速 {speed_text}  强/弱故障 {strong:02X}/{weak:02X}')
        detected = {row[0]: row for row in d['arm'] if row[2] != '0'*24}
        online = {r[2] for r in detected.values() if r[1] and r[3] <= 1000}
        lines.append(f"装甲板  状态在线 {len(online)}/{d['need']}  枚举 {'就绪' if d['enum'] else '进行中'}")
        display = sorted(set(range(1, d['need'] + 1)) | detected.keys())
        for node in display:
            if node not in detected:
                lines.append(f'  #{node} 未枚举到板'); continue
            _, assigned, uid, age, _, fault, temp, bus, hits = detected[node]
            lines.append(f'  #{node} {"已分配" if assigned else "未分配"} {uid}  {report_age(age)}  故障 {fault:04X}/{temp:04X}/{bus:X}  击中 {hits}')
        status, fault, emergency, v0, i0, v1, i1, w0, w1, limit, energy, capacity = d['power']
        status_age = d['p'][2][0]
        switch = lambda bit: ('开' if status & bit else '关') if status_age <= 2000 else '—'
        power_note = f'故障 {fault:02X}  旁路 {emergency}' if status_age <= 2000 else '尚无新状态'
        lines.append(f'L431  状态 {report_age(status_age)}  底盘/非底盘 {switch(4)}/{switch(8)}  {power_note}')
        def measurements(index, v, amps, watts):
            return '未见新数据' if d['p'][index][0] > 1000 else f'{v/1000:.2f} V {amps/1000:.2f} A {watts/1000:.1f} W'
        lines.append(f'  底盘 {measurements(3,v0,i0,w0)}  非底盘 {measurements(4,v1,i1,w1)}')
        buffer = f'{energy/10:.1f}/{capacity/10:.1f} J  限制 {limit} W' if d['p'][5][0] <= 1000 else '未见新数据'
        lines.append(f'  缓冲 {buffer} · ' + ' / '.join(f'{QUERY_NAMES[i]} {report_age(d["p"][i][0])}' for i in (0, 1)))
        if 'bmc' in d:
            online, age, current, voltage, temp, soh, soc, state, low, quality, seen_fault, fault = d['bmc']
            fault_text = f'0x{fault:02X}' if seen_fault else '未上报'
            if online:
                state_text = ('充电', '放电', '故障', '保留')[state]
                values = [f'{voltage/1000:.2f} V' if voltage else '电压无效',
                          f'{current/1000:+.3f} A' if current != -32768 else '电流无效',
                          f'{temp/2:.1f} °C' if temp != -128 else '温度无效',
                          f'SOC {soc}%' if soc != 255 else 'SOC 无效',
                          f'SOH {soh/2:.1f}%' if soh != 255 else 'SOH 无效']
                lines.append(f'BMC  {state_text}{" / 低电量" if low else ""}  ' + '  '.join(values))
                lines.append(f'  最近数据 {report_age(age)}  数据质量 0x{quality:02X}  最近故障位 {fault_text}')
            else:
                lines.append(f'BMC  无近期数据（{report_age(age)}）  最近故障位 {fault_text}')
        active, outcome, missing, runs = d['test']
        lines.append(f'实体按钮自检  {"运行中" if active else {0:"未执行",1:"通过",2:"失败"}.get(outcome, outcome)}  次数 {runs}  缺失掩码 {missing:#04x}')
        return lines

    def scroll(self, delta):
        bottom = max(0, len(self.detail_lines()) - self.visible_lines() + 1)
        self.offset = max(0, min(bottom, self.offset + delta))

    def move(self, delta):
        self.selected = max(0, min(len(self.boards)-1, self.selected + delta))

    async def scan(self):
        if self.board is not None or self.scanning:
            return
        self.scanning = True
        try:
            found = await asyncio.to_thread(lambda: discover(self.key, interfaces(), keep_conflicts=True))
            if self.board is not None:
                return
            seen, conflicts = {}, set()
            for b in found:
                if b.serial in seen:
                    conflicts.add(b.serial)
                seen[b.serial] = b
            self.boards.update(seen)
            self.online, self.conflicts = set(seen), conflicts
            self.scan_info = f'在线 {len(seen)} 台 · {datetime.now():%H:%M:%S}'
        except (OSError, ValueError) as exc:
            self.scan_info = f'搜索失败：{exc}'
        finally:
            self.scanning = False
            self.app.invalidate()

    def select(self):
        if not self.boards:
            return
        board = list(self.boards.values())[self.selected]
        if board.serial not in self.online or board.serial in self.conflicts:
            self.message = '请选择唯一且在线的板号。'
            return
        self.board = board
        self.offset = 0
        self.data = self.previous = self.check_from = None
        self.rtt = None
        self.result = '未执行自检'
        self.result_serial = ''
        self.message = '已选车，按 1 开始统计；T 可直接开始 3 秒自检。'

    def start(self):
        if self.task and not self.task.done():
            if self.stop.is_set():
                self.message = '正在结束上一台车的诊断，请再按 1 或 T。'
            return
        self.stop = asyncio.Event()
        self.message = '正在请求开始统计…'
        self.task = asyncio.create_task(self.monitor(self.board, self.stop))

    def test(self):
        if self.task and not self.task.done() and self.stop.is_set():
            self.message = '正在结束上一台车的诊断，请再按 T。'
            return
        if not self.monitoring:
            self.start()
        self.check_from = self.data if self.monitoring else None
        self.result_serial = self.board.serial.upper()
        self.result = '自检采样中…'

    def back(self):
        self.stop.set()
        if self.result.startswith('自检采样中'):
            self.result = f'{self.result_serial} · 自检已取消'
        self.board = None
        self.message = ''
        self.app.create_background_task(self.scan())

    async def monitor(self, board, stop):
        session = None
        try:
            session = Session(self.key, board)
            action = 'START'
            loop = asyncio.get_running_loop()
            last_reply = loop.time()
            while not stop.is_set():
                started = loop.time()
                try:
                    data, rtt = await asyncio.to_thread(session.request, action)
                except TimeoutError:
                    if stop.is_set():
                        break
                    since = loop.time() - last_reply
                    if since >= 5:
                        action = 'START'
                        self.monitoring = False
                        self.check_from = None
                    self.message = ('未收到诊断回复，正在重新连接' if action == 'START'
                                    else '本次无回复，正在重读')
                    if self.data is not None:
                        self.message += f' · 下方为 {since:.1f} 秒前的快照'
                    self.app.invalidate()
                    try:
                        await asyncio.wait_for(stop.wait(), max(0, REFRESH - (loop.time() - started)))
                    except asyncio.TimeoutError:
                        pass
                    continue
                if stop.is_set():
                    break
                if data == 'IDLE':
                    action = 'START'
                    self.monitoring = False
                    self.check_from = None
                    self.message = '设备诊断会话已过期，正在重新申请'
                    self.app.invalidate()
                    continue
                if not isinstance(data, dict):
                    raise ValueError({'BUSY': '此车正在被其他诊断窗口查看',
                                      'MAINTENANCE': '设备在 OTA 维护模式；松开自检按钮重新上电后可诊断'}.get(data, data))
                self.previous = self.data if action == 'READ' else None
                last_reply = loop.time()
                self.data, self.rtt = data, rtt
                self.monitoring = True
                self.message = f'实时统计中 · 最近回复 {datetime.now():%H:%M:%S}'
                if self.result.startswith('自检采样中'):
                    self.check_from = self.check_from or data
                    elapsed = data['up'] - self.check_from['up']
                    if elapsed >= 3000:
                        before = self.check_from
                        issues = health(data, rate(before, data), data['uart'][2] - before['uart'][2], before)
                        text = '；'.join(issues)
                        result = ('未通过：' + text) if issues else '通过：CAN 节点回包、BLE 输入、主控 UART0 发送均已观察到。'
                        self.result = f'{self.result_serial} · {result}'
                    else:
                        self.result = f'自检采样中… {elapsed / 1000:.1f}/3.0 s'
                self.app.invalidate()
                action = 'READ'
                try:
                    await asyncio.wait_for(stop.wait(), max(0, REFRESH - (loop.time() - started)))
                except asyncio.TimeoutError:
                    pass
        except (OSError, ValueError, KeyError) as exc:
            if not stop.is_set():
                self.message = f'{exc}（下方为最后收到的数据）' if self.data else str(exc)
                if self.result.startswith('自检采样中'):
                    self.result = f'{self.result_serial} · 未完成：诊断中断。'
                self.app.invalidate()
        finally:
            self.monitoring = False
            if session:
                await asyncio.to_thread(session.close)

    async def periodic(self):
        loop = asyncio.get_running_loop()
        while True:
            begin = loop.time()
            await self.scan()
            await asyncio.sleep(max(0, REFRESH_SECONDS - (loop.time()-begin)))


def run(key):
    async def main():
        screen = Screen(key)
        try:
            await screen.app.run_async(pre_run=lambda: screen.app.create_background_task(screen.periodic()))
        finally:
            screen.stop.set()
            if screen.task:
                await screen.task
    asyncio.run(main())
