# 资料说明

各集合保存在 `data/`，JSON 对象的 `fields` 为字段列表，`key` 为集合主键，`rows` 为记录数组。各记录值均为字符串，空串含义以各集合的说明为准。

## nodes

供电回路与设备额定负载。gateway 自身也需通电。priority 为有较高优先保障的联络点。

主键为 `id`，字段为 `id`、`kind`、`feeder`、`watts`、`zone`、`priority`。

## links

通往上游设备的有效连接，? 表示状态待证实。

主键为 `id`，字段为 `id`、`origin`、`target`、`since`、`until`、`certainty`。

## outages

incident 组是同一个经确认的共同故障。恢复时间缺失时不能视为已恢复。

主键为 `id`，字段为 `id`、`incident`、`feeder`、`start`、`end`、`cause`、`evidence`。

## battery_tests

实测量和注明的设备所在区域。疑似记录尚待复核。

主键为 `id`，字段为 `id`、`battery`、`zone`、`wh`、`time`、`state`。

## wiring

可以共享电池的接法及调拨所需时间。一个 battery 的所有节点相加不得超过最大同时负载。

主键为 `id`，字段为 `id`、`battery`、`node`、`max_watts`、`move_minutes`。

## dispatch

签收、建议和调度边界，starts 与 ends 是现场预计作用时间。

主键为 `id`，字段为 `id`、`battery`、`nodes`、`state`、`starts`、`ends`。

## drills

候选故障、实测演练和最低保障。actual 是现场确认终端在线分钟，未做演练时为空。

主键为 `id`，字段为 `id`、`incident`、`scope`、`start`、`duration`、`min_guaranteed`、`actual`、`node`。
