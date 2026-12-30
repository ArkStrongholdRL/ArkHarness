# 单帧识别与离线回放

## 实机问题包分诊

在源码目录中使用已配置好 OCR、Static 和识别模型的 Harness 环境。另备包含 StrongholdBench 和 Restart Pool 工具的 Core 源码、对应编译扩展及带 Formation V3 的训练数据目录。可以用 `--core-python` 指定装有该扩展的解释器。处理本地文件，全程不连接设备。

```sh
python -m tools.problem_report report.zip logs/review-1 --core ../ArkGuardRL-Core --data ../bundle
python -m tools.problem_report report.zip logs/review-2 --core ../ArkGuardRL-Core --data ../bundle --review labels.json --library logs/bench
```

每次使用新输出目录。`triage.json` 列出每局的原日志名、局 ID、波次、各步骤结果及去向。存在需人工处理的回合时返回 1。ZIP 展开总量上限 256 MiB，不运行包内脚本，不接受同名文件。输出目录含私有原始证据，不要整体上传。

1. 视觉回放使用 `live.bench_frames: true` 留下的同帧读数和截图，输出 `vision.json`。不一致转 `vision`，补点耗尽或中断转 `execution`。无配对的停机图只作观察。首次回放相符仍是 `unverified`，需要独立核对后才能放行。
2. Core 调用 live_replay 审计整局。查 `audit/rejects.jsonl` 的行号和待补读项。无效版本、账本冲突、缺少完整开战状态的回合不进入策略判断。
3. `combat/results.jsonl` 的 B 类记录按原阵对拍。若净损血取自下一回合的 LP，下一帧也要独立核实，否则转 `review`。误差超限转 `realfix`，优先检查波次、倍率、装备和叠层。没有实测伤害、漏怪或首领胜负时转 `missing-truth`。
4. 前三步通过且有失败证据才标记 `strategy`。这是待检查的策略样本。合格样本写入 `stronghold.jsonl`，训练分区的重启快照在 `restart/pool.jsonl`。留出局不会进入训练池。可用 `--library` 追加到本机共用的 `cases.jsonl` 和 `pool.jsonl`，重复记录跳过，有冲突时报错。共用目录请单进程写入。

复核时按原始 ZIP 内日志路径分组，把截图文件名中的 frameId 和人工读数写入独立的 `labels.json`。以下为格式示例，不能直接套用。只核实已看到的值，补录战果时 `truth.game` 必须与首轮报告中的局 ID 一致。指标和阈值见 Core 的 `docs/stronghold-bench.md`。

```json
{
  "logs/live/local/game01/decisions.jsonl": {
    "frames": {
      "0123456789abcdef0123456789abcdef": {"round": 12, "lp": 18, "funds": 9}
    },
    "truth": {"game": "替换为报告中的局 ID", "rounds": {"12": {"loss": 2, "leaked": true}}}
  }
}
```

识别冲突会输出 `review-prep-*.png`，默认只保留商店区域，移除元数据。可在对应 frameId 下指定 `"keep": [左, 上, 右, 下]`，最多保留半帧。确认保留区域已经脱敏后添加 `"approved": true`，并传入例如 `--testset Win32 Official_CN preparation`，才会写入已初始化的本地私有测试集目录。不会自动推送。原始停机帧仍按仓库的现场记录流程处理。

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
