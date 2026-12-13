# Lifted BC

将权重放在此目录，配置 `live.policy: models/lifted/lifted.pt`。个人模拟使用 `live.multi: false`，联合模拟使用 `live.multi: true`。本地另存的 `fuzou.pt` 是带指挥官 Adapter 的另一份权重，不参与自动选择。

[Lifted 适配器](../../harness/adapters/lifted.py) 使用 6185 维观测、263 个动作。单人规程 20 固定复奏。单人和多人按乌萨斯、莱塔尼亚、炎、维多利亚、谢拉格、叙拉古的顺序选取可用主盟约。存档在 `logs/live/lifted/`。

在游戏内把赤刃明霄陈、莫菲丝放入自选候选，位置不限。Lifted 和 R4 通过适配器的 `squad_picks` 声明这两名干员。确定自选编队时按名字识别，未匹配的跳过。

需要能加载 `cmd.*` 参数的训练侧网络定义和支持 `commandActions` 的 Node 编码器。详见[共享引擎要求](../README.md#lifted-与-r4-共用引擎)。

安装 ArkGuardRL 交付包时，将 `engine/` 复制到 `paths.newsim_engine` 指定的独立目录。确认 `tools/rl/dynamic_plan.mjs` 与交付包的 `integration/plan.mjs` 一致，将 `patch/bot.js.sync_leader_geometry` 复制到引擎副本的 `server/match/bot.js`。在项目根目录运行 `python -m harness.catalog` 重新生成目录。原 R4 引擎可保留。
