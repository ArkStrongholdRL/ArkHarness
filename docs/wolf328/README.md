# Master-Wolf 6.4-328

可选的本地决策适配器，支持单人难度 20 和联机终极模拟。**只选复奏**，自选配置为莫菲丝三技能和维什戴尔二技能。联机时请先与队友确认复奏可用。模型随用户安装，不改变内置模型、默认项或自动路由。

[源码与规则](https://github.com/yytpkyi/Master-Wolf/tree/aa4b72f319f4c5758413944cfb0742cd633ab5cf/engine328) · [同条件压力复测](https://github.com/yytpkyi/Master-Wolf/tree/e20781586ca87348ec7cbb814bdcfea0e277f93a/report/ark04) · [243 原版说明](../wolf243/README.md)

## 从 243 更新或首次安装

先按 ArkHarness 的常规安装步骤准备标准资源、默认阵型和运行环境。以下 PowerShell 命令从 ArkHarness 根目录执行。另需 Python 3.11、Git、稳定版 Rust、系统链接器和 Node.js 22 或 24。建议使用短路径。请在切换版本前退出正在使用模型的进程，并保留本地修改。

以下命令同时安装两版。已有上一版文档中的精简检出时，直接复用该目录并补齐文件。保留 `engine243/`，328 需要其中的公共补丁。两个目录独立编译。

```powershell
if (!(Test-Path models/master-wolf)) {
    git clone --filter=blob:none --no-checkout https://github.com/yytpkyi/Master-Wolf.git models/master-wolf
}
Set-Location models/master-wolf
git fetch origin tag wolf6.4-328-onnx-v1
git sparse-checkout set --no-cone /engine243/ /engine328/ /onnx243/ /onnx328/ /wolf/ /architecture.json /requirements.txt /wolf6-243.pt /wolf6.4-328.pt /NOTICE.md /upstream/ /example.json /reference.json
git checkout --detach aa4b72f319f4c5758413944cfb0742cd633ab5cf
if (!(Test-Path .venv/Scripts/python.exe)) { py -3.11 -m venv .venv }
$python = (Resolve-Path .venv/Scripts/python.exe).Path
& $python engine243/build.py -j 3
& $python engine328/build.py -j 3
```

## 选择推理方式

### 使用 ONNX Runtime

将 [328 ONNX](https://github.com/yytpkyi/Master-Wolf/releases/download/wolf6.4-328-onnx-v1/wolf6.4-328-onnx-v1.zip) 与 [243 ONNX](https://github.com/yytpkyi/Master-Wolf/releases/download/wolf6-243-onnx-v1/wolf6-243-onnx-v1.zip) 分别解压到当前目录的 `graphs/328` 和 `graphs/243`，每个目录直接包含 `economy.onnx`、`placement.onnx`。保留两份 .pt 用于 ArkHarness 发现与核对模型。此路径不需要安装 PyTorch。

```powershell
& $python -m pip install "numpy>=1.24,<2" "onnxruntime>=1.19,<2"
$env:WOLF328_ONNX = (Resolve-Path graphs/328).Path
$env:WOLF243_ONNX = (Resolve-Path graphs/243).Path
& $python engine328/check.py --onnx $env:WOLF328_ONNX
& $python engine243/check.py --onnx $env:WOLF243_ONNX
Set-Location ../..
```

从同一终端启动 ArkHarness，或将上述变量保存到自己的启动脚本。两版可单独启用 ONNX。启动时核验两张图的 SHA-256、后端版本、规则与束宽。校验失败时停止，不自动切换模型。

### 使用 PyTorch

未设置对应的 `WOLF328_ONNX` 或 `WOLF243_ONNX` 时，默认沿用 PyTorch CPU。以下命令接在编译后执行。

```powershell
& $python -m pip install -r requirements.txt
& $python engine328/check.py
& $python engine243/check.py
Set-Location ../..
```

如使用其他已配置的独立解释器，分别设置 `WOLF328_PYTHON` 和 `WOLF243_PYTHON`。不要在 ArkHarness 自带 Python 中安装这些依赖。适配器会运行模型目录内的独立脚本，请核对源码来源。

重新启动后选择 **Master-Wolf 6.4-328**，或把 `live.policy` 设置为 `models/master-wolf/wolf6.4-328.pt`。原版仍为 `models/master-wolf/wolf6-243.pt`。请勿改名互换。

## 运行边界

- 243 允许同一准备阶段撤下再上场。328 常规运营期按干员 UID 禁止两个方向的反复操作。还有常规合法上场动作时屏蔽结束。收到结束后进入 2A 补员，只允许用可见手牌填补有合法落点的空位。已撤下的干员此时可回场，不再买卖或撤下。补员期间仍遵守 ArkHarness 原有的时限和紧急结束规则。
- 328 会随对局保存当轮补员阶段、已确认的上下场 UID 和待核对的移动。同一局、同一回合继续时，先核对移动目标区域再更新限制。已经进入补员的对局会继续补员或结束。换局、换回合或模型不匹配时清空这些记录。旧存档缺少这段历史，首次恢复无法还原当轮已执行的操作。
- 两版均按固定顺序、束宽 16 决定站位，使用可见敌人预告，必要时采用已知悬赏。路线模板不唯一时不猜路线。保留投机骰子限制、满手免费招募腾位和同名装备换装保护。满手使用寻呼模块、信标的限制与上游执行能力见 [243 使用边界](../wolf243/README.md#使用边界)。
- 换装按可见手牌、装备栏和完整棋盘 UID 查找。无法区分普通与精锐同名装备时跳过该候选。出售只能使用公共编号覆盖的目标，超出范围时按原分数顺序继续选。未改动公共动作编号。
- 同引擎、同养成、同种子各 1,024 局压力模拟中，243 → 328 的局均同回合同 UID 撤下再上场由 22.48 降为 0.63，核心通关率由 45.51% 变为 44.34%。实机耗时和胜率尚需验证。模型基于 V3_1_1，ArkHarness 使用 V3_1_2，新增或变更的对象可能无法匹配。阿米娅、歌利亚等被动开局尚未验证，本适配器不开放。
