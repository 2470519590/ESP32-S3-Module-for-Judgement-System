# L431 方波 2FSK 解调测试

这是独立 ESP-IDF 工程，有自己的入口、sdkconfig 和 build。主业务的 `main/`、Wi-Fi、
BLE、UART0/1 业务任务及业务配置均不由本工程编译或运行。UART0 仅用于测试日志。
测试镜像会替换板上当前应用，测试结束
后烧回 ESP32 主工程即可；不执行 erase_flash，不主动擦除 NVS。

## 接线与先后顺序

仅复用 ESP32 原串口 GPIO17 输入，L431 沿用 PC0 方波输出：

| 线 | 本轮作用 |
| --- | --- |
| L431 PC0 → ESP32 GPIO17 | 2FSK 方波，ESP32 原 TX 改成输入捕获 |
| ESP32 GPIO18 | 本轮未使用，不发送数字数据 |
| GND ↔ GND | 共地 |
| ESP32 Type-C / CH343 → 电脑 | UART0 日志和烧录，115200 baud；本次识别为 COM37 |

**先烧 ESP32 接收镜像，再烧 L431 测试镜像。** ESP32 主业务固件的 GPIO17 是 TX，
不能让它与 L431 PC0 方波输出同时驱动。测试前去掉功率负载。
本工程不初始化业务 UART 驱动；GPIO17 在入口立即设置为输入。
UART0 GPIO43/44 由系统控制台使用，不要同时连接会驱动该口的底盘主控。
L431 测试与正式固件均使用 PC0，不使用 PA3/PA15。

## 线上的内容

沿用草案业务帧，不加测试命令、额外数据或异步帧：

| cmd | 负载字节 | 完整帧字节 | 发送周期 |
| --- | --- | --- | --- |
| 0x01 | 2 | 11 | 1000 ms |
| 0x02 | 4 | 13 | 100 ms |
| 0x03 | 4 | 13 | 100 ms |
| 0x04 | 3 | 12 | 100 ms |

模拟信道草案没有定义异步上报。0x05/0x06 仅数字信道预留，本轮不生成。
符号率沿用项目约定 4800 baud（替代草案的 2000），载波 29940/30060 Hz，连续相位，
空闲发送 30060 Hz。8N1、LSB first。每秒 31 帧、391 字节，即 3910 bit/s，
占 4800 bit/s 的 81.46%。帧头 5A5A、CRC8/MAXIM、CRC16/MODBUS 与正式协议相同。

测试数据不代表实测物理量，不参与本地电源控制：

- 每个 100 ms 三帧共用索引 n，从 0 递增。0x02/03 电压为 `11000+n%1000` mV；
  电流分别为 `n*37%5000`、`n*53%5000` mA。
- 0x04 允许功率 `28+n%40` W、最大缓冲 20 J、剩余缓冲 `n%21` J。
- 0x01 状态按秒循环，字段值保持在已定义编码范围内。
- 所有帧共享 uint8 seq，按实际生成顺序递增，255 后回 0。

## 构建与烧录

在 ESP-IDF 6.0.2 PowerShell 环境，进入本文件所在目录：

```powershell
idf.py -DIDF_TARGET=esp32s3 build
idf.py -p COM实际端口 flash monitor
```

`Ctrl+]` 退出 monitor。本次板子 Type-C 枚举为 CH343，日志通过 UART0 GPIO43/44、
115200 baud 输出到这根线。测试配置已经匹配；不依赖原生 USB Serial/JTAG 接口。

L431 在 `L431PM` 目录构建：

```powershell
New-Item -ItemType Directory -Force build\fsk_bench | Out-Null
& E:\GnuWin32\bin\make.exe -f tests/fsk_bench/Makefile -j4 GCC_PATH=E:/STM32CubeCLT_1.21.0/GNU-tools-for-STM32/bin all
```

测试镜像是 `L431PM/build/fsk_bench/L431_FSK_BENCH.hex`，**不是**普通
`build/L431PM.hex`。测试入口复用正式 HSE 时钟、帧编码和 TIM2/DMA 波形驱动，
不启动功率应用、ADC、CAN、UART或软件看门狗。GPIO沿用板级启动电平。
普通固件仍用原来的 `make all` 和烧录 task。

## 日志怎么看

