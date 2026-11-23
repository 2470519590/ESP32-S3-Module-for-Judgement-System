# ESP查询缺发诊断

独立镜像复用`can_wifi_stress`的源码副本、诊断UDP与控制时序观测，不改变正式源文件的任务优先级和查询周期。`prepare.py`会覆盖忽略的`build/stress_sources`，用于本实验时不要同时运行其他stress构建。默认不发送额外负载。

```powershell
python tests/can_tx_diagnosis/prepare.py
# 加载ESP-IDF环境后，构建并烧录build/can_wifi_stress/flash_args
idf.py -C tests/can_wifi_stress -B "$PWD/build/can_wifi_stress" -D "SDKCONFIG=$PWD/build/stress_sources/sdkconfig" build
python tests/can_tx_diagnosis/run.py --bind 10.154.226.216 --hold 180 --out logs/match_acceptance/tx_diagnosis
python tests/can_tx_diagnosis/analyze.py logs/match_acceptance/tx_diagnosis
```

沿用台架：真实ESP/L431，无负载，分析仪模拟枪管和装甲，禁止真实枪管/装甲同时接入。程序先进入110维护静默、等待111且发送队列排空，读取起始计数；恢复业务后采集，结束再次静默并读取末计数，从而排除抓帧边界造成的差异。退出恢复正常查询。实验完成后应烧录正式`build/flash_args`，诊断镜像不作为交付固件。

UDP5010记录每类查询（300、310、330、332、334、336）的提交/入队/拒绝；TWAI的实际TX失败、仲裁丢失、总线错误及队列计数；新版本还记录查询补发及随后恢复回复的计数。`analyze.py`与同期分析仪帧数对账。

`--load-fps 500`通过批量VCI_Transmit提供ID080高优先级8字节测试流量，序号自增，发送次数与实际时长记录在raw。单帧ControlCAN调用曾使早期实验实际仅约60帧/s，故不能把那个早期实验标成500帧/s；批量版本实测提供500帧/s。注入TX代表适配器接受，不单独证明每帧获得总线ACK。

新查询补发不会把底层失败变成功：accepted_not_observed仍记录单次发送缺失，query_recovered仅表示补发后收到对应回复，不能证明收到的一定是第二次发送所触发的回复（协议无逐次序号）。任何一次回复晚到也可满足只读快照需求，不修改命令去重。
