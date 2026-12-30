# 单帧识别与离线回放

## 实机问题包排障

```sh
python -m tools.problem_report inspect report.zip
python -m tools.problem_report inspect report.zip --round 12 --battles 16 --vision --export-start start.json
```

默认检查 ZIP 中按日志路径排序的最后一局。用 `--game 1` 指定第一局。只读取决策日志及可选的准备期配对截图，临时文件随命令退出清理。不会连接设备或自动入库。需要支持多次战斗的 Core 源码和对应扩展，默认使用相邻的 ArkGuardRL-Core 与本仓库 assets/static，可用 `--core`、`--core-python`、`--data` 指定位置。

Core 一次完成账本审计和原阵多种子对拍。标准输出给出异常行、实测值和模拟区间。普通回合死亡可由结算的通过回合数核实。缺少战果仍可导出完整盘面。出现 realfix 表示建议复查规则差异。可选的 `--truth` 补录格式见 Core 的 docs/stronghold-bench.md。

`--vision` 用已有的配对截图运行 replay_vision，输出到标准错误。未启用 `live.bench_frames` 或缺帧时跳过。识别不一致或 Core 报警返回非零。导出供复现时要指定回合，文件可能含私人观测，分享前请自行检查。

## 单帧回放

[识别入口](../../harness/screen/vision.py) 接收 Reader 和一张 1280×720 BGR 的 Frame。返回值包含识别路径、ScreenState、商店证据和可选的棋盘、手牌、装备预测。准备阶段、刷新和奖励共用这个入口。需要等待时只返回原因，是否继续由 MaaFramework 的原任务决定。刷新条件失效时在同一张图上完整读取。

## 快速运行

从仓库根目录使用项目 Python 环境。回放使用当前配置的布局、目录和模型，通过 OfflineController 运行本地 Maa 资源，不连接设备。先用仓库已有的截图生成报告。

```sh
python -m tools.replay_vision samples/boss-right/shopExpanded.png --report logs/vision/example.json
```

要比较准备阶段识别并检查字段，创建本地文件 `samples/replay/vision/boss.jsonl`。每行写一个 JSON 对象，路径相对于清单文件。下面两张图分别覆盖商店展开和收起。

```jsonl
{"image":"../../boss-right/shopExpanded.png","profile":"prep","stage":"act3autochess_m02","expect":{"route":"full","state":{"match":{"round":15},"self":{"funds":11}}}}
{"image":"../../boss-right/normal.png","profile":"prep","expect":{"route":"no_rack","state":null}}
```

```sh
python -m tools.replay_vision samples/replay/vision/boss.jsonl --compare --warmup 2 --repeat 10 --report logs/vision/boss.json
```

## 输入和判定

| profile | 读取范围 | 需要的上下文 |
| --- | --- | --- |
| screen（默认） | 整帧，包含场景识别 | 可省略 |
| prep | 先确认 Scene.RackVisible，再完整读取 | 可省略 |
| refresh | 确认准备画面后尝试刷新，失败时走 fallback | mode、previous |
| paid | 从旧图和旧状态重建付费商店缓存，再读当前图 | paidImage、previous，模式需已知 |
| reward | 读取奖励候选画面，不执行选卡动作 | mode、previous |
| shop | 只识别卡槽。接受整帧或从 y=410 起的 1280×310 商店截图 | mode、level、布尔值 rewardPhase |

- `previous` 可以是原始 ScreenState 或指向该对象的 JSON 文件路径。每条记录独立运行，不会自动继承前一条的读数。paid 的旧图和旧状态应对应同一排商品。
- 可选提示包括 `mode`、`stage`、`band`、`level`、`visiDisabled` 和 `rewardKind`。只填写读取前已知的信息。要测商店等级识别时请省略 level。
- `expect` 只检查列出的对象字段，数组严格比较顺序和长度。null 要求字段存在且为空。shop 的结果使用 `slots`，整帧使用 `state.self.shop.slots`。可通过 `shopEvidence` 下的槽位编号检查来源，如 `{"shopEvidence":{"0":{"source":"ledger"}}}`。
- 不写 expect 的帧只参与观察和稳定性检查。no_rack、motion、wait_phase、wait_reward 需要显式预期对应的 route。字段不符、重复结果不一致、对照结果不同或输入错误都会返回非零退出码。历史日志适合检查行为变化，准确率需要独立标注。
- `--roster` 在可用的展开准备画面上输出 `roster.board`、`roster.hand`、`roster.equipment`。棋盘复用部署计数的结果。缺少对应模型或棋盘读数时字段为空。预测不回写对局状态。
- `--compare` 对 prep、refresh、paid 交替运行复用和不复用同帧锚点的两个版本。两边都实际检查 Scene.RackVisible。对照只隔离锚点复用的影响，两边使用相同的识别器和模型。
- 报告按输入、实际路径和版本汇总毫秒 P50/P95。计时包括画面判断和所选识别，不含读文件、构造 Reader、重建旧缓存、设备取帧和操作等待。预热按图片和版本分别进行，重复测量时清空每帧和跨帧缓存。
