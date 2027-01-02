# 决策模型

可选的 [Master-Wolf 6-243](../docs/wolf243/README.md) 需要单独安装。支持复奏、单人 20 与联机终极模拟，使用固定顺序和束宽 16 的站位网络。

`live.policy` 指定权重路径，相对路径从项目根目录解析。默认使用 [AlphaArk v0.3.2](https://github.com/Archettto/alpha-ark/releases/tag/v0.3.2)，路径是 `models/alpha-ark/econ-v0.3.2`。发行包已内置，源码版需准备权重。设置 `live.policy: null` 时也使用它。自动选择模式下续跑沿用最近更新的存档权重。

Lifted、复奏、R4 和 Strong 已移除。旧配置仍指向这些权重时，程序会提示改用 AlphaArk。它们的旧存档不能再用本地模型续跑。需要旧模型时请使用 v0.5.0 或更早的源码。

## 自动路由

发行包内置自动路由所需的模型。源码用户至少安装 [Siracusa V23](#siracusa-v23)、[AlphaArk 多指挥官](#alphaark-多指挥官) 和 [Solo20](#solo20) 中的两种，未安装的会跳过。先在游戏内自选编队放入赤刃明霄陈和莫菲丝，再在启动器的「决策方式」中选「自动路由」，或设置 `live.policy: auto`。

每局按顺序检查，使用第一个满足限制的模型。启动器中可以拖动调整顺序，对应配置 `live.route`，默认是 `[siracusa, alpha, solo20]`。已安装的其他模型自动排在后面。

| 模型 | 限制 |
| --- | --- |
| `siracusa` | 叙拉古未被禁用，规程 20 或联合模拟，使用铃兰 |
| `alpha` | 规程 20 或联合模拟，优先复奏，不可选时尝试其他支持的指挥官 |
| `solo20` | 规程 1–20 或联合模拟，按下表顺序选用第一个未被禁用的主盟约 |

新模型在 [`profiles.py`](../harness/adapters/profiles.py) 登记时填写 `route`，就会出现在自动路由中。`route` 与组件包的键一致，`rank` 是默认顺序，不填则安装后才加入并排在最后，`levels` 是支持的规程。

指挥官和主盟约由选中的模型决定，`live.commander` 和 `live.bond` 不生效。连续开局会逐局读取简报。跳过简报直接进入选人时，优先使用不限定主盟约的模型。日志和存档放在 `logs/live/auto/`，续局沿用该局已选定的权重。

## Solo20

发行包内置下表全部七份权重。源码用户可以从发行包复制需要的 ONNX 文件到 `models/solo20/`，重启启动器。选择「Solo20」后，主盟约决定使用哪份权重。只需安装要用的盟约，指挥官列表会按训练组合和已有头像筛选。请先在自选编队放入赤刃明霄陈和莫菲丝，开局按名字选择。

| 主盟约 | 权重文件 |
| --- | --- |
| 叙拉古 | `solo20-siracusa.onnx` |
| 炎 | `solo20-yan.onnx` |
| 乌萨斯 | `solo20-ursus.onnx` |
| 谢拉格 | `solo20-kjerag.onnx` |
| 维多利亚 | `solo20-victoria.onnx` |
| 萨尔贡 | `solo20-sargon.onnx` |
| 莱塔尼亚 | `solo20-lethania.onnx` |

例如，可设置 `live.policy: models/solo20/solo20-siracusa.onnx` 和 `live.commander: band_gain` 使用叙拉古和铃兰。日志与存档按权重保存在 `logs/live/solo20-*/`。如果简报中两组都禁用了所选主盟约，开局会停止。

除莱塔尼亚外，六份权重在 V3_1_2 数据上续训，并练过第 15 回合的隐藏核心。续训主要使用一位指挥官，推荐组合是维多利亚和乌萨斯配「变形者集群」、炎和谢拉格配复奏、叙拉古配铃兰、萨尔贡配娜仁图亚。其余指挥官仍可选用，模拟器成绩大多低于推荐组合，叙拉古配贾维与铃兰接近。莱塔尼亚沿用 V3_1_1 权重。

训练场景为单人规程 20。其他规程和联合模拟使用相同的推理流程，实战表现有待验证。权重训练用过 [AlphaArk](https://github.com/Archettto/alpha-ark)（CC BY-NC 4.0）的示范，仅供非商业使用。

## 默认布阵器

未声明专用布阵器的模型使用 [ArkGuardRL-Core](https://github.com/ArkStrongholdRL/ArkGuardRL-Core) 的原生 Formation V3.2。源码安装和发行包都从 [ModelScope](https://modelscope.cn/models/HarcoChen/ark-field) 获取 `models/alpha-ark/formation-v3.2.genrs`。已有源码环境运行 `uv sync --locked` 和 `uv run tools/install_alpha_ark.py` 即可更新。

需要专用布阵器时，在 [Profile](../harness/adapters/profiles.py) 上设置 `placement=load_placement`。这个无参函数返回 Core 的 `Placement` 或 `Formation` 实例。自动路由跟随选中的策略，实例按加载函数复用。

回合末，默认布阵器用 `rehearse=(16, 6)` 比较候选，最多给 5 秒推演预算。首领回合剩 30 秒时停止买卖，留出这段时间。准备阶段剩余时间进入 25 秒部署预留后，直接采用生成方案。奖励补位不做推演。

## AlphaArk

发行包已内置，默认选用 AlphaArk。源码版运行 `uv run tools/setup_workspace.py` 时会一并安装，也可以单独运行 `tools/install_alpha_ark.py`。

安装脚本将 [AlphaArk 源码](https://github.com/Archettto/alpha-ark/tree/7fe74d65d6de1d714be5e34b2bdf54d84c04758b) 放入 `.local/alpha-ark`，下载经济模型、结构文件和 Formation V3.2。遇到旧版源码目录时会停止并保留原目录，请先将它移到备份位置。

未安装多指挥官包时，启动器会保留固定复奏的原版 AlphaArk。安装多指挥官包后，仍可通过命令行使用原版，设置 `live.policy: models/alpha-ark/econ-v0.3.2`，文件名没有扩展名。日志在 `logs/live/alpha-ark/`。安装「AlphaArk 多指挥官」后也可在启动器中指定复奏。

推荐个人模拟规程 20，指挥官固定复奏。开局按两组盟约的模型估值选择，自选沿用 Harness 的赤刃明霄陈、莫菲丝固定槽位和禁用规则。经济模型由 [`harness/adapters`](../harness/adapters/networks.py) 用 onnxruntime 运行，[ArkGuardRL-Core](https://github.com/ArkStrongholdRL/ArkGuardRL-Core) 在进程内给出模型输入、合法动作和战斗推演，开启 `SH_MAP_FEAT=1`。实机决策排除虚拟连线和不可见队列，跳过投机骰子的购买、补给选择、奖励领取和装备，避免触发指令替换。

经济模型决定上场的干员和装备，Formation V3.2 在同一份方案里安排干员与召唤物。

升级后，旧配置和存档中的默认路径 `models/alpha-ark/econ-v0.3.0` 在读取时映射到 `econ-v0.3.2`，即便旧文件仍在。配置和存档不会被改写。独立的多指挥官权重包继续使用自己的经济权重。

`assets/alpha-ark/decision.onnx` 是经济网络的计算图，不含权重，运行时直接读取上游发布的权重文件。计算图不进 git，由安装脚本从 [ModelScope](https://modelscope.cn/models/HarcoChen/ark-field) 下载，Siracusa V23 也用它。结构相同的新权重无需转换。上游改动网络结构时，用 `tools/export_alpha_ark.py` 重新导出计算图，用法见文件开头。导出后上传到 ModelScope，再修改 [`assets.py`](../harness/adapters/alpha_ark/assets.py) 里的地址和校验值。

[上游项目](https://github.com/Archettto/alpha-ark#许可证) 标注源码采用 GPL-3.0-or-later，模型权重和报告采用 CC BY-NC 4.0。发行包包含原始经济权重，仅供非商业使用。

## AlphaArk v0.4.0

可选模型，不影响默认的 v0.3.2。源码版运行 `uv run tools/install_alpha_v040.py`，从 [ModelScope](https://modelscope.cn/models/HarcoChen/ark-field) 下载到 `models/alpha-ark-v040/`，无需令牌。在启动器中选择「AlphaArk v0.4.0」，或设置 `live.policy: models/alpha-ark-v040/alpha-v040.onnx`。指挥官固定复奏，日志在 `logs/live/alpha-ark-v040/`。

- 准备阶段的买卖和上下场由 `alpha-v040.onnx` 决定，候选动作来自 Core。公共池剩余和 300 层以上的层数由 [adapter](../harness/adapters/alpha_ark_v040/backend.py) 补充。
- 回合末的换人、叠层方案、站位和召唤物由上游的 `sh_env prepfin` 决定，作为独立进程运行，使用 V3_1_2 数据。剩余时间不少于 2 秒时开启试打。
- `prepfin` 只用于规程 20 和终极模拟，上游只提供了这两档的敌方增益和叠层表。其他难度用 Formation V3.2。
- `prepfin` 超时、出错或盘面核对不一致时，也改用 Formation V3.2，原因记在日志的 `adapterLayout.prepfinError`。

画面读不到队友的阵容，因此不传队友输入，也不做依赖队友的搜索。公共池只扣除自己的持有量。上游公布的联合模拟成绩使用了队友输入，不能直接套用。

引擎从上游 v0.4.0 源码加 [`alpha-v040-engine.patch`](../packaging/alpha-v040-engine.patch) 编译，编译 `--bin sh_env`，只提供 Windows x64 和 Apple 芯片 macOS 两个版本。更新时用 `tools/export_alpha_v040.py` 导出经济模型，将文件上传到 ModelScope 后，修改 [`assets.py`](../harness/adapters/alpha_ark_v040/assets.py) 里的提交号和校验值。

## AlphaArk 多指挥官

发行包同时内置 `models/adapter/alpha-multi.zip`，在启动器中选择「AlphaArk 多指挥官」即可使用。该模型使用公共引擎和 Formation V3.2。选择铃兰时，每回合由规则从场上和手牌中挑选带「获得时」特质的干员，使用「御守之力」。

手动指定天空盒、小贾斯汀、琳琅诗怀雅、雅拉、渡桥、Mechanist、拜松、焰尾或怒潮凛冬时，经济决策沿用复奏权重，指令时机由规则决定。这九位指挥官不参与自动路由和自动候补。

多指挥官单独下载地址为 [ModelScope 私有仓库](https://modelscope.cn/models/HarcoChen/arkharness-alpha-multi)。源码运行默认模型无需私有仓库权限。需要多指挥官时，可以从发行包复制该文件，也可以设置有读取权限的环境变量 `MODELSCOPE_TOKEN` 并运行 `python tools/install_alpha_ark.py --multi`。

## 发行包维护

Release 工作流只在下载步骤使用 `MODELSCOPE_TOKEN`，从 [私有模型仓库](https://modelscope.cn/models/HarcoChen/arkharness-models) 下载一次 `models.zip`，Windows 和 macOS 共用。源码运行无需此令牌。

更新时先在 `models/` 备齐各适配器使用的文件，更新相应的校验值，运行 `python tools/release_models.py --pack`。将生成的 `build/models.zip` 上传到私有仓库根目录，再更新 `tools/release_models.py` 的 `REVISION` 和 `SHA256`。只提交代码和校验值。

## 引擎负责什么

MaaFW 在实机上识别界面和执行操作。Harness 把画面观测与账本转换为训练侧的对局状态，引擎据此计算特征和候选动作，模型从中选出要执行的动作。实机战斗仍由游戏完成。

## Siracusa V23

发行包内置 V23，[源码环境准备](../docs/README.md)也会安装它。V23 使用公共引擎数据和 Formation V3.2。已有源码环境只需补装 V23 时，在仓库根目录运行以下命令。

```sh
uv run tools/install_siracusa.py
```

脚本从 [JayziLi/siracusa-ai 的固定版本](https://github.com/JayziLi/siracusa-ai/tree/6986f281a7aa353094e86222c20dd75c385112a0/model) 下载原始 `siracusa-v23.bin` 和 `siracusa-v23.json`，校验 SHA-256 后放入 Git 忽略的 `models/siracusa-ai/`。权重遵循 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)，仅供非商业使用。

重启启动器，选择「Siracusa V23」。推荐个人模拟规程 20。指挥官和盟约留在「自动」即可，个人模拟开局固定选铃兰并保留叙拉古。命令行使用以下配置，日志在 `logs/live/siracusa-ai/`。

```yaml
live:
  backend: local
  policy: models/siracusa-ai/siracusa-v23.bin
  commander: null
  bond: null
```

V23 负责经济决策、选卡与奖励选择。首次出现可选目标时，权重中的[铃兰指令网络](https://github.com/JayziLi/siracusa-ai/blob/6986f281a7aa353094e86222c20dd75c385112a0/live/scripts/ops15/live/net.py)为每名干员和「暂缓」评分。若选择暂缓，结束购物前会根据最新阵容再决定一次。Harness 负责读屏和执行，沿用 ArkGuardRL-Core 的合法动作与 Formation V3.2 布阵。上游使用专用站位模型，实战表现可能不同。
