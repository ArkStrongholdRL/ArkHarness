# Master-Wolf 6-243

这是 [Master-Wolf](https://github.com/yytpkyi/Master-Wolf/tree/6a8cc056b9575d9f62a83dad28e0dc91cc8dcd97) 的可选本地适配器，只支持公开的 `wolf6-243.pt` 推理权重。适用范围为复奏、单人难度 20 和联机终极模拟。请先在自选编队放入莫菲丝（三技能）和维什戴尔（二技能）。

## 安装

如需和 6.4-328 共存或使用 [243 ONNX](https://github.com/yytpkyi/Master-Wolf/releases/tag/wolf6-243-onnx-v1)，请改按 [两版安装说明](../wolf328/README.md) 操作。原有 PyTorch 安装可以继续使用。启用 `WOLF243_ONNX` 需要新版推理脚本。

先按 ArkHarness 的说明安装标准依赖、静态资源和默认阵型资源。以下命令从 ArkHarness 根目录执行，以 Windows PowerShell 为例。需要 Python 3.11、Git、Node.js 22 或 24，以及稳定版 Rust 工具链和本机链接器。建议使用较短的安装路径。首次构建会下载上游依赖并编译。

```powershell
git clone --filter=blob:none --no-checkout https://github.com/yytpkyi/Master-Wolf.git models/master-wolf
git -C models/master-wolf sparse-checkout set --no-cone /engine243/ /wolf/ /architecture.json /requirements.txt /wolf6-243.pt /NOTICE.md /upstream/
git -C models/master-wolf checkout --detach 6a8cc056b9575d9f62a83dad28e0dc91cc8dcd97
Set-Location models/master-wolf
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe engine243/build.py
.\.venv\Scripts\python.exe engine243/check.py
Set-Location ../..
```

已有独立 Python 环境时，可在启动 ArkHarness 前设置环境变量 `WOLF243_PYTHON` 指向该环境的 Python 可执行文件。适配器会执行所选模型目录内的 `engine243/run.py`，请使用上方固定提交和可信环境。请勿把独立环境装进 ArkHarness 自带的 Python。

重启后选择 **Master-Wolf 6-243**，或设置 `live.policy` 为 `models/master-wolf/wolf6-243.pt`。只复制权重无法运行。选用其他模型时无需安装上述依赖。

## 使用边界

- Wolf 排在内置模型之后。选择「自动」指挥官时，首选和候补都只包含复奏。若联机队友已选走复奏，请协调后再开局。
- 243 使用单向上下场限制。同一准备阶段内，主动上场后不能再主动撤下，先撤下可以再上场。仍有干员可以合法上场时屏蔽结束。名额未满但无合法落点时允许结束。这一版可能会先下场再上场，实机会消耗额外操作时间。
- 换装弹窗目前按名称定位旧装备。普通和精锐「维式重锤」同时装备时，模型能区分槽位，但执行器无法按名称唯一定位。适配器按原评分顺序跳过这类替换，选择得分最高的可执行动作。待执行器支持按槽位或品质准确选择后，应移除此过滤，恢复原排名。
- 投机骰子会触发更换指挥官。243 不购买、不使用，免费奖励和补给有其他可选项时也会避开。若必须领取且只剩骰子可选，允许领取，之后可销毁。
- 待部署区满时，243 沿用训练候选，允许使用寻呼模块或对场上干员使用信标。通用适配器在这种情况下会避开寻呼模块，并限制信标目标。243 模拟器允许奖励等待腾位，实机能否完成「使用、腾位、领取」整段操作仍需验证，本文不将通用适配器的限制视为已确认的游戏规则。
- 本地子进程使用公开的 Wolf243 编码器和 PyTorch CPU 推理。运营按候选分数选择，固定顺序站位使用束宽 16。敌人数量来自预告，缺失时可用已知悬赏信息补充。仅在模板唯一时推导路线。站位使用 Wolf 模型，公共的开局、强制奖励应对与执行流程沿用 ArkHarness。
- 243 依赖历史 V3_1_1 规则和技能表，ArkHarness 当前数据为 V3_1_2。新干员、装备、地图和技能配置差异可能会导致停机或决策偏差。推理失败时不会自动切换到其他模型。
- 已用构造局面验证两种模式的推理链路。实机识别、多人时限和整局执行仍需验证。权重和依赖的许可见 [Master-Wolf 来源说明](https://github.com/yytpkyi/Master-Wolf/blob/6a8cc056b9575d9f62a83dad28e0dc91cc8dcd97/NOTICE.md)。
