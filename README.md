# 居家服务联络点的共因停电与备电投放

物业供电、独立终端和服务联络中继资料。所有时间为北京时间，时长按分钟，电量 Wh，负载 W。网络边只表示终端数据从现场到本地交换点的单向可达性。UPS 设备代码和可配负载之间通过布线表连接。电池剩余量按最后一次经核实的放电计量；planned 调拨不可在到达时刻前供电。

资料均为合成记录，采用 UTF-8 编码。交换字段、标识和状态见[资料说明](docs/data.md)。

项目使用 Python 3.11.2，资料查看与检测只依赖标准库。在项目目录运行以下命令，可查看各集合的记录数，并检查字段、重复键与跨表引用。

```sh
python3 inspect_records.py
python3 -m unittest discover -s tests -v
```

共因停电与备电投放分析在 `risk/`（仅标准库），按事件发生时刻的链路拓扑、三值可达（在线/可能/失联）、右删失事件和共享负载一次性耗电口径计算：

```sh
python3 -m risk.run_analysis          # 生成 docs/analysis_report.md
python3 -I risk/run_analysis.py       # 隔离模式等价入口，不依赖当前目录
```

关键口径：关联故障只按同一 `incident` 与有证据的接线/通告认定；`end` 缺失或 `evidence=partial` 的事件按右删失单列；`certainty=?` 的链路只产生“可能可用”；同一电池的共享负载按总瓦数一次扣减，`move_minutes` 调拨途中两端均不可用；只有 `accepted` 安排与 `verified` 电量计入确定可守范围。
