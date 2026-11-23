"""Generate measured stability statistics, scientific figures and a Chinese report."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--input', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True,
                    help='Report directory under L431PM/records/<experiment>/; use build/ for previews')
    args = ap.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    raw = (args.input / 'receiver.log').read_text(encoding='utf-8')
    records = []
    for line in raw.splitlines():
        if line.startswith('FSK '):
            pairs = dict(re.findall(r'(\w+)=([\d,]+)', line))
            row = {k: int(v) for k, v in pairs.items() if ',' not in v}
            row['cmd'] = list(map(int, re.search(r'cmd/s=([\d,]+)', line)[1].split(',')))
            records.append(row)
        elif line.startswith('HIST ') and records:
            records[-1]['hist'] = list(map(int, line.split('counts=')[1].split(',')))
            records[-1]['outside'] = int(re.search(r'outside=(\d+)', line)[1])
    a, b = records[0], records[-1]
    time = np.array([r['time_us'] - a['time_us'] for r in records]) / 1e6
    elapsed = float(time[-1])
    frames = b['frames'] - a['frames']
    edges = b['edges'] - a['edges']
    commands = np.array([r['cmd'] for r in records[1:]])
    errors = ['missing_mod256', 'duplicate', 'crc8', 'crc16', 'format',
              'uart_stop', 'period_bad', 'ring_drop', 'payload_errors']
    deltas = {key: b[key] - a[key] for key in errors}
    for key in ['frames','edges',*errors,'outside']:
        assert all(r[key] >= p[key] for p,r in zip(records,records[1:])), f'counter reset: {key}'
    hist = np.array(b['hist'], dtype=np.int64) - np.array(a['hist'], dtype=np.int64)
    ticks = np.arange(2645, 2686)
    outside = b['outside'] - a['outside']
    assert np.all(hist >= 0) and int(hist.sum()) + outside == edges
    assert all(r['time_us'] > p['time_us'] for p, r in zip(records, records[1:]))
    intervals = np.diff(time)
    summary = dict(elapsed_seconds=elapsed, samples=len(records), intervals=len(records)-1,
                   frames=frames, edges=edges, frame_rate=frames/elapsed,
                   command_counts=commands.sum(axis=0).tolist(), errors=deltas,
                   baseline_errors={k: a[k] for k in errors},
                   final_errors={k: b[k] for k in errors},
                   histogram_count=int(hist.sum()), histogram_outside=outside,
                   period_min_ticks=int(ticks[hist > 0].min()),
                   period_max_ticks=int(ticks[hist > 0].max()),
                   mixed_period_mean_ticks=float(np.average(ticks, weights=hist)),
                   interval_min_seconds=float(intervals.min()),
                   interval_max_seconds=float(intervals.max()),
                   raw_sha256=hashlib.sha256((args.input/'receiver.log').read_bytes()).hexdigest())
    extrema=re.findall(r'period_ticks=(\d+)\.\.(\d+)',raw)
    summary['device_final_period_min_ticks']=int(extrema[-1][0])
    summary['device_final_period_max_ticks']=int(extrema[-1][1])
    events=[]
    for prev,current in zip(records,records[1:]):
        if current['outside']!=prev['outside'] or current['period_bad']!=prev['period_bad']:
            events.append({'elapsed_seconds':(current['time_us']-a['time_us'])/1e6,
                           'outside_delta':current['outside']-prev['outside'],
                           'period_bad_delta':current['period_bad']-prev['period_bad']})
    summary['period_events']=events
    cumulative_probability=np.cumsum(hist)/hist.sum()
    summary['mixed_period_quantiles_ticks']={str(q):int(ticks[np.searchsorted(cumulative_probability,q)])
                                             for q in [.01,.5,.99]}
    summary['command_window_min']=commands.min(axis=0).tolist()
    summary['command_window_max']=commands.max(axis=0).tolist()
    shifted=[{'elapsed_seconds':float(time[i+1]),'commands':row.tolist()}
             for i,row in enumerate(commands) if not np.array_equal(row,[1,10,10,10])]
    summary['non_nominal_command_windows']=shifted
    summary['passed'] = (not any(deltas.values()) and frames == int(commands.sum()) and
                         np.array_equal(commands.sum(axis=0), [600, 6000, 6000, 6000]) and
                         len(records) == 601 and np.all((intervals > .95) & (intervals < 1.05)) and
                         599.9 <= elapsed <= 600.1 and not outside)
    (args.output/'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    (args.output/'manifest.json').write_bytes((args.input/'manifest.json').read_bytes())
    with (args.output/'statistics.csv').open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['elapsed_s','frames_total','frames_delta','cmd01','cmd02','cmd03','cmd04',*errors])
        for i, r in enumerate(records):
            writer.writerow([time[i],r['frames']-a['frames'],0 if not i else r['frames']-records[i-1]['frames'],
                             *r['cmd'],*[r[k]-a[k] for k in errors]])
    with (args.output/'period_histogram.csv').open('w', newline='', encoding='utf-8-sig') as f:
        writer=csv.writer(f)
        writer.writerow(['capture_ticks','period_us_nominal_80MHz','count','fraction'])
        writer.writerows(zip(ticks,ticks*.0125,hist,hist/hist.sum()))
    with (args.output/'period_over_time.csv').open('w',newline='',encoding='utf-8-sig') as f:
        writer=csv.writer(f)
        writer.writerow(['elapsed_s',*[f'ticks_{t}' for t in ticks],'outside'])
        for i,r in enumerate(records[1:],1):
            writer.writerow([time[i],*(np.array(r['hist'])-np.array(records[i-1]['hist'])),
                             r['outside']-records[i-1]['outside']])
    plt.rcParams.update({'font.sans-serif':['Microsoft YaHei','DejaVu Sans'],
                         'axes.unicode_minus':False,'font.size':10,'axes.spines.top':False,
                         'axes.spines.right':False,'figure.dpi':130,'savefig.dpi':180})
    colors = ['#2878a5','#e49735','#388b6c','#875aa2']
    fig, axes = plt.subplots(2,2,figsize=(12,7),layout='constrained')
    for i, ax in enumerate(axes.flat):
        ax.step(time[1:], commands[:,i],where='mid',color=colors[i],lw=1.3)
        target = 1 if i == 0 else 10
        ax.axhline(target,color='#555555',ls='--',lw=.8,label=f'目标 {target} 帧/窗口')
        ax.set(xlabel='ESP32 设备经过时间 / s',ylabel='有效帧 / 日志窗口',
               title=f'命令 0x0{i+1} · 共 {commands[:,i].sum()} 帧',ylim=(0,target+2))
        ax.grid(alpha=.2);ax.legend(loc='lower right',fontsize=8)
    fig.suptitle('正常业务帧负载：四种命令接收数量',fontsize=15)
    fig.savefig(args.output/'01_frame_rates.png');plt.close(fig)
    fig, axes=plt.subplots(2,1,figsize=(12,7),layout='constrained')
    cumulative=np.array([r['frames']-a['frames'] for r in records])
    axes[0].plot(time,31*time,'--',color='#e49735',lw=2,label='31 帧/s 参考线')
    axes[0].plot(time,cumulative,color='#2878a5',lw=1.2,label='实测有效帧累计')
    axes[0].set(ylabel='有效帧数',title=f'{elapsed:.3f} 秒内接收 {frames:,} 帧')
    axes[0].legend();axes[0].grid(alpha=.2)
    residual=cumulative-31*time
    axes[1].plot(time,residual,color='#388b6c',lw=.9)
    axes[1].set(xlabel='ESP32 设备经过时间 / s',ylabel='累计帧数 − 31 × 时间 / 帧',
                title='累计帧数与标称速率的差（包含日志分窗影响）')
    axes[1].grid(alpha=.2)
    fig.savefig(args.output/'02_cumulative_frames.png');plt.close(fig)
    labels=['序号缺口','重复帧','CRC8','CRC16','格式','停止位','异常周期','环形队列溢出','负载校验']
    fig,ax=plt.subplots(figsize=(12,4.5),layout='constrained')
    ax.bar(np.arange(len(errors)),list(deltas.values()),color='#b34b46',width=.6)
    for i,k in enumerate(errors):ax.text(i,deltas[k]+.04,str(deltas[k]),ha='center')
    ax.set_xticks(np.arange(len(errors)),labels,rotation=15)
    ax.set(ylabel='测试区间新增次数',ylim=(0,max(1,max(deltas.values())*1.2)),
           title='接收端错误统计：使用区间差值，保留启动前累计值')
    ax.grid(axis='y',alpha=.2)
    fig.savefig(args.output/'03_errors.png');plt.close(fig)
    fig,ax=plt.subplots(figsize=(12,5),layout='constrained')
    ax.bar(ticks,hist/hist.sum()*100,color='#2878a5',width=.85,label='实测单周期分布')
    ax.axvline(80000000/30060,color='#e49735',ls='--',label='30060 Hz 标称周期')
    ax.axvline(80000000/29940,color='#388b6c',ls='--',label='29940 Hz 标称周期')
    ax.set(xlabel='ESP32 捕获计数 / 周期（标称 80 MHz，1 计数 = 12.5 ns）',
           ylabel='占图内周期的比例 / %',title=f'混合数据流单周期分布 · 图内 {int(hist.sum()):,} 个，范围外 {outside} 个')
    ax.legend();ax.grid(axis='y',alpha=.2)
    fig.savefig(args.output/'04_period_histogram.png');plt.close(fig)
    fig,ax=plt.subplots(figsize=(12,4.5),layout='constrained')
    cumulative_hist=np.array([r['hist'] for r in records],dtype=np.int64)
    bins=np.diff(cumulative_hist,axis=0)
    image=ax.pcolormesh(time[1:],ticks,bins.T,cmap='Blues',shading='nearest')
    ax.set(xlabel='ESP32 设备经过时间 / s',ylabel='单周期捕获计数',title='单周期分布随时间的变化（两频点与切换周期混合）')
    fig.colorbar(image,ax=ax,label='每个日志窗口的周期数')
    fig.savefig(args.output/'05_period_over_time.png');plt.close(fig)
    fig,ax=plt.subplots(figsize=(12,4.5),layout='constrained')
    ax.step(time,[r['outside']-a['outside'] for r in records],where='post',
            color='#b34b46',label='直方图范围外周期累计')
    ax.step(time,[r['period_bad']-a['period_bad'] for r in records],where='post',
            color='#e49735',ls='--',label='20～40 kHz 范围外周期累计')
    ax.set(xlabel='ESP32 设备经过时间 / s',ylabel='区间累计次数',title='异常周期事件时间线')
    ax.legend();ax.grid(alpha=.2)
    fig.savefig(args.output/'06_period_events.png');plt.close(fig)
    before=(args.input/'sender_before.log').read_text(encoding='utf-8-sig')
    after=(args.input/'sender_after.log').read_text(encoding='utf-8-sig')
    def sender(text):
        lines=re.search(r'20000678 = ([0-9A-F ]+)\s+20000688 = ([0-9A-F ]+)',text)
        return [int(x,16) for x in (lines[1]+' '+lines[2]).split()]
    s0,s1=sender(before),sender(after)
    sender_names=['提交帧数','队列满','DMA 块数','DMA 错误','补充缓冲区延迟','标称定时器频率','不连续计数']
    sender_rows='\n'.join(f'| {name} | {x} | {y} | {y-x} |' for name,x,y in zip(sender_names,s0,s1))
    error_rows='\n'.join(f'| {name} | {a[k]} | {b[k]} | {deltas[k]} |' for name,k in zip(labels,errors))
    manifest=json.loads((args.input/'manifest.json').read_text())
    bound=(1-math.exp(math.log(.05)/frames))*100
    status='满足本次基线验收条件' if summary['passed'] else '存在未满足的基线验收条件'
    business_ok=not any(deltas[k] for k in errors if k!='period_bad') and frames==18600
    md=f'''# L431 外部晶振方波 2FSK 稳定性测试报告

测试日期：2026-11-08　　结论：**{status}**

## 1. 结论与适用范围

当前单块 L431 与单块 ESP32-S3、固定供电和现有接线条件下，连续测量 **{elapsed:.6f} s**，
接收 **{frames:,} 个 CRC 正确的业务帧**，平均 **{frames/elapsed:.6f} 帧/s**。
测试区间内序号缺口、重复、CRC、格式、停止位、异常周期、环形队列溢出和负载模式错误的新增次数见下表。
四种命令分别收到 **{', '.join(map(str,commands.sum(axis=0)))} 帧**。
业务数据完整性检查：**{'本轮通过' if business_ok else '存在异常'}**；
异常周期/统计范围外周期：**{deltas['period_bad']} / {outside} 次**。
即使业务数据完整，只要出现异常周期，本轮严格波形基线也不标为全部通过。

本轮是独立通信程序的基线测试。L431 未运行正式 ADC、CAN、功率控制、数字串口业务和 Flash 写入；
ESP32 未运行 Wi-Fi/BLE 主业务。本结论不覆盖这些并行业务、内部 RC、多板差异、温度/电压扫描、
负载扰动、线缆变化或长期寿命。环境温度、线长、电源纹波和示波器波形没有仪器记录。

## 2. 硬件、协议和版本

| 项目 | 本次条件 |
|---|---|
| 发送端 | STM32L431RC，独立 `tests/fsk_bench` 入口 |
| 发送时钟 | HSE 12 MHz → PLL /3 ×16 /2 → 32 MHz；由源码和运行寄存器共同确认 |
| 输出实现 | TIM2 + DMA 更新 ARR、写 GPIOC BSRR；PC0 输出 |
| 接收端 | ESP32-S3 GPIO17 输入，MCPWM 上升沿捕获，标称 80 MHz |
| 接线 | PC0 → GPIO17，GND 共地；GPIO18 未使用 |
| 日志 | CH343 COM37，115200 baud |
| 调制 | 方波连续相位 2FSK：0=29940 Hz，1=30060 Hz，空闲为 1 |
| 字节 | 4800 baud，8N1，LSB first |
| 帧 | 5A5A + 长度 + seq + CRC8/MAXIM + cmd + payload + CRC16/MODBUS |
| 业务负载 | cmd01：1 Hz/11 字节；cmd02、03：10 Hz/13 字节；cmd04：10 Hz/12 字节 |
| 总负载 | 31 帧/s、391 字节/s、含起止位 3910 bit/s，标称信道占用 81.46% |
| 接收判决 | 三载波周期测频、窗口中心定时、起始沿中点估计 |
| 测试起止（电脑本地时间） | {manifest['started']} ～ {manifest['finished']} |

板上 L431 的 12584 字节镜像经 J-Link `verifybin` 校验通过。
读回 RCC：CR=`0x03030063`、CFGR=`0x0000000F`、PLLCFGR=`0x39001023`：
HSE/PLL 就绪、SYSCLK 来自 PLL、PLL 输入为 HSE，参数对应上述 32 MHz。
软件版本用 SHA-256 固定，完整列表见 `manifest.json`；固件哈希如下：

```text
L431: {manifest['files']['L431PM'+chr(92)+'build'+chr(92)+'fsk_bench'+chr(92)+'L431_FSK_BENCH.bin']}
ESP32: {manifest['files']['ESP32_INT_DET'+chr(92)+'tests'+chr(92)+'fsk_receiver'+chr(92)+'build'+chr(92)+'fsk_receiver_bench.bin']}
```

## 3. 测试方法与验收条件

1. 发送端保持现有镜像，不改变载波、业务负载和输出引脚；接收端增加时间戳、周期直方图及逐帧测试负载校验。
2. 采集前确认镜像与运行时钟。正式区间内不使用 SWD，不复位板卡，不调整接线。
3. 使用接收端设备时间界定区间。第一个完整统计样本作为基准，最后样本减基准；首个样本的 `cmd/s` 不计入区间。
4. 约 600 s 内预期接收 18600 帧，其中 cmd01/02/03/04 分别为 600/6000/6000/6000。
5. 区间内全部接收错误计数应无新增，测试负载严格按各命令索引递增、循环；不自动重启，不清除异常计数。
6. 周期直方图累计值相减，检查覆盖周期数等于捕获边沿增量，并记录统计范围外的周期数。

共保存 {len(records)} 个样本、{len(records)-1} 个完整统计间隔；间隔范围为
{intervals.min():.6f}～{intervals.max():.6f} s。串口到达时间不作为发送端帧间隔。
`seq` 是 8 位，单靠它无法识别连续丢失 256 帧；本轮同时检查时间内的总帧数、各命令数量及
CRC 正确帧的测试负载递增关系，避免仅靠序号作结论。负载检查首次有效帧锁定周期索引，此后不自动重新同步索引。

## 4. 业务接收结果

| 命令 | 预期帧数 | 实测帧数 | 平均帧率 / Hz |
|---|---:|---:|---:|
'''
    for i,n in enumerate(commands.sum(axis=0)):
        md+=f'| 0x0{i+1} | {600 if i==0 else 6000} | {n} | {n/elapsed:.6f} |\n'
    md+=f'''
每个统计窗口的帧数范围分别为 `{commands.min(axis=0).tolist()}` 至
`{commands.max(axis=0).tolist()}`。共有 {len(shifted)} 个窗口不等于 `1,10,10,10`；
首次发生于 {shifted[0]['elapsed_seconds'] if shifted else '无'} s。
完整时间与数量见 `summary.json` 的 `non_nominal_command_windows` 及 `statistics.csv`。
日志分窗可以把边界附近的一帧分到相邻窗口，应结合累计数量和序号判断，不能仅凭某一秒的 9/11 帧认定丢包。

![四种业务帧接收数量](01_frame_rates.png)

![有效帧累计与标称速率比较](02_cumulative_frames.png)

### 错误计数

| 项目 | 区间开始累计 | 区间结束累计 | 区间新增 |
|---|---:|---:|---:|
{error_rows}

启动阶段停止位错误保留在累计值中。接收端在一个正在发送的字节中途启动可能产生该错误；
本轮没有同步记录启动字节，不能将其原因视为已经证明。区间统计从接收端运行
{a['time_us']/1e6:.3f} s 后开始，不将启动阶段混入稳定运行结论。

![接收错误统计](03_errors.png)

## 5. 周期分布与时间变化

区间共捕获 **{edges:,} 个上升沿增量**，直方图包含 **{int(hist.sum()):,} 个相邻上升沿周期**，
2645～2685 计数范围外周期 **{outside} 个**。范围设置仅用于分箱，**不会丢弃边沿或改变解调器判决**。
观察到周期范围 **{summary['period_min_ticks']}～{summary['period_max_ticks']} 计数**，按标称捕获时钟换算为
**{summary['period_min_ticks']*.0125:.4f}～{summary['period_max_ticks']*.0125:.4f} μs**。
两个标称频率对应 2661.344 和 2672.011 个捕获计数。

上述范围仅针对直方图内的周期。设备最终累计最小/最大值为
**{summary['device_final_period_min_ticks']} / {summary['device_final_period_max_ticks']} 计数**，
它包含接收端启动至结束的全部数据。范围外事件发生的区间为：
`{json.dumps(events,ensure_ascii=False)}`。
范围外周期保留在 outside 计数中，不能从图中省略后宣称全部周期都正常。

![单载波周期直方图](04_period_histogram.png)

![周期分布随时间变化](05_period_over_time.png)

![异常周期事件时间线](06_period_events.png)

以上是两种载波、切频过渡和抖动混合后的测量，不能把整体极差直接称为某一个频点的抖动。
图中频率参考依赖 ESP32 标称 80 MHz 时基；未校准 ESP32 时钟，因此不能据此给 L431 绝对频率出具 ppm 精度结论。
捕获周期包括发送端定时/DMA、电气传输及接收端捕获误差，不能仅凭本图确定抖动来源。

## 6. 发送端诊断

| 项目 | 测试前读数 | 测试后读数 | 差值 |
|---|---:|---:|---:|
{sender_rows}

发送端快照间隔包含接收区间前后准备时间，因此提交帧数不直接与 18600 比较。
SWD 连接、镜像读取和内存访问发生在接收区间之外；它们可能影响 DMA 补充时限。
快照中已有的延迟/不连续计数不能删掉，前后差值也不能在没有同步采样的情况下全部归因于正常运行或全部归因于调试。
本轮连续接收区间中的数据完整性由接收统计独立确认。

## 7. 结论强度与后续

本轮观察到的序号缺口率为 {deltas['missing_mod256']}/{frames}；这不是直接测得的原始比特误码率。
若 {frames} 帧无丢失，且额外假定每帧丢失独立、概率恒定，零失败样本的单侧 95% 二项模型上限约为
{bound:.4f}%。该模型不覆盖突发干扰、温漂和系统性故障，也不是产品可靠性保证。

后续优先：正式 ADC/CAN/功率控制及数字信道并行；实际 Flash 擦写过程；长时间热机；
多块 L431；规定供电和线缆范围；固定输出单频时使用已知精度仪器测绝对频率、占空比和电平。
内部 RC 切换应单独建立相同基线，不能复用本次 HSE 结论。

## 8. 数据与复现

- `statistics.csv`：可追溯的每秒统计，首行只作基准，后续 600 行构成区间。
- `summary.json`：区间汇总及验收结果。
- `period_histogram.csv`、`period_over_time.csv`：周期分布与每秒分箱数据，支持复核统计图。
- `manifest.json`：代码和固件 SHA-256。
- 原始串口与 J-Link 日志保存在 `L431PM/build/fsk_stability_20261108/`（构建目录，不提交日志）。
- 串口原始日志 SHA-256：`{summary['raw_sha256']}`。

工作区根目录采集命令：

```powershell
E:/miniconda/envs/py310/python.exe ESP32_INT_DET/tests/fsk_receiver/capture_stability.py --port COM37 --seconds 600 --output L431PM/build/fsk_stability_20261108
```

采集脚本不复位板卡。复现时先确认端口、相同固件和时钟，保存独立输出目录；
分析脚本需要 `sender_before.log`、`sender_after.log`，并按当前验收计划检查 600 s 数据。
'''
    (args.output/'报告.md').write_text(md,encoding='utf-8')
    # Self-contained HTML embeds images and renders tables for portable review.
    import base64
    import markdown
    body=markdown.markdown(md,extensions=['tables','fenced_code'])
    for image_path in args.output.glob('*.png'):
        encoded=base64.b64encode(image_path.read_bytes()).decode()
        body=body.replace(f'src="{image_path.name}"',f'src="data:image/png;base64,{encoded}"')
    (args.output/'报告.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<title>L431 外部晶振 2FSK 稳定性报告</title><style>body{max-width:1100px;margin:40px auto;'
        'padding:0 24px;color:#20303c;font:16px/1.7 "Microsoft YaHei",sans-serif}pre{white-space:pre-wrap;'
        'font:14px/1.5 Consolas,monospace;background:#f3f5f7;padding:16px;overflow-wrap:anywhere}'
        'img{width:100%}table{border-collapse:collapse;width:100%;font-size:14px}'
        'td,th{padding:9px 12px;border-bottom:1px solid #dce2e6;text-align:left}th{background:#edf2f5}'
        'h1,h2,h3{color:#173b53}h2{margin-top:40px}@media print{img,table{break-inside:avoid}}</style>'
        +body+'</html>',encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