每秒两行。`cmd/s` 按 0x01、02、03、04 顺序，稳定窗口应接近 `1,10,10,10`；
由于 USB 打印窗口与发送窗口不完全对齐，个别秒的数量可以跨窗口，关注连续总量。

- `edges`：捕获的上升沿累计数，约每秒 30000。
- `frames`：CRC及格式均正确的帧累计数，约每秒 31。
- `missing_mod256`：相邻有效帧 seq 推算缺口；`duplicate`：相邻有效帧同 seq。
  这是模 256 统计，不能精确统计连续丢失超过 255 帧，也不能区分发送端重启或乱序。
  每次测试保持发送端不复位；复位后重启接收端统计。
- `crc8/crc16/format`：校验或格式错误；`uart_stop`：解调字节停止位错误。
- `period_bad`：载波周期明显不符或漏捕获；`ring_drop`：ESP32 软件边沿环形队列溢出。
  不自动清零、不自动重启，也不通过补帧掩盖这些计数。
- `DATA`：最近四种有效报文解码内容；电压逐步递增、其他字段按上式循环。
- `period_ticks`：捕获周期最小/最大值；启动行给出计时器频率，不能直接当作微秒。

接收器使用 MCPWM 硬件上升沿时间戳，按连续三个载波周期的总时长区分 0/1，在符号中心恢复 8N1 字节，
再检查帧长度和 CRC。当前按两端晶振的绝对频率判决，不加入自动校准/自动改门限。
软件环形队列丢边沿、硬件捕获被覆盖、实际时钟偏移和线缆问题都需要实板观察。

两种频率在 80 MHz 捕获时钟下单周期只差约 11 个计数。实板单周期测量存在数个
计数的抖动，直接判位曾导致 CRC 错误和丢帧。三个周期约 100 μs，小于 4800 baud
的单符号 208.33 μs；以测量窗口中心为时间基准，并用相邻测量时刻中点估计起始沿。
接收端在发送途中启动时可能出现初始停止位错误；保留累计计数，观察稳定后是否继续增长。

## 主机回归

在工作区根目录用 WSL GCC：

```sh
gcc -std=c11 -Wall -Wextra -Werror -O2 -fsanitize=undefined \
 -IL431PM/Bsp -IL431PM/Application/Protocol -IL431PM/tests/fsk_bench \
 ESP32_INT_DET/tests/fsk_receiver/test_decode.c \
 ESP32_INT_DET/tests/fsk_receiver/main/fsk_decode.c \
 L431PM/Bsp/power_fsk.c L431PM/Application/Protocol/power_frame.c -o /tmp/test_fsk_demod
/tmp/test_fsk_demod
```

直接运行生产波形发生器，模拟真实业务周期、连续字节、计数器回绕和 ±300 ppm 时钟差，
每种情形 310 帧，并组合 ±4 个捕获计数的边沿抖动；另注入损坏帧验证 CRC 报错、重新同步和序号缺口。
这不等价于真实 ESP32 中断延迟、导线干扰或硬件解调通过。

## 连续稳定性采集

接收固件还输出 `time_us`、`payload_errors` 和 `HIST`：

- `time_us` 是 ESP32 设备时间，用于界定测试区间。
- `payload_errors` 对每个 CRC 正确的业务帧校验模拟数据公式及该命令的索引递增关系。
  首次有效帧锁定索引，此后不自动重新同步；丢失该命令帧后也会暴露索引不匹配。
- `HIST` 累计记录 2645～2685 捕获计数的单周期分布，范围外周期计入 `outside`。
  分箱范围仅影响统计，不会过滤输入边沿或改变解调。

工作区根目录运行（不复位板卡）：

```powershell
E:/miniconda/envs/py310/python.exe ESP32_INT_DET/tests/fsk_receiver/capture_stability.py --port COM37 --seconds 600 --output L431PM/build/本次测试目录
```

先记录发送端时钟、镜像校验和诊断为 `sender_before.log`；完成后记录为 `sender_after.log`。
正式采集区间内不要用 SWD，避免调试干扰。原始日志与 manifest 保存在指定目录。
`analyze_stability.py --input 输入目录 --output 报告目录` 生成中文 Markdown/独立 HTML 报告、
统计 CSV 和 PNG 图；当前验收配置是 600 秒、18600 帧。

