# 网页卫侧 Agent 任务书 · Harness 房间 v1

请在 ArkStrongholdRL/Stronghold-Protocol 实现真机房间。目标站点为 ark.harco.top。玩家在网页操作真实游戏，ArkHarness 从玩家电脑主动连接现有 /ws。请完成服务端、网页 UI、协议校验、测试及部署说明，保留普通对局和 ark-play-core 兼容性。先读仓库约定，未经授权不部署生产环境。

## 房间与权限

复用原生 WebSocket、hello/welcome 和网页会话。增加独立的 Harness 房间类型，隔离普通匹配、战绩、回放和房间广播。Harness 是局面来源，唯一配对的网页玩家是操作者。网页输入房号和一次性配对码，后端限速、限次、设短有效期并原子消费。配对码只发创建者，不进入公共 room.state、URL、遥测或日志。按连接和房间校验每条消息的角色，禁止跨房操作。断线即关闭本次控制会话，清空待处理操作，禁止自动补发或代打。

## 约定的 Harness ↔ 服务器消息

同一 /ws，UTF-8 JSON 文本，每条上限 64 KiB。以下为完整顺序，除原生 hello 外，harness.* 使用下面的专用事件，不依赖通用 ok。浏览器与服务器内部如何通信由网页卫实现。

1. Harness 发 `{"t":"hello","rid":1,"name":"ArkHarness","version":1,"noReplace":true}`，收到原生 `welcome`，version 为 1。
2. Harness 发 `{"t":"harness.create","rid":2,"version":1}`。只回创建者 `{"t":"harness.created","version":1,"code":"ABCD","pairCode":"随机配对码"}`。配对码用至少 128 位随机数的 base64url 无填充编码。成功配对后推送 `{"t":"harness.paired"}`。此时才允许读取本地 MCP。
3. Harness 推送 `{"t":"harness.status","status":"idle"}`，状态还可能是 starting、waiting、ended。ended 后结束。状态消息不承载动作。
4. 每次决策推送 `{"t":"harness.frame","revision":1,"screen":"prep","round":3,"state":{"config":{},"match":{},"self":{}},"legalActions":[],"selectedUid":null,"manualLayout":true,"makeRoom":false}`。示例省略实际局面内容。revision 是本连接内单调递增的正整数，快照完整替换，不做增量合并。每个 legalActions 元素含 id、name、command，按 command 渲染，提交 id。
5. 服务端只转发一次明确的玩家操作，例如 `{"t":"harness.act","revision":1,"action":{"type":"select","actionId":3}}`。每个房间同时最多一个请求在途。Harness 回 `{"t":"harness.result","revision":1,"accepted":true}` 或 `{"t":"harness.result","revision":1,"accepted":false,"error":"原因"}`。true 仅表示已交给 MCP，锁定旧帧直到新帧。false 保留当前帧供改选，旧 revision 的回复不能解锁新帧。连接中断或结果不明时不重试。服务端可发送 room.closed 或 error 终止。
6. 心跳用 WS ping/pong。服务器不得要求 Harness 下载站点代码、参与战斗 Worker、上传战果或暴露本机 MCP 凭据。

## 用户操作

- 所有枚举动作均发 select。包括选盟约、指挥官、自选组合、公共选卡、奖励、买卖、升级、冻结、刷新及自动布阵结束。优先按当前 command 和物理槽位映射，未知开局选项保留合法列表按钮。详情查询、预览和拖动取消留在网页本地。
- 准备期的主动指令也走 select。按 `clickCommand` 显示指挥官和费用，按 `command` 的 `targetUid` 匹配可拖动目标。仅显示当前 legalActions 列出的指令。费用见 state.self.activeCommand.currentCost。
- 使用投机骰子后，等待新的 `screen="command"` 帧。按 `commandChoice.slot` 从 `state.self.commandDraft.cards` 读取 title 与 effectId，显示实际识别出的两个或三个选项。仅用 select 提交对应 actionId，不提交自拟的 effectId。
- 免费领奖也可能是 `screen="prep"` 且 manualLayout 为 false。此时按 `reward.slot` 索引 state.self.shop.rewardOffer.slots，仅展示当前领取选项。
- 仅 manualLayout 为真时额外支持以下 action。UID 保留真机整数。移动用 `{"type":"move","uid":1,"to":{"area":"board","row":9,"col":3},"dir":"RIGHT"}` 或 `{"type":"move","uid":1,"to":{"area":"hand","idx":0}}`。只允许手牌上场、场上移动或撤回，禁止手牌间拖动。部署和交换都需满足落点地形限制，拒绝后可在原帧改选。方向为 LEFT、RIGHT、UP、DOWN。
- 装备用 `{"type":"equip","itemUid":2,"targetUid":1,"replaceSlot":0}`。self.board / hand 中的 items 按原始顺序列出 ID，满槽常驻装备须先让玩家明确选择原槽，左槽为 0、右槽为 1，同名装备也按槽位选择。消耗品不带 replaceSlot。销毁用 `{"type":"destroy","uid":2}`，保留布阵就绪用 `{"type":"ready"}`。
- makeRoom 为真表示免费招募被拒，只能从合法列表出售或移动。禁用其他操作。禁止接收任意 RPC、脚本或设备坐标。

## 场景与出怪

按 state.config.modeId / difficulty、state.match.stageId / round / factions / bossId / hiddenBossId、state.self.deployField / deployTiles 和 nextEnemies 设置地图、首领视角、可部署格和敌情。nextEnemies 含 enemyKey、count、gate、fly、elite、boss，字段可能缺失。以真机给出的内容覆盖网页随机生成逻辑。按 state.self 的 shop、hand、temp、board、funds、lp、bonds 和 match.sp 等更新操作界面。缺少数据时显示未知，不生成假商店、假队友或假奖励。

网页战斗仅作可选预演，未观测的路线与出怪时间可按模板估算并标注。不能自行结算、扣血、发奖励、推进真实回合或用推演结果覆盖下一帧。没有决策帧时显示等待真机。

## 验收

用两个独立客户端验证配对、改选、过期和重复操作、断线、非法角色、只读详情、满装替换、满手腾位、Boss 视角和跨回合同步。验证普通房间不受影响。联调时先用 ArkHarness 的 python -m tools.web_bridge --replay <decisions.jsonl> --url ws://127.0.0.1:端口/ws，回放只按历史顺序前进，不执行真机操作。报告实际通过项和未覆盖项。
