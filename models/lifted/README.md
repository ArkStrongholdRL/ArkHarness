# Lifted BC

将权重放在此目录，配置 `live.policy: models/lifted/lifted.pt` 和 `live.multi: false`。本地另存的 `fuzou.pt` 是带指挥官 Adapter 的另一份权重，不参与自动选择。

[Lifted 适配器](../../harness/adapters/lifted.py) 使用 6185 维观测、263 个动作。单人规程 20 固定复奏，优先乌萨斯，其次莱塔尼亚。存档在 `logs/live/lifted/`。

需要能加载 `cmd.*` 参数的训练侧网络定义和支持 `commandActions` 的 Node 编码器。详见[共享引擎要求](../README.md#lifted-与-r4-共用引擎)。
