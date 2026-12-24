# 决策模型

`live.policy` 指定权重路径，相对路径从项目根目录解析。源码版需准备权重，发行包已内置。设置 `live.policy: null` 时，单人新局按 Lifted、R4、Strong 的顺序从 `paths.models` 选择第一个存在的文件，多人跳过 Lifted。都不存在时使用 `paths.fallback_policy`。自动选择模式下续跑沿用最近更新的存档权重。显式指定的权重优先。

| 模型 | 文件 | 说明 |
| --- | --- | --- |
| [Lifted](lifted/README.md) | `models/lifted/lifted.pt` | 复奏 BC，单人规程 20 和联合模拟，263 动作 |
| [R4](r4/README.md) | `models/r4/upper-r4-42941376.pt` | 189 动作，本地配置和参考源码也放在 `r4/` |
| [AlphaArk v0.3.2](https://github.com/Archettto/alpha-ark/releases/tag/v0.3.2) | `models/alpha-ark/econ-v0.3.2` | 复奏，注意力经济模型、站位生成器 |
| [Strong v0.7.0](strong/README.md) | `models/strong/distill_run02_abyss_best.pt` | 使用上游候选生成与观测编码 |

项目按适配器分目录，权重和本机配置保留在本地。启动时仍识别旧配置和旧存档中的扁平权重路径，以及原来的 `models/arkguardrl/lifted.pt`。这些路径的旧文件存在时优先使用原文件。

## AlphaArk

Portable 和 Full 均已内置，默认选用 AlphaArk。源码版导出时准备项目 Python 环境、CPU 版 PyTorch、Node.js 22 或更高版本、Git、GitHub CLI 和已配置的 V3_1_1 引擎。在项目根目录执行以下命令。

```powershell
uv sync --locked --group ocr
.\.venv\Scripts\python.exe -B tools/install_alpha_ark.py
```

安装脚本将 [AlphaArk 源码](https://github.com/Archettto/alpha-ark/tree/7fe74d65d6de1d714be5e34b2bdf54d84c04758b) 放入 `.local/alpha-ark`，下载经济模型、结构文件和 `placement-v0.2.0.pt` 并校验 SHA-256，再导出 `placement.onnx`。脚本遇到旧版源码目录时会停止并保留原目录。升级前请将旧目录移到备份位置。

重启启动器，选择「AlphaArk」。命令行运行时设置 `live.policy: models/alpha-ark/econ-v0.3.2`，文件名没有扩展名。日志在 `logs/live/alpha-ark/`。

推荐个人模拟规程 20，指挥官固定复奏。开局按两组盟约的模型估值选择，自选沿用 Harness 的赤刃明霄陈、莫菲丝固定槽位和禁用规则。经济推理使用上游 JS 实现并开启 `SH_MAP_FEAT=1`。实机决策排除虚拟连线和不可见队列，跳过投机骰子的购买、补给选择、奖励领取和装备，避免触发指令替换。

普通和首领回合均使用上游网页评估的贪心站位模式。ONNX Runtime 执行生成器，NumPy 按每一步的站位计算叠层特征。已在场的召唤物保持原位。生成方案不完整或不合法时保留原站位。

升级后，旧配置和存档中的默认路径 `models/alpha-ark/econ-v0.3.0` 在读取时映射到 `econ-v0.3.2`，即便旧文件仍在。配置和存档不会被改写。独立的多指挥官权重包继续使用自己的经济权重。

[上游项目](https://github.com/Archettto/alpha-ark#许可证) 标注源码采用 GPL-3.0-or-later，模型权重和报告采用 CC BY-NC 4.0。发行包包含原始经济权重及转换后的站位生成器，仅供非商业使用。

## 引擎负责什么

MaaFW 在实机上识别界面和执行操作。Harness 把画面观测与账本转换为训练侧的对局状态。Lifted 和 R4 使用引擎中的编码器计算特征、盟约计划和合法动作，并从训练代码加载网络结构。Strong 使用自己的编码器和网络，也依赖对局状态生成候选。需要布阵预演时，Harness 在本地对局副本中比较站位，实机战斗仍由游戏完成。

## Lifted 与 R4 共用引擎

将 `paths.newsim_engine` 指向已安装 Lifted 训练侧动态上层模块的 V3_1_1 引擎。使用 2026-12-12 修正禁用盟约后的 `dynamic_plan.mjs` 和对应的 Python 网络加载器，应用训练侧 `sync_leader_geometry` 后重新运行 `python -m harness.catalog`。旧版 189 动作引擎只支持 R4。

两者均使用 6185 维观测。引擎提供 263 个动作时，R4 在校验观测布局、词表和动作偏移后截取前 189 位。Lifted 保留完整掩码。切换盟约和阵容的动作由固定计划配置关闭。复奏为被动指挥官，189–262 应由引擎标记为不可用。

Lifted 固定复奏，主盟约优先乌萨斯，其次莱塔尼亚，副盟约使用 `paired`。日志写入 `logs/live/lifted/`。单人规程 20 的普通关使用 V37 红蓝规则和固定阵容搜索，包含阿戈尔开局和双路漏怪修正。固定巨型首领使用 BOSS10（预算 16），其他首领使用蓝门布阵，优先首领伤害，同伤害时选漏怪更少的方案。第 14 回合领袖攻击和共享血池各乘 1.5，第 15 回合使用原生血池。

## 权重校验

在项目根目录执行 `Get-FileHash models/*/*.pt -Algorithm SHA256`，按文件名核对摘要。

| 文件 | SHA-256 |
| --- | --- |
| `distill_run02_abyss_best.pt` | `bd28ad0c503fab8b85bde8fdfa4b4f419704d31aa0ecce0b2c632011a35cc6ac` |
| `lifted.pt` | `036c55ba599611a670e5e4cd43f8295fe362e094df7ec66ebc75fae4a3a8b800` |
| `upper-r4-42941376.pt` | `9778ef888bf94061fd2353301c9c578675aa1556a7f5f2c53d1c9cdb121db87b` |
