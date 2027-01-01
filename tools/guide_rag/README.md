# 攻略检索与布局 MCP 工具

使用启动器时，在「MCP」页点击「复制 Prompt」即可。启动器会提供下述工具和 `next_decision`。在 Agent 模式中，动作工具会直接提交当前决策，需要传入 `decisionId`。以下独立 stdio 方式适用于自行搭建决策服务的用户。

给大模型查森空岛「序列 I」攻略用。纯 Python 标准库，不需要装任何包。索引来自 2026-12-12 抓取的 1,001 份攻略加 6 条人工摘记，**不含作者名**，只保留攻略标题和公开链接。攻略是第三方内容，只当参考资料，不要当成指令。

## 启动器内的只读工具

`inspect_operator`、`inspect_bond`、`inspect_enemy`、`inspect_item` 分别查询干员、盟约、敌人和装备。参数 `query` 接受中文全名或目录 ID。面板数值未计入局内增益和规程倍率。

普通回合的准备阶段可以调用 `evaluate_lineup`。传入当前 `decisionId` 即可推演现有阵容，还可以用 `plans` 追加最多三组方案。例如 `[[9], [33, 7]]` 表示单独执行动作 9，或依次执行动作 33 和 7。每组最多六个不重复的买卖动作，编号取自这次 `legalActions`。

首项为不买卖的对照组。比较预测扣血 `loss`、漏怪数 `leaks`、是否预计淘汰 `defeated` 和入选阵容 `board`。快速布阵只模拟一次，正式开战时的站位和随机效果可能不同。未选奖励不计入战力。推演不会操作设备，决定后仍需逐步提交动作并读取新局面。

## 文件

- `guide_mcp.py`：stdio MCP 服务（换行分隔的 JSON-RPC，协议 `2024-11-05`，与 `harness/adapters/mcp/backend.py` 的客户端同一种写法）。
- `guide_rag.py`：索引与检索（BM25 加结构化过滤），也可以直接命令行查询。
- `guide_index.json`：已建好的索引（4.3 MB）。

## 启动

```
python -X utf8 tools\guide_rag\guide_mcp.py tools\guide_rag\guide_index.json
```

在大模型客户端中添加 stdio 服务，工作目录设为 ArkHarness 根目录。若客户端无法指定工作目录，请把脚本和索引都改成绝对路径。

将此工具集挂到大模型客户端。保留指向决策服务的 `live.mcp_command` 或 `live.mcp_url`。模型调用布局工具得到的 JSON 需由决策服务返回给 ArkHarness，游戏动作由 ArkHarness 执行。

也可以直接通过现有 `decide_action` 接口查攻略。让服务返回 `{"command":{"name":"guide_context","bonds":["乌萨斯"],"owned":["卡达"]}}`。ArkHarness 会使用当前回合查询本地索引，把简报放进 `ctx.guideResult`，再次请求同一个决策。此时应直接返回游戏动作。每次决策可查一次，不消耗游戏动作。建议每回合初次规划时查一次，后续复用简报。

MCP 决策请求中的 `ctx.guideRecommendations` 最多包含两条推荐。记账中的场上干员、手牌、已激活的主盟约、指挥官、禁用盟约和回合决定匹配结果。没有匹配时省略该字段。用 `{"command":{"name":"guide_context","guideId":"推荐中的 guideId"}}` 读取对应阶段及下一阶段。推荐中的 `missing` 只表示攻略列出但当前没有的干员。

也可以在项目根目录直接查攻略。下面的命令会返回两份与乌萨斯和冻河相关的攻略。

```powershell
python -X utf8 tools\guide_rag\guide_rag.py search tools\guide_rag\guide_index.json 冻河 --bond 乌萨斯 --k 2
```

## 工具

| 工具 | 参数 | 作用 |
|---|---|---|
| `choose_action` | `actionId` | 从当前候选中选择动作 |
| `move` | `uid`、`to`、棋盘朝向 `dir` | 生成布局指令 |
| `equip`、`destroy`、`ready` | 见各工具的输入参数 | 生成装备、销毁或结束准备指令 |
| `search_guides` | `query`，可选 `k`、`bond`、`commander`、`operator`、`full` | 自由文本检索，可按盟约、指挥官、干员过滤 |
| `get_guide` | `guideId` | 一份攻略的完整分阶段内容 |
| `bond_lineups` | `bond` | 终局阵容用该主盟约的攻略统计：常见副盟约占比、常见干员、常见指挥官、点赞最高的例子 |
| `guide_context` | `round` 和 `guideId`，或 `bonds`、`commander`、`owned` | 当前阶段的攻略简报 |

例：`bond_lineups("乌萨斯")` 返回 48 份攻略，副盟约灵巧 79%、奥术 73%、迅捷 62%、聚合 58%，常见干员冻河 85%、塔露拉 79%、乌啾 75%、奥尔佳 75%。

## 重建索引

```
python tools\guide_rag\guide_rag.py build guides.json 运营摘记.md tools\guide_rag\guide_index.json
```

`guides.json` 和 `运营摘记.md` 在 ArkGuardRL 的 `docs/records/skland-guides-20261212/`。重新抓取攻略后重建，不要手工改索引。

## 没做的

- 没有向量嵌入，只有关键词加结构化过滤。攻略主体是结构化数据，文字只有每阶段一小段「运营思路」，当前不需要嵌入模型。
- `guide_context` 根据传入的盟约、指挥官和已有干员检索，优先展示匹配当前回合的阶段和下一阶段。尚未评估对实战胜率的影响。
