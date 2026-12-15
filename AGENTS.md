# ArkHarness 开发约定

## 按任务选择指南

- 调试 Win32 管理员窗口、IPC 连接或后台触控时读 [win32-ipc](.agents/skills/win32-ipc/SKILL.md)。普通权限运行客户端，仅管理员端 Provider 需要提权。
- 修改或审查节点时读 [pipeline-guide](.agents/skills/pipeline-guide/SKILL.md)。基础资源在 resource/pipeline，PC 依次叠加 resource_pc 和按输入模式启用的 resource_pc_keys。
- 排查故障、采集和查询轨迹时读 [arkharness-maatrace](.agents/skills/arkharness-maatrace/SKILL.md)。
- 公共场景由 SCENE.json 定义。业务节点保留阶段专属条件和动作，Python 负责参数、复杂识别和消费结果。新增合法出口时优先修改公共场景，并补充离线回归。

## Core 与插件边界

- core 指 `harness/core`、`screen`、`runtime`、`adapters` 及 live 的执行流程，只负责执行。与执行无关的展示、采集、打标和诊断，写成 `harness/plugins/` 下的订阅者。
- core 以钩子发布原始数据，如识别读数（top-k、置信度、坐标）、MaaFW 节点事件和阶段事件。钩子不带展示样式和业务结论。
- core 不得导入插件，只有组装入口（`live.main`、`observe.run`）挂载插件。插件只拿只读钩子，不拿设备输入和决策后端。
- 插件所需的帧随事件提供，禁止为采集、打标或诊断额外截图、点击或等待。

## MaaFramework Pipeline

1. 禁止动作后核验节点。点击或拖拽后禁止重读金币、部署位、物品槽或按钮是否消失，也禁止把这些核验藏进自定义识别。导航识别只判断画面是什么，禁止混入回合号、预期卡牌等业务断言；合法画面带着快照返回，由下一阶段消费。
2. 入口命中后直接串接既定动作。动画间隔用 `post_delay`，通常为 250–400 ms。已知后续动作的坐标时，直接执行，避免重复模板匹配。
3. 识别节点只用于等待新界面或弹窗的入口锚点，以及在确有多种合法界面分支时做一次分流。下一阶段的入口识别放在下一阶段的任务里。
4. 按等待对象设置 `timeout`。单帧分流用 0–300 ms，普通面板用 2000–3000 ms，跨界面导航用 5000–10000 ms，加载和断线重连用 30000–60000 ms。超时是等待上限，命中即前进。未知界面经父节点的 `on_error` 失败退出，禁止嵌套重试和原地空转。
5. 回环只用 MaaFramework 原生 `[JumpBack]`。合法目标排在前面，可恢复面板、弹窗、加载等导航分支排在末尾。导航节点必须正向识别并执行改变界面的动作，处理完回到父节点重新分流。禁止用 `DirectHit` 兜底或靠 `max_hit` 打断死循环。
6. 仅允许明确列入检查器的生命周期入口在原界面再次点击，每个入口含首次最多 3 次。开始模拟和断线重连先等待过场，在新帧上同时命中原场景和对应按钮才允许补点。任一条件缺失就让父节点重新分流，不补点。其他导航不得套用此例外。购买、升级、出售、放弃对局等消费操作禁止补点、重试及等待冻结。
7. 只有过场确实需要等待画面稳定时，才在已审核的导航动作上使用 `post_wait_freezes`。显式设置正数 `time` 和局部 `target`，用回放确认区域能静止。禁止全屏、动态棋盘区域和动作结果核验。
8. 错误停机时，把触发停机的现场帧作为难例存入 `samples/debug-captures/`，修复后纳入离线回归。识别出错时修识别本身，禁止按样本、关卡、回合、名字或坐标加特判。应寻找稳定解法，例如 `color_filter`、换用更稳定的模板匹配，或补充数据自行训练模型。

## 本地文件

- `debug/` 只存 MaaFramework 运行日志和现场截图。留作回归的截图放入 `samples/debug-captures/`，回放数据放入 `samples/replay/`，实验样例放入 `samples/experiments/`。
- 业务日志和 MaaTrace 记录放在 `logs/`，本机工具、临时脚本和第三方资源放在 `.local/`。这些本地文件不随仓库提交。

## 提交检查

测试按分组放置。`test/` 只放主业务测试，插件测试放 `test/plugins/`，启动器、更新器和 Agent 工具的测试放 `test/tools/`。后两组只由 PR 的 CI 运行，本地提交前不跑。只为主业务的路由、识别和决策补测试，展示样式、文案和一次性调整不加测试。

日常迭代只跑受影响的测试。棋盘识别可用 `python -m unittest test.field_confidence test.board_relocation test.merge_routes`，导航可用 `python -m test.battle_nodes --group navigation`。用 `--help` 查看分组，可一次指定多组。

提交前在仓库根目录使用项目 Python 3.12 环境运行完整检查。

```powershell
python tools/check_pipeline.py
python tools/gen_interface.py --check
python -m test core
```

节点回归使用固定识别输入和仓库截图，不连接设备。修改导航时覆盖正常入口、分支优先级、可恢复遮挡和未知界面。提交前检查差异，保留已有工作区变更，避免提交本机配置、原始日志和私人截图。报告实际执行的检查及未覆盖范围。

参考 [MaaEnd v2 开发约定](https://github.com/MaaEnd/MaaEnd/blob/v2/AGENTS.md)。本项目保留上述动作和消费操作的快速失败规则；导航等待与生命周期回退按上文放宽。
