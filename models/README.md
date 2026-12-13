# 决策模型

`live.policy` 指定权重路径，相对路径从项目根目录解析。权重需单独准备，Git 和发布 ZIP 只包含本说明。未指定权重的新局优先从 `paths.models` 读取 Strong，缺失时使用 `paths.fallback_policy`。续跑沿用存档中的权重路径。

| 模型 | 文件 | 说明 |
| --- | --- | --- |
| Strong v0.7.0 | `distill_run02_abyss_best.pt` | [上游源码与部署](../docs/hyouv-fuzou/README.md)，按文件名选择适配器并校验摘要 |
| Lifted | `lifted.pt` | 复奏 BC，263 动作。预留文件名，当前 R4 适配器只接受 189 动作，尚不能直接启动 |
| R4 | `upper-r4-42941376.pt` | [单人规程 20](../README.md#r4-单人规程-20)，保留本地配置 `config.r4.yaml` 和适配源码 `r4-42941376-adapter-source/` |

## 权重校验

在项目根目录执行 `Get-FileHash models/*.pt -Algorithm SHA256`，按文件名核对摘要。

| 文件 | SHA-256 |
| --- | --- |
| `distill_run02_abyss_best.pt` | `bd28ad0c503fab8b85bde8fdfa4b4f419704d31aa0ecce0b2c632011a35cc6ac` |
| `lifted.pt` | `036c55ba599611a670e5e4cd43f8295fe362e094df7ec66ebc75fae4a3a8b800` |
| `upper-r4-42941376.pt` | `9778ef888bf94061fd2353301c9c578675aa1556a7f5f2c53d1c9cdb121db87b` |
