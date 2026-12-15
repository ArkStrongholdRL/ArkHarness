# ArkHarness 开发约定

## 按任务选择指南

- 调试 Win32 管理员窗口、IPC 连接或后台触控时读 [win32-ipc](.agents/skills/win32-ipc/SKILL.md)。普通权限运行客户端，仅管理员端 Provider 需要提权。
- 修改或审查节点时读 [pipeline-guide](.agents/skills/pipeline-guide/SKILL.md)。基础资源在 resource/pipeline，PC 依次叠加 resource_pc 和按输入模式启用的 resource_pc_keys。
- 排查故障、采集和查询轨迹时读 [arkharness-maatrace](.agents/skills/arkharness-maatrace/SKILL.md)。
- 公共场景由 SCENE.json 定义。业务节点保留阶段专属条件和动作，Python 负责参数、复杂识别和消费结果。新增合法出口时优先修改公共场景，并补充离线回归。

## MaaFramework Pipeline

1. 禁止动作后核验节点。点击或拖拽后禁止重读金币、部署位、物品槽或按钮是否消失，也禁止把这些核验藏进自定义识别。
2. 入口命中后直接串接既定动作。动画间隔用 `post_delay`，通常为 250–400 ms。已知后续动作的坐标时，直接执行，避免重复模板匹配。
3. 识别节点只用于等待新界面或弹窗的入口锚点，以及在确有多种合法界面分支时做一次分流。下一阶段的入口识别放在下一阶段的任务里。
4. 找不到入口或分支时快速失败。禁止嵌套重试、原地空转的识别回环、用 `max_hit` 打断死循环和用 `post_wait_freezes` 等待动作结果。需要重试时，由调用方从当前界面重新进入。
5. 唯一允许的回环是 MaaFramework 原生的 `[JumpBack]` 导航兜底：目标界面节点之后，在 `next` 末尾放 `[JumpBack]` 导航节点。该导航节点只识别已知的可恢复界面（面板、弹窗、加载），用动作真正改变界面；处理完回到父节点，从 `next` 开头重新匹配。未知界面不命中任何节点，由父节点的 `timeout` 进入 `on_error` 快速失败。导航节点禁止用 `DirectHit` 兜底，否则未知界面会无限空转。

## 本地文件

- `debug/` 只存 MaaFramework 运行日志和现场截图。留作回归的截图放入 `samples/debug-captures/`，回放数据放入 `samples/replay/`，实验样例放入 `samples/experiments/`。
- 业务日志和 MaaTrace 记录放在 `logs/`，本机工具、临时脚本和第三方资源放在 `.local/`。这些本地文件不随仓库提交。

## 提交检查

在仓库根目录使用项目 Python 3.12 环境运行以下命令。

```powershell
python tools/check_pipeline.py
python tools/gen_interface.py --check
python -m test.battle_nodes
```

节点回归使用固定识别输入和仓库截图，不连接设备。修改导航时覆盖正常入口、分支优先级、可恢复遮挡和未知界面。提交前检查差异，保留已有工作区变更，避免提交本机配置、原始日志和私人截图。报告实际执行的检查及未覆盖范围。

参考 [MaaEnd v2 开发约定](https://github.com/MaaEnd/MaaEnd/blob/v2/AGENTS.md)。本项目保留上述动作和快速失败规则。
