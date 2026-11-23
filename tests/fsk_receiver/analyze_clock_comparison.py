"""Compare the unchanged ESP32 receiver under HSE and factory HSI16 clocks."""
import argparse
import base64
import csv
import hashlib
import json
from pathlib import Path
import re

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np


ERRORS = ['missing_mod256', 'duplicate', 'crc8', 'crc16', 'format',
          'uart_stop', 'period_bad', 'ring_drop', 'payload_errors']


def load_samples(path):
    raw = path.read_text(encoding='utf-8')
    rows = []
    for line in raw.splitlines():
        if line.startswith('FSK edges='):
            pairs = dict(re.findall(r'(\w+)=([\d,]+)', line))
            row = {k: int(v) for k, v in pairs.items() if ',' not in v}
            row['cmd'] = list(map(int, re.search(r'cmd/s=([\d,]+)', line)[1].split(',')))
            rows.append(row)
        elif line.startswith('HIST ') and rows:
            rows[-1]['hist'] = list(map(int, line.split('counts=')[1].split(',')))
            rows[-1]['outside'] = int(re.search(r'outside=(\d+)', line)[1])
    return rows


def sender_snapshot(path):
    text = path.read_text(encoding='utf-8-sig')
    match = re.search(r'20000678 = ([0-9A-F ]+)\s+20000688 = ([0-9A-F ]+)', text)
    return [int(x, 16) for x in (match[1] + ' ' + match[2]).split()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--input', type=Path, required=True)
    ap.add_argument('--hse', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    args = ap.parse_args()
    rows = load_samples(args.input / 'receiver.log')
    a, b = rows[0], rows[-1]
    time = np.array([r['time_us'] - a['time_us'] for r in rows]) / 1e6
    elapsed = float(time[-1])
    cumulative = np.array([r['frames'] - a['frames'] for r in rows])
    commands = np.array([r['cmd'] for r in rows[1:]])
    ticks = np.arange(2645, 2686)
    bins = np.diff(np.array([r['hist'] for r in rows], dtype=np.int64), axis=0)
    hist = bins.sum(axis=0)
    outside = b['outside'] - a['outside']
    edges = b['edges'] - a['edges']
    for key in ['frames', 'edges', 'outside', *ERRORS]:
        assert all(y[key] >= x[key] for x, y in zip(rows, rows[1:])), key
    assert np.all(np.diff(time) > 0) and np.all(bins >= 0)
    assert int(hist.sum()) + outside == edges
    assert int(cumulative[-1]) == int(commands.sum())
    hse = json.loads((args.hse / 'summary.json').read_text(encoding='utf-8'))
    manifest = json.loads((args.input / 'manifest.json').read_text(encoding='utf-8'))
    hse_manifest = json.loads((args.hse / 'manifest.json').read_text(encoding='utf-8'))
    receiver_key = next(k for k in manifest['files'] if k.endswith('fsk_receiver_bench.bin'))
    assert manifest['files'][receiver_key] == hse_manifest['files'][receiver_key]
    control = args.input.parent / 'fsk_hse_control/L431_FSK_HSE_CONTROL.bin'
    control_hash = hashlib.sha256(control.read_bytes()).hexdigest()
    hse_key = next(k for k in hse_manifest['files'] if k.endswith('L431_FSK_BENCH.bin'))
    assert control_hash == hse_manifest['files'][hse_key]
    s0 = sender_snapshot(args.input / 'sender_before.log')
    s1 = sender_snapshot(args.input / 'sender_after.log')
    restored = load_samples(args.input / 'hse_restore_receiver.log')
    restored_errors = {k: restored[-1][k] for k in ERRORS}
    assert len(restored) == 11
    assert all(r['cmd'] == [1, 10, 10, 10] for r in restored)
    assert restored[-1]['frames'] == 341 and not any(restored_errors.values())
    mean = float(np.average(ticks, weights=hist))
    extrema = re.findall(r'period_ticks=(\d+)\.\.(\d+)',
                         (args.input/'receiver.log').read_text(encoding='utf-8'))
    summary = dict(clock='HSI16', elapsed_seconds=elapsed, samples=len(rows),
                   frames=int(cumulative[-1]), edges=edges, frame_rate=float(cumulative[-1]/elapsed),
                   command_counts=commands.sum(axis=0).tolist(),
                   errors={k: b[k]-a[k] for k in ERRORS},
                   baseline_errors={k: a[k] for k in ERRORS},
                   final_errors={k: b[k] for k in ERRORS},
                   histogram_count=int(hist.sum()), histogram_outside=outside,
                   period_min_ticks=int(ticks[hist > 0].min()),
                   period_max_ticks=int(ticks[hist > 0].max()),
                   device_final_period_min_ticks=int(extrema[-1][0]),
                   device_final_period_max_ticks=int(extrema[-1][1]),
                   mixed_period_mean_ticks=mean,
                   mixed_period_relative_shift_percent=(hse['mixed_period_mean_ticks']/mean-1)*100,
                   edge_rate_hz=edges/elapsed,
                   interval_min_seconds=float(np.diff(time).min()),
                   interval_max_seconds=float(np.diff(time).max()),
                   sender_before=s0, sender_after=s1,
                   hse_control_rebuild_sha256=control_hash,
                   hse_restored_check=dict(log_windows=len(restored), frames=restored[-1]['frames'],
                                           errors=restored_errors),
                   sender_delta=[y-x for x,y in zip(s0,s1)],
                   decoded_business_ok=bool(cumulative[-1] >= 18600 and
                       not any(b[k]-a[k] for k in ERRORS)),
                   raw_sha256=hashlib.sha256((args.input/'receiver.log').read_bytes()).hexdigest())
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output/'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    (args.output/'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    with (args.output/'statistics.csv').open('w', newline='', encoding='utf-8-sig') as f:
        w=csv.writer(f)
        w.writerow(['elapsed_s','frames','edges','cmd01','cmd02','cmd03','cmd04',*ERRORS,'outside'])
        for i,r in enumerate(rows):
            w.writerow([time[i],r['frames']-a['frames'],r['edges']-a['edges'],*r['cmd'],
                        *[r[k]-a[k] for k in ERRORS],r['outside']-a['outside']])
    with (args.output/'period_histogram.csv').open('w', newline='', encoding='utf-8-sig') as f:
        w=csv.writer(f);w.writerow(['ticks','nominal_80MHz_period_us','count','fraction_of_all_edges'])
        w.writerows(zip(ticks,ticks/80,hist,hist/edges))
    with (args.output/'period_over_time.csv').open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.writer(f);w.writerow(['elapsed_s',*[f'ticks_{t}' for t in ticks],'outside_delta'])
        for i,r in enumerate(rows[1:],1):
            w.writerow([time[i],*bins[i-1],r['outside']-rows[i-1]['outside']])

    plt.rcParams.update({'font.sans-serif':['Microsoft YaHei','DejaVu Sans'],
                        'axes.unicode_minus':False,'font.size':10,'axes.spines.top':False,
                        'axes.spines.right':False,'figure.dpi':130,'savefig.dpi':180})
    blue, red = '#2878a5','#b34b46'
    with (args.hse/'statistics.csv').open(encoding='utf-8-sig') as f:
        old=list(csv.DictReader(f))
    old_time=np.array([float(r['elapsed_s']) for r in old])
    fig,axes=plt.subplots(1,2,figsize=(12,4.5),layout='constrained')
    axes[0].plot(old_time,[int(r['frames_total']) for r in old],color=blue,label='HSE 外部晶振')
    axes[0].plot(time,cumulative,color=red,label='HSI16 内部 RC')
    axes[0].set(xlabel='ESP32 设备经过时间 / s',ylabel='有效业务帧累计',title='相同接收程序：有效帧对照')
    axes[0].legend();axes[0].grid(alpha=.2)
    x=np.arange(4)
    axes[1].bar(x-.18,hse['command_counts'],.36,color=blue,label='HSE')
    axes[1].bar(x+.18,summary['command_counts'],.36,color=red,label='HSI16')
    for i,n in enumerate(summary['command_counts']):axes[1].text(i+.18,n+80,str(n),ha='center',color=red)
    axes[1].set_xticks(x,['0x01','0x02','0x03','0x04'])
    axes[1].set(ylabel='有效帧 / 测试区间',title='各命令累计数量');axes[1].legend();axes[1].grid(axis='y',alpha=.2)
    fig.savefig(args.output/'01_frame_comparison.png');plt.close(fig)

    fig,ax=plt.subplots(figsize=(12,4.5),layout='constrained')
    with (args.hse/'period_histogram.csv').open(encoding='utf-8-sig') as f:
        old_hist=list(csv.DictReader(f))
    ax.step([int(r['capture_ticks']) for r in old_hist],
            [int(r['count'])/hse['edges']*100 for r in old_hist],where='mid',color=blue,label='HSE')
    ax.step(ticks,hist/edges*100,where='mid',color=red,label='HSI16')
    ax.axvline(8000/3,color='#555555',ls='--',label='固定三周期门限 / 3（仅作参考）')
    ax.set(xlabel='单周期捕获计数（ESP32 标称 80 MHz）',ylabel='占全部周期比例 / %',
           title=f'混合周期分布；HSI16 范围外 {outside:,} 个，均保留在统计中')
    ax.legend();ax.grid(alpha=.2)
    fig.savefig(args.output/'02_period_comparison.png');plt.close(fig)

    fig,axes=plt.subplots(2,1,figsize=(12,6.5),layout='constrained')
    for k,label,color in [('uart_stop','停止位错误',red),('ring_drop','软件边沿队列溢出',blue),
                          ('period_bad','20～40 kHz 范围外周期','#e49735')]:
        axes[0].plot(time,[r[k]-a[k] for r in rows],color=color,label=label)
    axes[0].set(ylabel='区间新增次数',title='HSI16 接收端错误时间线');axes[0].legend();axes[0].grid(alpha=.2)
    axes[1].plot(time[1:],np.diff([r['edges'] for r in rows])/np.diff(time),color=blue)
    axes[1].axhline(hse['edges']/hse['elapsed_seconds'],color='#555555',ls='--',label='HSE 平均边沿速率')
    axes[1].set(xlabel='ESP32 设备经过时间 / s',ylabel='上升沿 / s',title='有边沿输入不代表能解出报文')
    axes[1].legend();axes[1].grid(alpha=.2)
    fig.savefig(args.output/'03_errors_and_edges.png');plt.close(fig)

    fig,ax=plt.subplots(figsize=(12,4.5),layout='constrained')
    image=ax.pcolormesh(time[1:],ticks,bins.T,shading='nearest',cmap='Blues')
    ax.set(xlabel='ESP32 设备经过时间 / s',ylabel='单周期捕获计数',title='HSI16 周期分布随时间变化')
    fig.colorbar(image,ax=ax,label='每个日志窗口的周期数')
    fig.savefig(args.output/'04_period_over_time.png');plt.close(fig)

    rows_compare='\n'.join(f'| {label} | {hse[metric]} | {summary[metric]} |' for label,metric in
                           [('有效帧','frames'),('命令 01/02/03/04','command_counts'),('上升沿','edges'),
                            ('直方图范围外周期','histogram_outside')])
    errors_table='\n'.join(f'| {k} | {hse["errors"][k]} | {summary["errors"][k]} |' for k in ERRORS)
    names=['提交帧数','队列满','DMA 块数','DMA 错误','补缓冲延迟','标称定时器 Hz','不连续计数']
    sender_table='\n'.join(f'| {n} | {x} | {y} | {y-x} |' for n,x,y in zip(names,s0,s1))
    hashes='\n'.join(f'{p}: {v}' for p,v in manifest['files'].items() if p.endswith('.bin'))
    md=f'''# 内部 HSI16 与外部 HSE：方波 2FSK 对照实验

日期：2026-11-09。对应外部基线：[2026-11-08 报告](../2026-11-08_HSE_2FSK/报告.md)。

## 结论

本板采用出厂 HSI16、未做频率校准或补偿时，在 **{elapsed:.6f} s** 内收到
**{edges:,} 个上升沿、{int(cumulative[-1]):,} 个有效业务帧**。
外部 HSE 基线 600 s 收到 18,600 帧。本次内部 RC 配置在现有固定门限接收器上
**{'未能正常通信' if not summary['decoded_business_ok'] else '完成业务接收'}**。
这不是“CRC 为零所以通信正常”：没有有效帧时，序号缺口、负载校验和 CRC 计数不能证明链路质量。
没有建立有效帧序列，不能从 missing_mod256 推算精确丢包数，也不计算零失败可靠性上限。

## 条件与方法

- 发送：同一块 STM32L431RC，PC0 → ESP32-S3 GPIO17，保持既有接线、共地和供电。
- 只替换独立测试时钟函数：HSI16 → PLL /4 ×16 /2，标称 32 MHz；默认 HSITRIM，未做运行校准。
  正式固件的 HSE 配置未改。之前 HSE 为 12 MHz → PLL /3 ×16 /2。
- 29940/30060 Hz 连续相位方波、4800 baud、8N1、帧格式、CRC 和模拟负载全部沿用。
  cmd01 每秒 1 帧/11 字节；cmd02、03 每秒各 10 帧/13 字节；cmd04 每秒 10 帧/12 字节。
  合计标称 31 帧/s、391 字节/s，含起止位占信道 81.46%。
- ESP32 镜像保持 HSE 测试版本，三周期测频、固定门限 8000 计数；未加入自适应判决。
  发送端复位后先重启接收端，采集不再复位任何板卡。
- 首个统计样本为基准，后续样本相减；窗口以 ESP32 设备时间计。
  共 {len(rows)} 个样本，间隔 {summary['interval_min_seconds']:.6f}～{summary['interval_max_seconds']:.6f} s。
  正式区间不访问 SWD，不调整接线。起止电脑时间：{manifest['started']} ～ {manifest['finished']}。
- 使用 probes-embedded 的构建/烧录取证流程，J-Link 602710971，镜像烧录后 verifybin 通过。
  本轮 J-Link 连接曾需通过 Cortex-M4 复位向量捕获恢复，连接恢复过程不计入采集区间。

发送端测试前 RCC：CR=0x03000563、ICSCR=0x108D0081、CFGR=0x0000000F、
PLLCFGR=0x39001032。HSI/PLL 就绪、HSE 关闭、PLL 输入为 HSI。
实际频率不由这些寄存器数值直接证明。

当前发送源码相比原基线含条件编译诊断，普通测试不启用这些诊断。
为排除源码整理影响，另用当前源码重建 HSE 对照镜像，SHA-256 为 `{control_hash}`，
与原 10 分钟 HSE 基线镜像逐字节一致；ESP32 解码固件哈希也与原基线一致。

## 业务结果

| 指标 | HSE，约 600 s | HSI16，本轮 |
|---|---:|---:|
{rows_compare}

标称负载在 600 s 对应约 18,600 帧，但 HSI 偏差也影响发送调度，不能将该标称数量当作
本轮独立测得的精确发送帧数。软件捕获队列无溢出也不等于证明硬件绝无漏边沿。

![有效帧对照](01_frame_comparison.png)

| 接收计数（区间新增） | HSE | HSI16 |
|---|---:|---:|
{errors_table}

HSI 停止位错误基准值 {a['uart_stop']}、结束值 {b['uart_stop']}。
启动前累计值被保留；表中只统计正式区间增量。

![错误与边沿](03_errors_and_edges.png)

## 周期变化与原因分析

HSI 图内单周期均值 **{mean:.4f} 计数**；HSE 为 **{hse['mixed_period_mean_ticks']:.4f} 计数**。
按两轮混合周期均值之比，内部时钟对应的相对频率上移约 **{summary['mixed_period_relative_shift_percent']:.3f}%**。
这是相同 ESP32 接收时基下的对照量，两轮业务内容和范围外数据可能影响均值；
ESP32 未经校准，不能将它作为 L431 绝对 ppm 精度测量。

两个标称载波间隔 120 Hz，仅为中心 30 kHz 的 **0.4%**；
从任一频点到固定判决中心 30 kHz 仅有约 **0.2%** 的余量。
发送端 RC 的整体频偏会一起移动两个载波，固定绝对门限就可能把不同符号判成同一侧。
本次观察与这个机制相符；尚未通过校准干预实验单独证明全部因果，也未排除电气因素。
软件 PLL 倍频只放大输入频率，不会消除输入 RC 的相对误差。

![周期分布对照](02_period_comparison.png)

直方图 2645～2685 只是记录范围，不是接收过滤器；范围外 {outside:,} 个周期全部保留计数，
不能单凭它们判为波形毛刺。相比 HSE，分布整体移出原统计范围也可能增加 outside。
直方图内本轮范围为 {summary['period_min_ticks']}～{summary['period_max_ticks']} 计数；
设备从启动到结束的累计极值为 {summary['device_final_period_min_ticks']}～{summary['device_final_period_max_ticks']} 计数。
图中门限除以三仅作定位参考，真实判决使用连续三个周期之和，不能拿单周期代替。

![内部时钟周期时间图](04_period_over_time.png)

## 发送端现场

| 指标 | 测试前 | 测试后 | 差值 |
|---|---:|---:|---:|
{sender_table}

快照覆盖接收窗口前后的准备时间，不能直接与接收区间对齐计算精确丢包率。
SWD 访问本身可能影响 DMA 补充；延迟/不连续计数如有新增，应保留且不能全部归因于正常运行。
接收窗口内没有 SWD 操作。

## 下一步与边界

完成 HSI 采集后已烧回原 HSE 独立测试镜像，J-Link verifybin 通过。
恢复后重启 ESP32，连续 11 个日志窗口均收到 `1,10,10,10` 帧，共 341 帧，
所有错误累计为 0。随后读回 CR=0x03030063、PLLCFGR=0x39001023，确认 HSE/PLL 已恢复。
这只是恢复检查，未重新进行完整 600 s HSE 稳定性测试；板上当前运行的是独立 HSE 测试程序，
并非正式功率管理固件。恢复日志、接收日志及寄存器记录保存在同一原始数据目录。

现有固定门限方案不能直接沿用本次未校准 HSI 配置。若必须使用内部 RC，下一轮应先独立
测量/校准发送载波，再按同样负载复测；若依靠接收端自适应来解决，就会改变参赛者解调条件，
需另行决定。本轮仅测试并记录，没有改协议、加门限保护或自动恢复。
HSE 基线业务完整，但曾有 1 次异常周期、2 个范围外周期，不能写成波形绝无异常。

结论限于当前两块板、独立通信测试固件；不覆盖正式功率控制、ADC/CAN 并发、温度/电压扫描、
多板离散性或长期漂移。没有绝对频率、占空比、电压幅度的仪器报告。

## 数据和复现

固件 SHA-256：

```text
{hashes}
```

原始日志：`L431PM/build/fsk_stability_20261109_hsi/`；
串口日志 SHA-256：`{summary['raw_sha256']}`。
此目录保留报告、图、summary.json、manifest.json 和 CSV；原始日志位于忽略的 build。
statistics.csv 首行 cmd 字段是此前一个窗口，仅后续行参与命令计数。

在工作区根目录，确认相同测试镜像、重启接收端并保存快照后执行：

```powershell
E:/miniconda/envs/py310/python.exe ESP32_INT_DET/tests/fsk_receiver/capture_stability.py --port COM37 --seconds 600 --clock HSI16 --sender-bin L431PM/build/fsk_hsi/L431_FSK_HSI.bin --output L431PM/build/fsk_stability_20261109_hsi
E:/miniconda/envs/py310/python.exe ESP32_INT_DET/tests/fsk_receiver/analyze_clock_comparison.py --input L431PM/build/fsk_stability_20261109_hsi --hse L431PM/records/2026-11-08_HSE_2FSK --output L431PM/records/2026-11-09_HSI16_2FSK
```

复测使用新输出目录，以保留已有证据。时钟镜像构建步骤见 tests/fsk_bench/README.md。
'''
    (args.output/'报告.md').write_text(md,encoding='utf-8')
    import markdown
    html=markdown.markdown(md,extensions=['tables','fenced_code'])
    for image_path in args.output.glob('*.png'):
        encoded=base64.b64encode(image_path.read_bytes()).decode()
        html=html.replace(f'src="{image_path.name}"',f'src="data:image/png;base64,{encoded}"')
    (args.output/'报告.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<title>HSI16 与 HSE 2FSK 对照</title><style>body{max-width:1100px;margin:40px auto;'
        'padding:0 24px;color:#20303c;font:16px/1.7 "Microsoft YaHei",sans-serif}'
        'img{width:100%}table{border-collapse:collapse;width:100%}td,th{padding:8px;'
        'border-bottom:1px solid #ddd;text-align:left}pre{white-space:pre-wrap;overflow-wrap:anywhere;'
        'background:#f3f5f7;padding:16px}h2{margin-top:36px}</style>'+html+'</html>',encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