HSI16 对照实验的发送镜像构建见 [L431 测试入口](../../../L431PM/tests/fsk_bench/README.md)。
采集时显式给出 `--clock HSI16 --sender-bin L431PM/build/fsk_hsi/L431_FSK_HSI.bin`。
零有效帧也应保存完整区间，不能据此解读 CRC=0 为无误码。
对照分析使用 `analyze_clock_comparison.py`，读取 HSE 已有汇总，不改接收门限：

```powershell
E:/miniconda/envs/py310/python.exe ESP32_INT_DET/tests/fsk_receiver/analyze_clock_comparison.py --input L431PM/build/fsk_stability_20261109_hsi --hse L431PM/records/2026-11-08_HSE_2FSK --output L431PM/records/2026-11-09_HSI16_2FSK
```

该脚本还校验当前源码重建的 `build/fsk_hse_control/L431_FSK_HSE_CONTROL.bin` 与原 HSE 基线哈希一致；
重建时将测试 Makefile 的 BUILD_DIR/TARGET 改到该独立目录，编译参数保持原样。

## 实测记录入口

### 正式电管的无线测频

保持 L431 正式固件，用独立的 ESP32 OTA 测试镜像采集。将 L431 PC0 接到 ESP32
手柄口 RX（GPIO44），两板共地。该版本停用手柄 UART0 业务并将 GPIO43 也设为输入，
以 80 MHz RMT RX DMA 连续记录高低电平宽度，再用同一个解码器处理上升沿；PCNT 同时计数。
接线期间保持测试镜像运行；切回会驱动 UART0 的正式镜像前，先拔掉 PC0 信号线。

日常测试双击工程根目录的 `test_fsk_esp32.cmd`。回车或 `1` 测 30 秒，`2` 测 60 秒，`Q` 退出。
脚本搜索同一 Wi-Fi 上的测频板，多台同时在线时按序列号选择；广播发现失败时可以输入 ESP32 的 IPv4 地址。
每轮用一行进度条显示采样进度，结束后显示载波和帧率。现场筛查按各命令帧率与标称值相差不超过 10%，
序号缺口、CRC 等各项异常计数不超过本轮标称帧数的 0.5%（30 秒约 4 次，60 秒约 9 次）。
少量异常仍显示在结果中；DMA 缓冲丢弃或 RMT 重启时，若已收到有效帧则提示重测。
可在同一窗口连续测试，交互测试默认不保存日志。只需首次准备测试镜像时执行以下构建与 OTA 命令；最后一条是需要保存原始采样时的用法：

```powershell
idf.py -B build_ota_fsk -D SDKCONFIG=build_ota_fsk/sdkconfig -D IDF_TARGET=esp32s3 -D REFEREE_FSK_OTA_BENCH=ON build
python host/ota_lan.py --ip <IP> install <序列号> build_ota_fsk --switch-variant
python tests/fsk_receiver/capture_ota.py <序列号> --ip <IP> --seconds 60 --save logs/fsk_ota/60s.json
```

`pulses` 为 PCNT 计数，`edges` 为已解析的 DMA 上升沿，两者在窗口两端可能相差尚未处理的 DMA 数据块。
`ring` 为软件环形缓冲丢失的符号数，`restarts` 为 RMT 接收因输入持续静止而重新启动的次数。
核对每条命令的帧率、序号缺口、CRC、异常周期；频点仍以 ESP32 的标称时基为参考。

### 历史测试

实测结论统一放在 [L431 records](../../../L431PM/records/README.md)：

- [初次解调验证](../../../L431PM/records/2026-11-08_HSE_2FSK/初次解调验证.md)
- [10 分钟稳定性报告](../../../L431PM/records/2026-11-08_HSE_2FSK/报告.md)
- [内部 HSI16 与外部 HSE 对照](../../../L431PM/records/2026-11-09_HSI16_2FSK/报告.md)
- [J-Link 排查](../../../L431PM/records/2026-11-08_HSE_2FSK/JLink排查.md)

分析脚本的 `--output` 应选用 `L431PM/records/<本次实验>/`，或先在 `build/` 预览；
不要将实验报告生成到 `docs/`。本 README 只维护测试方法和日志字段。
