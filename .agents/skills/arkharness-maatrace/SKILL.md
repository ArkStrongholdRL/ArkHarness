---
name: arkharness-maatrace
description: 在 ArkHarness 中用 MaaTrace 采集和分析 MaaFramework Pipeline 记录。用于排查 STOP、入口超时、误识别、错误跳转、点击或拖拽无效、节点耗时异常，以及用户提供的 session、events.jsonl 或 gameXX 故障包。纯策略、模型强度和打包问题无需启用。
---

# ArkHarness · MaaTrace

先读项目根目录的 `AGENTS.md`。用现有记录找出**第一个偏离预期的节点或动作**。最后一个报错节点只是排查起点。

## 先对齐现场

- 先按时间和回合找到 `logs/live/<后端>/gameXX/decisions.jsonl` 的 stop 记录，按 `screenshot` 取图。`maa/on_error/...` 相对后端日志目录，旧版 `stop-*.png` 相对 gameXX。对照 `state.json` 和相邻 `maa/maafw.log`。
- 路由任务的 4×4 PNG 是占位图。同一次失败可能还有设备节点原帧。`*_DeviceCache.png` 来自设备最后一次读屏，可能早于停机时刻。不要仅凭最新文件或占位图判断现场缺失。
- 查 `logs/maa-traces/`、宿主工作目录的 `maa-traces/` 和实际设置的 `MAA_TRACE_DIR`。一份 session 对应一个进程，可含多个任务或对局。用 manifest 的 UTC 起止时间、事件里的入口和控制器标识交叉匹配。业务日志的 Unix 秒可用 `[DateTimeOffset]::FromUnixTimeMilliseconds([long]($row.t * 1000)).UtcDateTime` 转换。排除与实机无关的 `arkharness-offline` 记录。
- 只有 gameXX 时先分析已有材料。缺失的历史事件无法补采。清楚标注哪些是截图推断、哪些是离线复现。不要拿时间最近的无关 session 代替原局。

## 读取已有记录

在仓库根目录运行 PowerShell。以下命令按本地 MaaTrace 0.2.1 编写。`.local/` 和 `logs/` 不进 Git，其他机器需先定位可信发行包。分析已有记录只需要其 Python CLI，无需加载 DLL。不要运行故障包内的脚本或插件。

```powershell
$py = '.\.venv\Scripts\python.exe'
$skill = '.\.agents\skills\arkharness-maatrace'
$cli = '.\.local\MaaTrace-0.2.1\tools\maatrace.py'
Get-ChildItem logs/maa-traces,maa-traces -Recurse -Filter manifest.json -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 12 FullName,LastWriteTime
```

将 `$session` 设为匹配的 session 目录。先看完整性，再看路线。CLI 也可直接接收 `events.jsonl`。

```powershell
& $py -B -X utf8 $cli validate $session
Get-Content -LiteralPath (Join-Path $session 'manifest.json') -Raw -Encoding utf8
& $py -B -X utf8 $cli inspect $session | Select-Object -Last 35
& $py -B -X utf8 "$skill/scripts/events.py" $session --tail 25
```

CLI 退出码 0 仍可能有警告，1 表示记录无效，2 表示命令、路径或 I/O 错误。看 `state`、`recording_complete`、`open_runs`、`dropped`、`recording_errors`、`capabilities` 和 `trace.gap` / `trace.truncated`。记录器正常收尾和游戏任务成功是两件事。未闭合的 span 须保留为未知。

### 沿证据回溯

大文件用脚本逐行筛选。先找节点，再用真实的 run 和 seq 缩小范围。以下数字仅示范，`--raw` 会包含原始参数和开始事件。

```powershell
& $py -B -X utf8 "$skill/scripts/events.py" $session --node Holdings.Hand --tail 8
& $py -B -X utf8 "$skill/scripts/events.py" $session --run run-5 --tail 20
& $py -B -X utf8 "$skill/scripts/events.py" $session --start 382 --end 390 --raw
rg -n -F 'Holdings.Hand' assets/resource/pipeline harness
```

1. 从 `task.finished`、`node.finished` 看实际终态。优先取 `data.flow.executed_node_name`，需要时查 `data.enrichment.node.value.name`。开始事件可能写的是来源节点。按 `span_id` 配对起止，用 `elapsed_us` 差值算耗时，避免把嵌套任务时间重复相加。
2. 从 `decision.finished` 的 `data.flow` 查看候选、`attempts`、`selected_candidate_index` 和 `selected_recognition_span_id`。候选识别 Failed 且 outcome 为 unknown 很常见，要看后续是否另有命中。区分 observed、inferred 和缺失关联。`jump_back` 恢复父级候选扫描，不能据此认定父动作重复执行。
3. 对照 `recognition.finished`、`action.finished` 和 `controller_action.finished`。控制器事件可能没有 run_id，按 seq 邻域和 ctrl_id 查，别强行归属。动作成功只能证明框架报告执行成功。判断游戏是否响应还需当时已有的后续画面或其他独立证据。
4. 用 `data.config.path` 或 `data.enrichment.effective_node.config_ref.path` 查实际配置，核对 `assets/resource/pipeline/*.json`、`assets/resource/default_pipeline.json` 与 `harness/screen/`、`harness/runtime/` 中的动态覆盖。动态 target 和 ROI 引用需要对照识别框、动作详情及控制器参数。只读 session 内的可信相对路径。图像用 `data.enrichment.image` 的状态和 artifact_id 定位。核对是不是当次识别输入，避免把 STOP 截图当作点击前的画面。

## 记录一次复现

优先选择能复现问题的离线测试。采集脚本会在**同一 Python 进程**里执行指定模块，先加载插件再创建框架对象。只运行已检查过的项目模块。下面是无设备自检，包含故意触发的失败分支。

```powershell
if (Test-Path config/launcher.yaml) { $env:ARK_HARNESS_CONFIG = 'config/launcher.yaml' }
& $py -B -X utf8 "$skill/scripts/capture.py" test.execution_routes
```

用输出的 `Session` 路径运行上面的校验。未使用默认插件目录时传 `--plugin <可信的 MaaTrace.dll 路径>`。脚本默认无图，需要识别输入时在模块名前加 `--images failed` 或 `--images all`。failed 也含正常未命中的候选，排查**误命中**用 all 并限定为一次短复现。查看插件发行包的 `README.md` 和 `docs/format.md` 核对版本、图片预算及事件字段。

启动器 GUI 会另起 `--warm` 或 `--worker` 子进程。只包装 GUI 无法给子进程加载插件。需要真实启动器采集时，定位实际运行环境的 `maa/bin/MaaUtils.dll`，检查同级 `plugins/MaaTrace.dll`。可在隔离测试环境按发行包说明部署匹配架构的插件，在启动器启动前设置进程环境变量 `MAA_TRACE_DIR` 和 `MAA_TRACE_IMAGES`，重启已有预热进程。环境变量本身不会加载插件。图片还依赖宿主启用原始识别图缓存。不要为排障擅自开启新局、放弃旧局或重复发送实机动作。

## 结论与验证

给出关键 `session / run / seq`、发生了什么、还不能确定什么，以及最小验证办法。若用户要求修复，按根目录 Pipeline 约束改源节点，用同一输入离线回放。不要新增动作后核验、嵌套重试、识别空转或冻结等待。明确区分离线命中、控制器发出输入与真实客户端响应。

需要本地导出时，待任务结束并刷新后执行 `& $py -B -X utf8 $cli export $session -o "$session.zip"`。ZIP 应在 session 之外。导出保留原始路径、命令、账号画面等敏感内容，先审查再分享，不自动上传。
