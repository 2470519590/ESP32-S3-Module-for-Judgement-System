# Wi-Fi / CAN / 手柄并发测试

本目录是独立实板实验。方案与结果放在[records](../../records/can_wifi_stress/压力测试计划.md)。

`baseline.py`复用服务器CLI、手柄解码器和canCheckin库，只采集正式业务；正常模式提供CAN ACK。`run.py`对独立压力镜像发负载配置，同时采集三条链路，单进程独占USBCAN。

`prepare.py`将当前生产源文件复制到忽略的`build/stress_sources/main`，按唯一源码锚点加入观测和实验调用；锚点变化会报错，必须审查后更新。生产源文件与正式build不修改。生成内容需重新prepare才能包含后续源码修改。

构建（先加载本机ESP-IDF环境）：

```powershell
python tests/can_wifi_stress/prepare.py
idf.py -C tests/can_wifi_stress -B "$PWD/build/can_wifi_stress" -D "SDKCONFIG=$PWD/build/stress_sources/sdkconfig" build
```

从`build/can_wifi_stress`按生成的`flash_args`烧录，串口与芯片以现场枚举为准。正式固件恢复使用正式`build/flash_args`。不擦NVS。

测试端口：5005正式服务器；ESP 5010实验命令；PC 5011遥测接收、5012 Wi-Fi压力数据接收。Wi-Fi压力为ESP向PC发送1200字节UDP，含run与sequence，其余固定0x5A；接收端核对完整内容。此实现只覆盖Wi-Fi上行，没有实现Wi-Fi下行、双向或TCP饱和测试。

CAN压力ID：0x6E0 ESP→PC、0x6E1 PC→ESP；8字节为uint16 run、uint32 sequence、CRC16/CCITT-FALSE，小端。生产查询仍正常运行，目标总线占用须加上业务流量。

示例（地址随DHCP变化）：

```powershell
python tests/can_wifi_stress/baseline.py --bind 10.154.226.216 --duration 60 --out logs/can_wifi_stress/baseline
python tests/can_wifi_stress/run.py --bind 10.154.226.216 --esp 10.154.226.121 --stages "light:60:50:50:500000;combined:60:500:500:5000000" --out logs/can_wifi_stress/combined
```

阶段格式：名称:秒数:ESP CAN帧率:PC CAN帧率:Wi-Fi提供bit/s。停止后继续收3s，保存最终快照。run编号用于区分每档，不能复用未结束的run。统计停止升档会保留异常，固件不会自动降频或复位。Wi-Fi输出任务以10ms为批次调度，提供速率和实测速率分别报告。

手柄UART始终输出原14字节100Hz帧。时序直方图在ESP内测量，桶宽100us，最后一桶为≥25.5ms；报告最大值另有独立计数。测得的是软件入口及UART提交时间，非物理按键端到端延迟。任务保持原优先级，测试不预先绑核或提高优先级。

当前诊断构建把console路由到UART0并在app入口关闭普通日志，仅启动/异常会输出文本，便于捕获PANIC。异常期间手柄帧不可作为连续业务验收。正式镜像仍使用USB Serial/JTAG console。已复现的TWAI断言见[首次自动测试](../../records/can_wifi_stress/首次自动测试.md)，未修复前不得跳过零负载阶段直接升档。

当前适配层已切换官方复制队列驱动，`BSP_Can_Read`处为应用消费点；遥测TX完成统计依据驱动待发送数与失败数推算。原因和版本边界见[TWAI竞态排查](../../records/can_wifi_stress/TWAI发送竞态排查.md)。

## 正式业务5分钟

`business.py`用于仅ESP+分析仪的隔离台架，模拟四装甲板、枪管和电管，禁止真实从节点同时接入（会占用相同ID）。不烧录测试固件，ESP运行正式业务固件，手柄为真实BLE设备。

```powershell
python tests/can_wifi_stress/business.py --bind 10.154.226.216 --duration 300 --out logs/can_wifi_stress/business_5min
python tests/can_wifi_stress/analyze_business.py logs/can_wifi_stress/business_5min --out records/can_wifi_stress/business_5min
```

模拟身份以EE开头，执行正式120～123枚举；所有六从节点在UDP健康掩码3F中上线后开始300秒。按ESP正式查询应答状态/电压/电流/功率/能量，轮询频率由ESP控制。受击间隔为固定种子的0.18～0.32s，轮流分配四板，每10事件重复一次；检查独立事件ACK及上报数。枪管10Hz射击5s、空闲5s交替，覆盖攻击/结束事件。每2s通过服务器补血避免死亡中断受击上报，结束发送END并收尾3s；该测试不覆盖死亡/复活、掉线恢复或真实从设备电气行为。

`test_business.py`校验模拟UID片段、重复受击与ACK关联、测量报文编码。分析器记录UART标志、缺口、健康掩码、服务器事件、适配器错误和ROM启动标记。PC串口批量到达不代表片上任务调度时间，正式镜像无额外片上时序插桩；详细MCU时序仍须独立镜像测试。
