# ESP32 开发与测试记录

## ESP32 OTA

- [单板签名升级与回退验收](OTA_单板验收_20261123.md)

## CAN 主控迁移

- [真实裁判系统4分钟观察](can_master/真实裁判系统4分钟观察_20261115.md)：真实两装甲/枪管/电管，周期收发、枚举空档、枪管事件和控制串口。
- [自检离线使用与枪管灯效](can_master/自检离线使用与枪管灯效_20261115.md)：无需Wi-Fi、3秒检测及三档统一自动灯效。
- [异步发送与按钮通信自检](can_master/异步发送与通信自检_20261112.md)：L431非阻塞发送、自检暂停恢复和台架结果。
- [ESP查询缺发排查](can_master/ESP查询缺发排查_20261112.md)：MCU提交与总线帧对账、单次发送仲裁丢帧及原频率只读查询补回。
- [CAN负载与发送仲裁优化](can_master/CAN发送仲裁优化_20261112.md)：周期负载、丢回复根因及保持原频率的驱动对照。
- [2026-11-12补焊后业务复验](can_master/补焊后业务复验_20261112.md)：真实电管参数、模式、输出状态及两种模式持续运行。
- [2026-11-12原比赛业务验收](can_master/比赛业务验收_20261112.md)：补焊前正常/应急业务及L431外部发送故障证据。
- [进度与后续实板验证](can_master/进度.md)
- [业务机制风险及待办](can_master/业务机制风险及待办.md)

## Wi-Fi / CAN 并发压力测试

- [测试计划](can_wifi_stress/压力测试计划.md)
- [就绪检查](can_wifi_stress/就绪检查.md)
- [首次自动测试与TWAI断言证据](can_wifi_stress/首次自动测试.md)
- [TWAI发送竞态排查](can_wifi_stress/TWAI发送竞态排查.md)
- [正式业务负载5分钟](can_wifi_stress/业务负载5分钟.md)
- [CAN接收余量与停止极限测试](can_wifi_stress/CAN接收余量.md)

## 历史 UART 架构

- [开发计划](legacy_uart/开发计划书.md)
- [V2 迁移清单](legacy_uart/v2更新说明.md)
- [给 L431 开发者的原对接任务](legacy_uart/L431PM_对接任务提示词.md)

上述文件保留当时背景与任务，不作为当前 CAN 迁移的执行指令。

## Wi-Fi 测试

- [已有 Node1 分析报告](wifi_node1/分析报告.txt) 与 [统计图](wifi_node1/统计图.png)。
- 分析工具已放入 `host/analyze_node1.py`，输入为本工程 `logs/node1.csv`，重新运行的
  输出放入 `build/wifi_node1_analysis/`，不再在工作区根目录散落文件。

本轮 L431→ESP32 2FSK 的共同实验记录归在 [L431 records](../../L431PM/records/README.md)，
不复制第二份结论。协议与使用说明见 [docs](../docs/README.md)。
