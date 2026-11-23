# 比赛业务实板验收

`run.py`运行正式ESP固件，复用`canCheckin`的`CanDevice`及服务器CLI的`CliServer`，同时采集COM37的100Hz控制帧。固定使用USB-CAN的CAN2、500 kbit/s；通道在Python接口中为1。

总线上使用真实ESP和真实L431；枪管及两块装甲板由分析仪模拟，与当前比赛配置一致。运行前必须移除真实枪管和装甲板，电管输出无动力负载。脚本先被动检查已有枪管/装甲板回复，发现后终止，不尝试覆盖真实节点。该检查不能替代人工确认没有沉默节点。

脚本不模拟任何电管回复，不伪造电管ACK；缺少真实L431回复或配置未落实时，对应项保留失败。受击、射击和装甲枚举结果只证明ESP解析及业务处理，不能证明真实传感器检测性能。串口零输出检查证明发送字段，不证明参赛底盘实际停车。

```powershell
# 先烧录与mode对应的正式版本；bind必须是ESP配置的当前服务器IP
python tests/match_acceptance/run.py --bind 10.154.226.216 --mode 0 --hold 300 --out logs/match_acceptance/normal
python tests/match_acceptance/run.py --bind 10.154.226.216 --mode 1 --hold 300 --out logs/match_acceptance/emergency
```

`summary.json`记录逐项结果、UART统计、CAN计数、镜像SHA256；`raw.jsonl`保存CAN发送/接收与UDP收发。最新版还保存UART原始字节。退出码1表示存在未通过项，不能仅看进程是否运行结束。

```powershell
python tests/match_acceptance/analyze.py logs/match_acceptance/normal
```

离线分析保存`analysis.json`：复核UART原始帧CRC/序号，统计应用ACK、UDP到达间隔、分析仪硬件时间戳下的CAN轮询间隔，并列出真实电管参数写入/ACK及输出状态变化。输出命令按mask、value、sequence匹配ACK；成功与否仍需查看ACK的result和新鲜331状态，单纯找到对应序号不足以认定动作成功。

装甲板频率按查询 ID 分开检查：两板稳定在线时 `0x134`、`0x144` 各约 10 Hz（每条约间隔 100 ms），只剩一板时其查询仍为 10 Hz。统计频率时将枚举和掉线恢复段与稳定窗口分开。

射击查询补回检查等待最多0.8秒观察热量增加，覆盖100ms查询周期和PC上的UDP批量到达；该时间仅供测试脚本观察，没有改变正式固件的发送周期或比赛处理。

```powershell
python tests/match_acceptance/traffic.py logs/match_acceptance/normal --start 35 --end 85
```

`traffic.json`按所选时间窗口统计CAN收发总量、未计位填充的带宽估计、统一按每帧135bit估算的保守占用，并按下次查询到达前是否收到回复统计电管周期查询。USB-CAN注入的TX仅表示适配器接收成功；真实ESP请求和L431回复使用分析仪RX记录。硬件时间戳的回复间隔包括请求帧时长与总线仲裁，不是MCU函数执行时间。

测试覆盖：登记及真实手柄MAC、两板枚举及在线位图、受击ACK和去重、其他目标命令忽略、START/END、设置HP及禁止复活、超热处罚/应急旁路、累计射击查询补回、0HP控制量归零、START10秒间隔及事务重放、持续运行及100Hz串口CRC/序号。供电开关只有收到真实电管ACK后才能认定协议执行，输出电压仍需另行测量。过流和功率积分带载测试不在该脚本中。
