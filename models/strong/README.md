# Strong v0.7.0

将上游权重放在此目录，配置 `live.policy: models/strong/distill_run02_abyss_best.pt`。

[Strong 适配器](../../harness/adapters/strong.py) 使用上游的候选生成器、观测编码器和网络。在 `paths.newsim_engine` 的父目录运行 `git clone --depth 1 --branch v0.7.0 https://github.com/hyouv/strong.git hyouv-strong-v070`。权重从 [v0.7.0 Release](https://github.com/hyouv/strong/releases/tag/v0.7.0) 获取。存档在 `logs/live/strong/`。
