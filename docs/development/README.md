# 开发与离线验证

## Harness 目录

实机从 [live.py](../../harness/live.py) 启动。查找某次操作时，先在 [Pipeline](../../resource/pipeline/) 找到入口和分支，再按节点对应的指令查 `runtime/` 和 `screen/`。

| 目录 | 职责 |
| --- | --- |
| [core](../../harness/core/) | 对局状态、持仓、观测推导、动作记录、存档和事件。共享定义放在这里，避免从实机流程导入。 |
| [runtime](../../harness/runtime/) | 连接实机会话和 Pipeline，按开局、商店、奖励、账本、回合结束拆分处理函数。 |
| [screen](../../harness/screen/) | MaaFW 截图、识别、坐标转换和设备指令绑定。界面分流与等待由 Pipeline 控制。 |
| [planning](../../harness/planning/) | 布阵规划、候选排序和本地规则。实际拖动在 [screen/layout.py](../../harness/screen/layout.py)。 |
| [adapters](../../harness/adapters/) | 适配器接口、Strong 和 MCP 的观测与动作翻译。 |
| [adapters/local](../../harness/adapters/local/) | 本地 PPO / R4 推理、特征编码和权重规格校验。用 `python -m harness.adapters.local.ppo20_contract <checkpoint> <encoder_spec>` 核对 PPO20 规格。 |
| [plugins](../../harness/plugins/) | 直播和 BOSS 录像插件通过订阅核心事件运行。 |
| [plugins/video](../../harness/plugins/video/) | 离线录像解析和标注工具，按需运行，不订阅对局事件。保留 `-m harness.video_actions` 和 `-m harness.video_briefing` 两个入口。 |

## 模型适配器与插件

[适配器接口](../../harness/adapters/contract.py)把对局观测、动作指令和可选指标分开。观察模式的 `probe` 输出在 `adapter` 字段提供当前适配器声明。启动时 core 先注册插件，再通过 `capabilities` 事件发送同一份声明，插件从 `event.data()["manifest"]` 读取。

- `inputs` 列出所需观测和上下文。具体字段随阶段变化，例如指令选卡时才传入 `commandDraft`。
- `commands` 列出可翻译的指令。`decision.command` 给出本次指令及参数，设备动作由 MaaFW Pipeline 执行。
- `outputs` 列出可能出现在 `decision.telemetry` 的额外指标。缺失的值表示本次没有提供，不能按零处理。
- `opening` 描述单人开局的选择来源。`controls` 单独列出允许插件介入的操作。三套适配器目前都没有外部指定指挥官或主盟约的接口。

| 适配器 | 输入与动作 | 单人开局 | 额外指标 | 插件控制 |
| --- | --- | --- | --- | --- |
| [PPO / R4](../../harness/adapters/local/backend.py) | 本地特征或 R4 原生编码，按权重动作空间解码 | 规则选组，指挥官按规则或训练名单轮换 | 动作概率、胜率估计、计划主盟约、悬赏概率 | 可选的选卡投票 |
| [Strong](../../harness/adapters/strong.py) | 原生 frame 和动作树，直接翻译移动、装备、选卡等指令 | 模型选指挥官，可选盟约组或确认当前组 | 所选动作概率 | 无 |
| [MCP](../../harness/adapters/mcp.py) | JSON 观测、上下文和可寻址动作，接受动作编号、动作名或结构化指令 | 使用开局规则 | 无 | 无 |

Strong 的盟约组选择决定哪组盟约被禁用。它没有单独输出主盟约。MCP 的 `legalActions` 描述当前界面能寻址的编号和槽位，客户端自行判断购买力和策略。客户端可返回 `{"action":"buy1"}`，也可用 `{"command":{"name":"move","uid":8,"to":{"area":"board","row":10,"col":7},"dir":"RIGHT"}}` 直接表达移动。

## 事件订阅

插件在 [harness/plugins/__init__.py](../../harness/plugins/__init__.py) 注册。通过 `events.subscribe(plugin, *kinds)` 选择事件，每个插件实现 `on_event(event)` 和 `close()`。事件包括 `capabilities`、`observation`、`decision`、`receipt`、`phase`、`boss_timing`、`match_result` 和 `diagnostic`。用 `event.data()` 取得独立快照，通过 `game`、`round`、`command_id` 关联一次决策和回执。每个订阅独立排队，默认最多保留 32 条，积压时优先丢弃可替换的画面更新。

## 模板和样本

MaaFW 模板路径相对 `resource/image/`。地图、商店、棋盘、部署、盟约、敌人预告、准备界面和视频识别分别使用 `stage/`、`shop/`、`board/`、`deploy/`、`bond/`、`enemy/`、`preparation/`、`video/`。改动路径时同时检查 Pipeline、动态模板名和 [模板生成器](../../harness/screen/templates.py)。

完整截图保存在本地 `samples/`。从调试目录筛出的样本按场景存放在 `samples/debug-captures/`，未随仓库发布。

## 干员识别训练数据

启用 `live.save_battle_layout` 后，手牌部署、换人上场、场上移位和召唤物落地都会逐步采样。每步在 MaaFW 动作完成、账本更新后采集一张 1280×720 PNG，写入当前对局目录，并在 `decisions.jsonl` 中追加一条记录。纯撤回不采样。开战前的 `starting battle` 保留最终布局，不重复截图。

- 筛选 `decision == "deployment"` 且 `battleLayout.screenshot` 有值的记录。用日志所在目录拼接文件名，例如 `game06/battle-layout-g06-r02-1797140924899473000.png`。顶层 `screenshot` 与该字段相同。每回合可有多张图片，按文件名配对。
- `placement` 是本次操作的回执。`round`、`battleLayout.stageId` 和 `battleLayout.board` 分别提供回合、地图和当步全场标签。
- 旧版开战前样本可通过 `decision == "starting battle"` 且 `battleLayout.screenshot` 有值来识别。跳过带 `screenshotError` 的记录。
- 画面可能有特效或遮挡。标签来自跟踪账本，可能存在记账偏差。截图只用于采集，不触发识别、核验或重试。

## 布阵与回放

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
