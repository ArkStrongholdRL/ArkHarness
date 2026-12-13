# 权重与推理文件

`config.yaml` 中的 `live.policy` 选择实机策略，`paths.models` 指向模型目录。除已纳入版本控制的 Mixed BC 权重外，下表中的模型文件需要在本地准备。

| 用途 | 文件 | 说明 |
| --- | --- | --- |
| Strong v0.7.0 | `distill_run02_abyss_best.pt` | [上游源码与部署](../docs/hyouv-fuzou/README.md)，按文件名选择适配器并校验摘要 |
| R4 | `upper-r4-42941376.pt` | [环境和启动](../README.md#r4-单人规程-20)，本地适配源码在 `r4-42941376-adapter-source/` |
| Mixed BC | `r4-five-route-mixed-bc.pt` | 保留已有配置引用的相对路径 |
| PPO | `P14-model-81M.pt` | 未指定权重的新局优先查找此文件，缺失时读取 `paths.fallback_policy` |
| 首领布阵 | `layout_gen_v4.pt`、`layout_scorer_v5.pt` | 与 `layout_gen_infer.py`、`layout_scorer_infer.py` 放在一起 |
| 辅助识别 | `board-occupancy/`、`piece-identity/` | 按使用的识别模块准备 |

## 本地归档

`archive/ppo/` 保存旧策略，`archive/layout/` 保存旧布阵权重，`archive/checksums/` 保存原始校验清单，`archive/downloads/` 保存未完成下载。清单中的文件名对应归档前的目录。

旧存档会记录权重的绝对路径。归档 `upper-20000034.pt` 时，可在项目根目录保留指向 `archive/ppo/upper-20000034.pt` 的硬链接，兼容旧存档。覆盖任一路径的文件内容都会影响另一处。
