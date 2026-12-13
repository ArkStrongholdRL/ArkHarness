# R4

将权重放在此目录，配置 `live.policy: models/r4/upper-r4-42941376.pt`。本地专用配置可放在此目录的 `config.yaml`，通过 `--config models/r4/config.yaml` 选择。配置内的相对路径仍从项目根目录解析。

[本地适配器](../../harness/adapters/local/backend.py) 使用 6185 维观测、189 个动作。存档在 `logs/live/r4/`。本地 `adapter-source/` 是训练侧交付的参考源码，运行时无需安装或覆盖 Harness。
