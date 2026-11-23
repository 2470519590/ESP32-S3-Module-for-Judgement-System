# 通信自检台架

仅用于 ESP32 + 无负载 L431 + USB-CAN，不允许真实枪管/装甲板与模拟节点共存。电管回复来自真实 L431；模拟两个装甲板和一个枪管。

`prepare.py` 在忽略的 `build/stress_sources/main` 中生成测试副本，复用 CAN 发送诊断工程。独立镜像提供 UDP5010 的 `BUTTON 0/1/-1`（松开/按下/真实GPIO），以及内部灯色和暂停状态观测。正式源码不包含远程触发入口。

加载 ESP-IDF 环境后，在 ESP 项目根目录：

```powershell
python tests/selftest_bench/prepare.py
idf.py -C tests/can_wifi_stress -B "$PWD/build/can_wifi_stress" -D "SDKCONFIG=$PWD/build/stress_sources/sdkconfig" build
# 烧录 build/can_wifi_stress/flash_args，再运行：
python tests/selftest_bench/run.py --bind <电脑IP> --out logs/selftest_bench
```

覆盖连续长按、固定3秒窗口、检测期间灭灯、成功、枪管缺回复、第二块装甲板缺回复、恢复通信、保持按下不重触发、测试事件不补算、LED红闪及恢复。缺回复由模拟器丢弃相应回复实现，不等同真实断电测试。LED观测为RMT提交数据，不替代人眼确认LED实际发光。结束后须恢复正式 `build/flash_args`。

等待UDP诊断快照时仍持续处理CAN模拟回复和串口采集；单次请求等待2秒，未收到即明确报错。离线回归覆盖等待期间的CAN处理和超时路径，实板诊断收发仍需连接后验证。
