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
python host/ota_esp32.py init
idf.py -B build_ota_release -D SDKCONFIG=build_ota_release/sdkconfig -D IDF_TARGET=esp32s3 -D REFEREE_EMERGENCY_MODE=0 build
```

固件版本统一写在 `version.txt`，当前为 `V1.0.0`。版本随应用镜像烧入每块 ESP32；上电后 USB 控制台打印 `Firmware version: V1.0.0`。CAN 可查询主控的固件版本和哈希序列号，见[版本与序列号协议](docs/总体通信协议.md#21-esp32-固件版本与哈希序列号)。

## 批量烧录 ESP32

双击项目根目录的 `flash_esp32.cmd`。默认选用 `build_ota_release` 中现有的普通版产物，不重新编译。菜单会显示固件路径、镜像时间和当前 COM 口：输入序号或 `COM7` 开始；只有一个 COM 口时可直接按 Enter。烧完换下一块，按 `R` 刷新或直接输入新 COM 口；`F` 切换固件，`Q` 退出并显示汇总。

也可直接在本目录运行：

```powershell
.\flash_esp32.cmd -p COM7                    # 普通版，烧一块
.\flash_esp32.cmd -p COM7 COM12 COM14         # 普通版，依次烧三块
.\flash_esp32.cmd -f emergency -p COM7       # 应急版
.\flash_esp32.cmd -f 'D:\备份\build' -p COM7   # 手选完整构建目录
.\flash_esp32.cmd -p COM7 COM12 --dry-run     # 预览，不连接串口
```

普通版、应急版或手选构建目录均按各自的 `flasher_args.json` 烧写完整固件，适用于首刷、OTA 迁移和 USB 救援。已迁移的板子日常更新请用 [ESP32 OTA](docs/ESP32_OTA.md)，由 ESP-IDF 选择非运行槽。批量模式遇到单个端口烧录失败会继续其余端口，最后列出失败口。默认速率 `460800`，连接不稳可试 `--baud 115200`。

**L431 电管串口版：** 双击 `flash_l431_power_uart.cmd`，先从当前源码构建，再烧录与 VS Code 共用的 `L431PM/build/L431PM.hex`。按 `1` 烧录，换板后继续按 `1`，按 `Q` 退出。`--once` 只烧一次，`--check` 构建并检查路径，不连接探针。

已运行新版无线 OTA 固件的板子，联网后双击 `update_esp32.cmd` 扫描、选板、选包并升级，无需填写电脑 IP 或接串口。仍带维护模式限制的旧固件，按其原有入口完成首次迁移。

松开板载自检按钮上电，先连 `GAME_1`；按住按钮上电，先连第三档 `rats`。两种启动均运行比赛业务并允许 OTA。支持 Wi-Fi 档位交接的镜像执行 OTA 后，重启会重连升级前的网络。比赛档服务器为 `192.168.1.3:5005`，检录档服务器为 `10.154.226.216:5005`。OTA 发现与下载独立于比赛服务器。

脚本自动寻找已安装的 ESP-IDF Python 环境（需含 `esptool` 和 `pyserial`），可以从普通 PowerShell 或资源管理器启动。其他安装位置可加 `--python 'D:\...\python.exe'`。串口被 monitor 或其他软件占用时，先关闭对应程序。

## 一键测试 ESP32

现场逐车检查用 [整车在线诊断](docs/整车在线诊断.md)：双击 `diagnose_esp32.cmd`，选车后按 `1` 开始实时统计或按 `T` 做 3 秒自检。

电管 PC0 模拟信道测试：双击 `test_fsk_esp32.cmd`，按提示接入已刷 RMT DMA 测试版的 ESP32 和 Wi-Fi，回车测 30 秒或选 `2` 测 60 秒。见 [无线测频用法](tests/fsk_receiver/README.md#正式电管的无线测频)。

双击 `test_can_esp32.cmd`，先选 `[1] 有线 CAN` 或 `[2] 无线固件核验`。结果按序列号打印，不保存日志。

**无线固件核验：** PC 和 ESP32 在可互访的 IPv4 局域网，板子已装无线 OTA。按 Enter 自动搜索并复核前两次扫描发现的板；第二次才出现的板会在同一轮复核。比较固件版本、构建哈希、普通/应急类型和已确认槽状态。默认用 `build_ota_release` 和 `build_ota_emergency` 做参考。可用 `./test_can_esp32.cmd wireless --serial E2738EE2686BFC0A` 指定应到场的板号，防止未上电的板漏计；`--serial` 和参考构建参数 `--build` 均可重复。无线核验只读，整机 CAN 业务用有线模式验收。

**有线 CAN：** 每条测试总线只接一台 ESP32。预期版本来自 `version.txt`，可用 `wired --version` 指定；`wired --serial` 可指定板号，之前的直接传参用法仍适用。通过需要 `0x4E5` 联合身份回复，单独读到版本和板号不算通过。老 ESP32 固件可先走 OTA 更新应用。

CAN 总线接 **ESP32、L431 电管和 USB-CAN 分析仪**。ESP32 和电管上电，电管输出可空载，实物装甲板和枪管不用接。关闭占用分析仪的软件，双击 `test_can_esp32.cmd`。直接按 Enter 测 **30 秒**，或选 `2`（60 秒）、`3`（3 分钟）、`4`（5 分钟）。默认用分析仪 **CAN2、500 kbit/s**，运行时显示进度。脚本复用 `E:\py_proj_new\canCheckin` 的 CAN 驱动来模拟两块装甲板和枪管，无需 Wi-Fi、手柄、服务器或串口。

选完档位后立即显示本轮编号、开始时间和分析仪连接状态，随后显示进度。每轮会查询并显示 ESP32 固件版本和哈希序列号；没有回复会显示“未收到”。结束时标明本轮编号，只列通过结论或失败项，不保存日志。看到“等待开始第 N 轮”表示上一轮已结束，下一轮尚未开始。可以在同一窗口继续测试，按 `Q` 加回车退出。枪管和每块装甲板各自目标为 **10 Hz**；电管按各 ID 的实收应答频率检查，允许目标频率上下浮动 10%。若用分析仪的 CAN1 口，可运行 `.\test_can_esp32.cmd --channel 1`。加 `--duration 60` 可单独运行一轮指定时长的测试。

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
