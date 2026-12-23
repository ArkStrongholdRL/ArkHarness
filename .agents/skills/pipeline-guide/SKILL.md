---
name: pipeline-guide
description: 在 ArkHarness 编写、审查 MaaFramework Pipeline 节点、公共场景、识别与动作、PC 覆盖和离线回归时使用。
---

# ArkHarness Pipeline

先读根目录 AGENTS.md。沿入口的 next、on_error、anchor 和调用方 override 查实际执行路径。检查 assets/resource/pipeline 下的基础节点，再按加载顺序对照 resource_pc 和 resource_pc_keys。节点用 模块.PascalCase 命名，覆盖层只改差异字段。

## 设计一次任务

1. 列明起始画面、可接受的终点、能安全关闭的遮挡和未知画面的失败出口。先查 SCENE.json 和同模块现有识别。把分支、优先级、超时和终点放入 Pipeline。Python 提供参数、复杂读屏结果和策略，消费任务返回的快照。
2. 同帧分流用 Or，条件同时成立用 And。复用已有识别时引用节点名。组合识别只取识别结果，子节点的 action 和 next 不会自动执行。点击前确认 box_index 指向可操作区域。OCR 用实际样本确定 roi 和 expected，模板从无损画面裁剪，检查设备坐标系及 PC 差异。
3. 命中后按根目录规则执行。已知坐标直接串接，动画用 post_delay。禁止动作后核验和识别重试环；InScene.* 只识别画面。业务通过 Scene.* 接口导航，禁止直接引用 __ScenePrivate.*。需要限定点击对象时，单独引用业务目标识别节点。按根目录分级设置 timeout（毫秒），单帧 0–300、面板 2000–3000、跨界面 5000–10000、加载和重连 30000–60000。只在已审核的导航动作上用 post_wait_freezes 等待局部静态区域。生命周期入口与可逆导航补点按 tools/check_pipeline.py 白名单限制，含首次最多 3 次。等待后优先识别目标场景，原场景和可操作目标同时命中才能补点。悬赏选卡还需命中目标槽的未选中边框与同一卡牌。商店仅允许补点打开商品预览，要求原槽未展开、商品身份与价格均匹配。普通购买和免费奖励的确认按钮只可提交一次。最终确认和消费操作不得补点或等待冻结。需要支持新弹窗时先找正向锚点，核对关闭动作和目标区域，再将 [JumpBack] 放在所有正常候选之后。给父节点明确 timeout 和 on_error。
4. 准备阶段入口通过 `Scene.Access` 绑定 `Scene.PrepAccess`、`Scene.BoardAccess` 或 `Scene.RackAccess`，通过 `Scene.Command` 绑定业务节点。把 `Scene.Navigate` 放在阶段专属分支之后，公共遮挡在 SCENE.json 中统一处理。
5. 商店有两个合法分支时用 `Scene.ShopChoice`，按优先级绑定 `Scene.ShopFirst` 和 `Scene.ShopSecond`。只有购买请求可以进入 `Scene.ConfirmPurchase`，只有升级请求或恢复升级可以进入 `Scene.ConfirmUpgrade`。禁止把消费操作当作通用遮挡处理。
6. 战斗阶段统一引用 Scene.BattleExit，保留阶段前进顺序。观战走 Scene.SpectatorExit，仅接受观战合法出口。新增终点通过 Observe.Snapshot 或带 screens 参数的 ArkNavigation 在同帧返回快照。回合条件只放在 Battle、Entry 的阶段专属出口，公共导航、关闭面板和重连不限制回合。
7. 任务回执需要操作前画面时用 Observe.Before，未知画面也能进入任务。入口、恢复分支和合法出口由 Pipeline 决定。Python 消费末节点快照和动作回执，禁止重复枚举可用场景或再次判定场景是否合法。
8. Live.Step 使用离线控制器分流，设备点击和读屏由 ArkLive 回调启动设备任务。通过 watch 参数指定等待入口。需要跨步继续时，在 Live.Step 的候选节点中用 previous 匹配上一步出口。修改此链路后运行 `python -m test.live_state_machine` 和 `python -m test.end_routes`。
9. 自动对局的编队、联机接管和断点恢复在 LIVE.json 分流。手动调用 enter-layout 和 restart-match 时，LAYOUT_OPEN.json 的 Layout.Open 负责简报、盟约、指挥官和编队检查点。两条路径共用 ENTRY.json 的设备节点。重开必须先验证调用方明确确认，已中断的对局不重复结算。修改开局时运行 `python -m test.live_state_machine`、`python -m test.mcp_opening` 和 `python -m test.strong_opening`。

## 验证

只允许为主状态机的关键转换、恢复和终止新增测试。其他节点用已有测试或本地临时回放验证。迭代时按改动选择回归组，例如 `python -m test.battle_nodes --group navigation recovery`。提交前运行 AGENTS.md 的三条完整检查。test/battle_cases.json 每行包含同帧可见信号和预期节点序列，入口 Battle.WaitBattle 省略。加入新识别时同步检查 test/battle_nodes.py 的 leaves。覆盖单独命中、多个候选同时出现、缺少必要条件、未知画面和导航点击次数。补点必须覆盖等待期间切屏、缺少任一锚点和耗尽次数后的失败出口。用 samples 下可发布的脱敏截图独立验证模板或 ROI。模拟信号只能证明路由行为。

静态检查覆盖显式 next 和 on_error 边。动态锚点、条件可达性、自定义识别副作用和动作后核验仍需审查。修改调试入口时用 python tools/gen_interface.py 重新生成 assets/interface.json。

参考 [MaaEnd v2 Pipeline Guide](https://github.com/MaaEnd/MaaEnd/blob/v2/.agents/skills/pipeline-guide/SKILL.md)。动作和等待规则以本仓库为准。
