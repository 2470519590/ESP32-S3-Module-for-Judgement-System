# ESP32 裁判系统主控

ESP32-S3通过CAN直接管理2个装甲板、测速枪管和L431电管，同时承担BLE手柄接收、UART0控制输出及Wi-Fi/UDP服务器通信。

## 当前接线

- CAN_TX GPIO15、CAN_RX GPIO16，外接CAN收发器，500 kbit/s。
- SW1按钮 GPIO6（H1第6脚），外部10kΩ下拉，按下高电平；长按2秒启动3秒灭灯通信自检，无需Wi-Fi，定义见`main/board_pins.h`。
- UART0 TX GPIO43、RX GPIO44，115200 8N1，100Hz手柄帧。
- 原GPIO17/18 UART1不在正式固件初始化；ESP32不再依赖L431串口。
- 独立PC0方波解调实验保留在`tests/fsk_receiver`，与主业务工程分开。

## 协议与代码

[总体通信协议](docs/总体通信协议.md)包含全部从设备ID、字段、查询周期、ACK、比赛规则、UDP与维护接口。
[文档索引](docs/README.md)；[迁移进度](records/can_master/进度.md)。

`main/referee`为CAN主控与本地比赛业务，`main/main.c`保留网络/BLE/UART0集成。
ESP32取得IP即注册；分配robot_id后持续上报，不要求任何从设备在线。
枪管、装甲板、电管分别维护健康状态。每块已分配装甲板独立按 100 ms（10 Hz）查询状态，单板与双板相同；受击仍主动上报。旧双阈值写入停止，装甲板本地P04标定保留。

上电立即默认开局，不等服务器。应急模式默认关闭，开关/独立构建/行为见[应急模式](docs/应急模式.md)；首次需同步更新支持参数08的L431。

## 构建

在ESP-IDF v6.0.2环境、ESP32-S3目标下：

```powershell
idf.py build
```

## 批量烧录 ESP32

双击项目根目录的 `flash_esp32.cmd`。默认选用 `build` 里现有的普通版产物，不重新编译。菜单会显示固件路径、镜像时间和当前 COM 口：输入序号或 `COM7` 开始；只有一个 COM 口时可直接按 Enter。烧完换下一块，按 `R` 刷新或直接输入新 COM 口；`F` 切换固件，`Q` 退出并显示汇总。

也可直接在本目录运行：

```powershell
.\flash_esp32.cmd -p COM7                    # 普通版，烧一块
.\flash_esp32.cmd -p COM7 COM12 COM14         # 普通版，依次烧三块
.\flash_esp32.cmd -f emergency -p COM7       # 应急版
.\flash_esp32.cmd -f 'D:\备份\build' -p COM7   # 手选完整构建目录
.\flash_esp32.cmd -p COM7 COM12 --dry-run     # 预览，不连接串口
```

普通版、应急版或手选构建目录均按各自的 `flasher_args.json` 烧写 bootloader、分区表和应用；首次烧新板选这类完整固件。也可以用 `-f` 选择单独的 App `.bin`，此时只写应用，目标板须已采用本项目相同的 bootloader 和分区布局。批量模式遇到单个端口烧录失败会报错并继续其余端口，最后列出失败口。默认烧录速率为 `460800`，连接不稳可试 `--baud 115200`。

脚本自动寻找已安装的 ESP-IDF Python 环境（需含 `esptool` 和 `pyserial`），可以从普通 PowerShell 或资源管理器启动。其他安装位置可加 `--python 'D:\...\python.exe'`。串口被 monitor 或其他软件占用时，先关闭对应程序。

## 一键 CAN 台架测试

CAN 总线接 **ESP32、L431 电管和 USB-CAN 分析仪**。ESP32 和电管上电，电管输出可空载，实物装甲板和枪管不用接。关闭占用分析仪的软件，双击 `test_can_esp32.cmd`。直接按 Enter 测 **30 秒**，或选 `2`（60 秒）、`3`（3 分钟）、`4`（5 分钟）。默认用分析仪 **CAN2、500 kbit/s**，运行时显示进度。脚本复用 `E:\py_proj_new\canCheckin` 的 CAN 驱动来模拟两块装甲板和枪管，无需 Wi-Fi、手柄、服务器或串口。

结束先看“测试结论”，异常行会指出具体设备和 CAN ID。枪管和每块装甲板各自目标为 **10 Hz**；电管看各 ID 的实收应答频率，查询次数可能因补发偏高。快检允许目标频率上下浮动 10%。偶发命令没有帧时显示“本轮未观测到”，不计为通信失败。明细和 `logs/can_only/` 的日志可用于排查，实际供电输出需另外测量。若用分析仪的 CAN1 口，可运行 `.\test_can_esp32.cmd --channel 1`。也可加 `--duration 60` 直接运行指定时长。

## 主机回归

主机回归（WSL/Linux，GCC+Python3）：

```sh
sh host/run_can_tests.sh
```

服务器联调工具`host/test_server_cli.py`。主机测试/构建不代表ESP32 CAN实板已验证；已有台架压力测试；当前新规则版本仍待真实从节点联调。
装甲板继续使用自己的USB-CAN工具升级，ESP32仅响应110/111维护静默。
热量、冷却、超热扣血全部由ESP本地处理，兼容现有枪管230/232；电管配置集中于`main/referee/power_config.h`。
动态功率已接入，20%HP/25%剩余热量边界已按用户授权补齐；超热改扣血，强制开关改物理双路输出。
机制风险及后续任务见[专项记录](records/can_master/业务机制风险及待办.md)，规则原件集中在[比赛规则](../docs/比赛规则/README.md)。
