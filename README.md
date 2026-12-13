![ArkHarness 封面：卫戍协议强化学习](public/hero.png)

![Windows](https://img.shields.io/badge/platform-Windows-0078D4)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![MaaFramework](https://img.shields.io/badge/powered%20by-MaaFramework-5865F2)

明日方舟「卫戍协议」规程Harness。Windows + MuMu + MaaFramework。

[项目目录与文档](docs/README.md) · [模型与权重](models/README.md) · [Strong 接入](docs/hyouv-fuzou/README.md)

新增模型请从 [适配器接口](harness/adapters/contract.py) 和 [选择入口](harness/decision.py) 开始。

## 首次准备

需要 MuMu、ADB、Node.js、uv。在 [config.yaml](config.yaml) 中填写本机的 `paths` 和 `device`。相对路径以项目根目录为基准。ADB 地址也在 `device.address` 中设置。

```powershell
uv venv --python 3.12
uv pip install -r requirements-screen.txt
uv pip install torch --index-url https://download.pytorch.org/whl/cpu

$run = '.\.venv\Scripts\python.exe'
& $run -X utf8 -m harness.catalog
```

把 PP-OCRv6 small 的 `det.onnx`、`rec.onnx`、`keys.txt` 放进 `resource/model/ocr/`。已有匹配的 `data/catalog.json` 可跳过导出。

实机续跑基于对局存档。程序按需读取受影响的手牌、装备槽和已记录的棋盘格。记录不足以定位变化时停在备战界面。

放好 OCR 文件后生成数字专用识别资源。更新原始 OCR 模型后重新运行这一步。

```powershell
uv run --with onnx python tools/build_digit_ocr.py
```

## 启动

运行 V3_1_1 规程 20 时，在 `live.policy` 填写与 V3_1_1 匹配的上层权重，在 `paths.newsim_engine` 填写对应的引擎目录，再运行 `python -m harness.catalog` 导出目录。导出时会校验两个训练词表哈希，实机识别和 Node 侧车也从该引擎读取 V3_1_1 数据。

默认以 `auto` 模式运行。

```powershell
& ./.venv/Scripts/python.exe -B -m harness.live
```

从卫戍协议入口开新局时，加 `--new`。只检查设备和模型时，在 `config.yaml` 中设 `live.mode: observe`、`live.probe: true`。装备决策日志包含两段动作的编号、物品 UID、目标 UID 和执行回执。

### R4 单人规程 20

在独立配置中设置 `paths.newsim_engine` 为 R4 训练引擎目录，`live.policy` 为
`models/upper-r4-42941376.pt`，并设置 `live.multi: false`、`live.mode: confirm`、
`live.games: 1`、`live.loop: false` 和 `live.normal_layout: true`。用该配置运行
`python -m harness.catalog` 导出目录，然后从卫戍协议入口开局。

```powershell
$env:ARK_HARNESS_CONFIG = 'models/config.r4.yaml'
& ./.venv/Scripts/python.exe -B -m harness.live --new
```

R4 存档和决策日志位于 `logs/live/r4/`。续跑时用同一配置和权重，加 `--resume`。
该权重屏蔽动作 175–188，布阵沿用规则执行器。在 PowerShell 中用
`Remove-Item Env:ARK_HARNESS_CONFIG` 恢复默认启动配置。

在 `config.yaml` 设 `live.entrance_only: true`，运行 `python -m harness.live` 即可打开游戏并停在卫戍协议入口。`live.multi: false` 选「个人模拟」，`live.multi: true` 选「联合模拟」。

联合模拟的非房主设置 `live.multi: true`，手动加入私人房后用 `python -m harness.live --new` 启动。Harness 会点就绪，等房主启动后从简报继续。已经点过就绪也能从房间等待。

5647 维观测使用检查点定义的块布局。v8、装备和目标列按训练版 `spec.mjs` 与 `upper_equip.mjs` 计算。技能周期优先读 ScreenState 的实际技能索引，缺失时用目录默认值。招募特征按可见目录、调度等级和本局禁用盟约计算。决策日志记录 `trainingLegalActionIds` 和 `executableActionIds`，推理在两者交集内选动作。执行只放行可见装备架和有空装备栏的目标。

当前实机读取使用目录里的默认技能装配。`normal_layout: true` 时，V3_1_1 普通回合使用引擎战斗预演。新版第 5–6 轮的敌人强度按 `game06` 和 `game07` 的实机开战阵型暂定校准，适用于预演。日志记录模拟漏怪、阵亡和校准来源。实机掉血以读屏为准。

启用 `live.overrides` 时，已有的经营规则会生效。评估模型自身的动作时可设 `live.overrides: false`。续跑旧局时，把 `live.policy` 设为 `null` 可沿用存档记录的权重。

MuMu 设为 1280×720，进入「卫戍协议」入口。

先用 `config.yaml` 中填写的 ADB 路径和地址建立连接。例如：

```powershell
& 'D:\ADB\platform-tools\adb.exe' connect 127.0.0.1:16384
```

在 `config.yaml` 的 `live` 段设置运行参数，启动方式由命令行指定。

```powershell
$run = '.\.venv\Scripts\python.exe'
& $run -X utf8 -m harness.live --resume
```

| 用途 | 启动参数 | `live` 设置 |
| --- | --- | --- |
| 检查连接和模型 | 无参数，读取当前画面 | `mode: observe`、`probe: true` |
| 自动开新局 | `--new` | `mode: auto`、`probe: false` |
| 自动续跑 | `--resume` | `mode: auto`、`probe: false` |
| 返回入口再开新局 | `--new` | `mode: auto`、`restart: true` |
| 循环挂卫戍协议 | `--new` | `mode: auto`、`loop: true` |

`live.loop: true` 会在每次结算后继续开局。中途接管已保存对局时使用 `--resume`。按 `Ctrl+C` 停止。

`paths.models` 指定新局候补权重的目录。`live.policy` 为空时，续档沿用存档模型，新局优先从该目录加载 `P14-model-81M.pt`，缺少时使用 `paths.fallback_policy`。只读探测会报告商店模板数量、屏幕目录和侧车预演能力。日志位于 `logs/live/`。

实机以 `mode: auto` 运行且启用 `normal_layout: true` 时，普通回合使用校准格位和战斗预演选阵。提案和回退原因记录在 `logs/live/<game>/decisions.jsonl` 的 `normal layout` 条目里。如果提案无法执行且备用阵型违反地图规则，程序会在点击准备就绪前停止。

实验性的零预演直出需要另外准备 V3_1_1 引擎、匹配权重和 `rollout.mjs` 及其依赖。引擎须导出 `xPlaceProblemForTraining` 和 `normalTrainingPlacement`。用 `ARK_DIRECT_ROLLOUT_MODEL` 指定权重绝对路径，用 `ARK_DIRECT_ROLLOUT_MODULE` 指定模块路径。Sidecar 在启动时校验模型哈希和引擎版本，实验档仅用于普通回合。

将 `live.save_battle_layout` 设为 `true` 后，每回合点击准备就绪前会把跟踪器里的最终站位、朝向和装备写到同一日志的 `starting battle` 条目，字段名为 `battleLayout`。

离线模拟读取 `sim` 段。商店模板采集读取 `live` 段，使用 `mode: auto`、`overrides: true` 和 `probe: false`。

V3_1_1 的商店按角色身份复用旧头像，识别结果返回新版目录 ID。新采集保存在 `resource/image/portrait/newsim/`。覆盖报告 `debug/shop-portrait-audit.json` 按当前目录列出缺失的名称和 ID。

```powershell
& $run -X utf8 -m harness.sim
& $run -X utf8 -m tools.collect_shop_portraits
```

离线评测的 Node 入口和首领回放脚本位于 `test/`。首领回放可用 `node test/replay_boss.mjs logs/live/game12 14` 启动。

回放 NEWSIM 对局时，将 `ARK_ENGINE` 指向 `paths.newsim_engine` 并设置 `ARK_ENGINE_VERSION=act3autochess@V3_1_1`。规程 20 第 14 回合 `boss_11` 的重放按 `game08` 校准共享血池，输出会标明倍率和结束时的首领剩余血量。

## 模型适配器与插件

[适配器接口](harness/adapters/contract.py)把对局观测、动作指令和可选指标分开。观察模式的 `probe` 输出在 `adapter` 字段提供当前适配器声明。启动时 core 先注册插件，再通过 `capabilities` 事件发送同一份声明，插件从 `event.data()["manifest"]` 读取。

- `inputs` 列出所需观测和上下文。具体字段随阶段变化，例如指令选卡时才传入 `commandDraft`。
- `commands` 列出可翻译的指令。`decision.command` 给出本次指令及参数，设备动作由 MaaFW Pipeline 执行。
- `outputs` 列出可能出现在 `decision.telemetry` 的额外指标。缺失的值表示本次没有提供，不能按零处理。
- `opening` 描述单人开局的选择来源。`controls` 单独列出允许插件介入的操作。三套适配器目前都没有外部指定指挥官或主盟约的接口。

| 适配器 | 输入与动作 | 单人开局 | 额外指标 | 插件控制 |
| --- | --- | --- | --- | --- |
| [PPO / R4](harness/adapters/local.py) | 本地特征或 R4 原生编码，按权重动作空间解码 | 规则选组，指挥官按规则或训练名单轮换 | 动作概率、胜率估计、计划主盟约、悬赏概率 | 可选的选卡投票 |
| [Strong](harness/adapters/strong.py) | 原生 frame 和动作树，直接翻译移动、装备、选卡等指令 | 模型选指挥官，可选盟约组或确认当前组 | 所选动作概率 | 无 |
| [MCP](harness/adapters/mcp.py) | JSON 观测、上下文和可寻址动作，接受动作编号、动作名或结构化指令 | 使用开局规则 | 无 | 无 |

Strong 的盟约组选择决定哪组盟约被禁用。它没有单独输出主盟约。MCP 的 `legalActions` 描述当前界面能寻址的编号和槽位，客户端自行判断购买力和策略。客户端可返回 `{"action":"buy1"}`，也可用 `{"command":{"name":"move","uid":8,"to":{"area":"board","row":10,"col":7},"dir":"RIGHT"}}` 直接表达移动。

## OBS 直播 HUD

在项目根目录安装 HUD 依赖。实战 HUD 由 `config.yaml` 的 `hud.enabled` 控制。设为 `true` 后照常启动 `harness.live`。

```powershell
uv pip install 'aiohttp>=3.12,<4'
$run = '.\.venv\Scripts\python.exe'
```

在直播姬添加浏览器素材，或在 OBS 添加浏览器源。URL 填 `http://127.0.0.1:8765/obs_hud.html`，尺寸设为 360×900。
本地 PPO 提供前三个合法动作和概率。Strong 提供选中动作及其概率。模型未提供的数据留空。HUD 根据当日结算日志恢复胜负，同一局只计一次。

- `hud.enabled` 控制 OBS 服务。只开显示时，模型不会等待投票。
- `hud.danmaku_control` 默认关闭。显式开启后，支持投票的本地 PPO 在选卡时等待 `hud.danmaku_wait_seconds` 秒。日志中的 `proposedActionId`、`actionId` 和 `decisionSource` 分别记录原建议、最终动作和决策来源。
- 顶层配置 `recording.enabled` 单独控制 BOSS 录像，省略时沿用开启状态。录像从识别到 BOSS 战斗开始，存入当前对局目录的 `boss-r*.mp4`，录像状态另记在 `recordings.jsonl`。关闭 HUD 不影响录像。

插件在 [harness/plugins/__init__.py](harness/plugins/__init__.py) 注册。通过 `events.subscribe(plugin, *kinds)` 选择事件，每个插件实现 `on_event(event)` 和 `close()`。事件包括 `capabilities`、`observation`、`decision`、`receipt`、`phase`、`boss_timing`、`match_result` 和 `diagnostic`。用 `event.data()` 取得独立快照，通过 `game`、`round`、`command_id` 关联一次决策和回执。每个订阅独立排队，默认最多保留 32 条，积压时优先丢弃可替换的画面更新。

离线预览可以单独运行 `& $run -X utf8 -m tools.obs_hud --mock`。切换到实战 HUD 前先退出 Mock，释放本机的 8765 端口。
