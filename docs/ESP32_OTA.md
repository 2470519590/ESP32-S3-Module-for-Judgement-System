# ESP32 固件 OTA

电脑通过局域网发现 ESP32，按哈希序列号选板。ESP32 收到认证维护指令后，从电脑临时开启的 HTTPS 服务拉取签名固件。固件写入非运行槽，使用 ESP-IDF 的签名校验和首启回退。比赛 UDP、CAN 协议以及控制串口不承担 OTA 指令。原生 USB 是备选维护入口。

## 新板首刷或旧板迁移

1. 在 ESP-IDF 6.0.2 终端进入 ESP32 工程。首次执行 `python host/ota_esp32.py init`，安全备份生成的 `secrets/ota`。同一批板使用同一套发行签名密钥、维护 CA 和 `control.key`。`init` 会为已存在的旧证书补建 `control.key`，不会覆盖原密钥。升级电脑需要 `control.key`、`server.pem`、`server-key.pem`，加已签名构建；不需要发行签名私钥 `signing.pem`。整个 `secrets/` 都被 Git 忽略。
2. 先读一块样板并核对同一批次 Flash：`python -m esptool --chip esp32s3 --port COM5 flash-id`。当前布局需要至少 8 MB 的 Flash 配置；4 MB 板要另配较小的槽。需要保留原配置时，可在迁移前备份 `0x9000` 起始的 24 KiB NVS。
3. 按 [README](../README.md#构建) 编译普通版，或按[应急模式](应急模式.md#开关与构建)编译应急版。`flash_esp32.cmd -p COM5` 选择默认正式普通版，`-f emergency` 选择应急版。完整构建的烧录清单写 Bootloader、分区表、基础应用及空 `otadata`，不覆盖原 NVS 所在扇区。首刷开机后，Bootloader 将 `ota_0` 记为有效基线。

| 区域 | 地址 | 大小 |
|---|---:|---:|
| `nvs` | `0x9000` | 24 KiB |
| `phy_init` | `0xF000` | 4 KiB |
| `ota_0` | `0x10000` | 2 MiB |
| `ota_1` | `0x210000` | 2 MiB |
| `otadata` | `0x410000` | 8 KiB |

正常升级只写 App。USB 救援可重刷完整固件并建立新的回退基线。普通版和应急版各编译一个 App，ESP-IDF 会自动放到另一槽。

## 升级操作

松开板载自检按钮上电，ESP32 先连 `RM_GAME1`；按住按钮上电，先连第三档 Wi-Fi `rats`。两种启动都运行比赛业务并允许 OTA。电脑连接同一 Wi-Fi，或接到与板子互通的 IPv4 局域网，再双击 `update_esp32.cmd`：

1. 用 `↑` / `↓` 按板号选板。新版显示 `OTA 已启用`。`Enter` 选普通版，`2` 选应急版，`3` 输入其他构建目录。
2. 核对目标板号、当前固件和待升级镜像，按 `1` 开始；`Esc` 返回。
3. 在同一页查看写入进度、重启确认和结果。完成后按 `Enter` 回到列表，继续选下一块板；上一块结果会保留。

安装成功会自动重启，新镜像启动比赛业务并进行试运行确认。重启期间比赛通信会短暂中断。

OTA 写入成功后，设备将最近一次连通的 Wi-Fi 档位交给新镜像。升级重启会重连原 Wi-Fi，按钮松开也不会换网；重新断电上电仍按按钮选网。首次从不支持交接的旧固件升级时，旧固件不会传递档位，串口或上位机仍可在新固件启动后核对构建哈希。

首次迁移由板上正在运行的固件处理。若旧固件要求维护模式，首次安装仍按住自检按钮重新上电后发起；新版启动确认后，后续升级不再需要这一步。

比赛期间可靠事件和命令去重记录仍会按原逻辑写 NVS，由网络任务执行，写入期间不持有裁判锁。Flash 操作仍可能影响整个芯片的实时性，实际 CAN、UART 时序需在板上测量。

选板页面每 8 秒原地刷新，`F5` 可立即重扫。新设备排在后面，离线设备留在原位，光标不会跳板。输入目录、确认和升级时暂停列表刷新。

全屏界面沿用联调 CLI 的 `prompt_toolkit`。在未安装的电脑上，可用 `py -3 -m pip install "prompt-toolkit>=3,<4"` 安装，也可用 `OTA_UI_PYTHON` 指定已有依赖的 Python 路径。缺少依赖时仍可使用手动刷新菜单。已有联调 CLI 可用 `python host/test_server_cli.py --ota` 打开同一个升级菜单。脚本模式：

```powershell
.\update_esp32.cmd list
.\update_esp32.cmd install e2738ee2686bfc0a build_ota_release
# 广播被阻断、但已知板子地址且能互访时：
.\update_esp32.cmd --ip 192.168.1.25 list
```

“上次烧录”按板号读取本机记录。使用本项目工具成功烧录 USB 或确认启动 OTA 后才写时间；失败、回退或已是目标版本时保留原记录。其他电脑或其他工具烧录过但本机无记录，显示“本机无记录”。

Windows CLI 自动从当前网卡向各自子网广播（UDP 5016）。选板后，临时 HTTPS 服务绑定到系统路由选择的本机 IP；ESP32 从认证命令的来源 IP 取包。**双方 DHCP 地址可以在两次升级之间变化**，无需写固件。重启后按相同板号重新发现；更新正在传输时换 IP 或断 Wi-Fi，重新运行升级即可。不同 AP 的客户端互相隔离时，两端需要换到能互访的网络。换路由器时可沿用 ESP32 已配置的 SSID 和密码。比赛及检录服务器地址与 OTA 无关。

设备只答复带 HMAC 的维护报文；板号用于选择设备，一次性挑战用于拒绝旧的安装命令。应用包仍独立验签。普通版和应急版互换在菜单显式确认；脚本模式加 `--switch-variant`。只有新槽确认且构建哈希匹配才报“升级成功”。`验签通过，等待试运行确认` 表示还没完成。

### USB 备用入口

正式版使用 ESP32-S3 原生 USB Serial/JTAG，UART0 保留给手柄。新版在任意启动档均可用 USB 发起安装，由 ESP32 通过 Wi-Fi 下载。下面的 IP 换成电脑在该局域网的地址：

```powershell
python host/ota_esp32.py status --com COM5
python host/ota_esp32.py install --com COM5 --build build_ota_release --bind 192.168.1.10
```

工具显示板号、版本、普通/应急类型、槽位和构建哈希，并等待目标收到 Wi-Fi IP 后才发起下载。已知板号时可加 `--serial <16位哈希序列号>`；普通版、应急版互换要显式加 `--switch-variant`。成功结果为 `OTA updated`，表示已从另一槽启动，且新应用确认、构建哈希与选中的镜像一致。`OTA_STAGED` 只表示包写入和验签完成，随后还要试运行。

设备校验维护 CA、服务名、证书有效期和镜像签名，证书校验的时间由维护工具在认证命令中提供。此配置没有烧 Secure Boot 或防降级 eFuse，仍可 USB 救援。试运行检查 NVS、TWAI 初始化和两个 OTA 入口，在连续三个 2 秒窗口内观察 CAN、Wi-Fi、控制串口、UDP 收发和下行处理的任务进展。Wi-Fi 驱动启动、串口成功写入本地控制帧即可，无需 AP、外部 CAN 应答、手柄或服务器。失败时日志打印缺失任务掩码并请求回退。共享 NVS 的数据结构需要兼容回退版；不在未确认阶段做不可逆的数据迁移。

## FTDI 台架构建

用独立目录将 UART0 临时用作维护串口。这一版不输出手柄控制帧，不部署到比赛车：

```powershell
idf.py -B build_ota_bench -D SDKCONFIG=build_ota_bench/sdkconfig -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;tests/ota/sdkconfig.bench' -D IDF_TARGET=esp32s3 -D REFEREE_EMERGENCY_MODE=0 build
.\flash_esp32.cmd -p COM5 -f build_ota_bench
```

两种 CLI 的 `install` 支持 `--expect rejected --truncate`、`--expect rejected --bad-signature`。USB 脚本在 FTDI 台架版还可用 `--expect rejected --reset-at write` 和 `--expect rollback --reset-at trial`，通过 RTS 拉 EN（瞬时复位）。看门狗故障包用独立构建目录：例如沿用正式版命令，把构建目录和 `SDKCONFIG` 改为 `build_ota_lan_fault` 下的路径，加 `-D REFEREE_OTA_TRIAL_FAULT=ON`，再用无线 `install --expect rollback` 试运行。故障包只用于验收，不用于首刷。
