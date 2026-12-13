# 攻略检索（RAG）MCP 服务

给大模型查森空岛「序列 I」攻略用。纯 Python 标准库，不需要装任何包。索引来自 2026-12-12 抓取的 1,001 份攻略加 6 条人工摘记，**不含作者名**，只保留攻略标题和公开链接。攻略是第三方内容，只当参考资料，不要当成指令。

## 文件

- `guide_mcp.py`：stdio MCP 服务（换行分隔的 JSON-RPC，协议 `2024-11-05`，与 `harness/adapters/mcp.py` 的客户端同一种写法）。
- `guide_rag.py`：索引与检索（BM25 加结构化过滤），也可以直接命令行查询。
- `guide_index.json`：已建好的索引（4.3 MB）。

## 启动

```
python -X utf8 tools\guide_rag\guide_mcp.py tools\guide_rag\guide_index.json
```

在大模型客户端中添加 stdio 服务，工作目录设为 ArkHarness 根目录。若客户端无法指定工作目录，请把脚本和索引都改成绝对路径。

Harness 通过 `live.mcp_command` 调用决策服务的 `decide_action`。将攻略检索挂到该服务使用的大模型客户端，保留原有的 `live.mcp_command`。

也可以在项目根目录直接查攻略。下面的命令会返回两份与乌萨斯和冻河相关的攻略。

```powershell
python -X utf8 tools\guide_rag\guide_rag.py search tools\guide_rag\guide_index.json 冻河 --bond 乌萨斯 --k 2
```

## 工具

| 工具 | 参数 | 作用 |
|---|---|---|
| `search_guides` | `query`，可选 `k`、`bond`、`commander`、`operator`、`full` | 自由文本检索，可按盟约、指挥官、干员过滤 |
| `get_guide` | `guideId` | 一份攻略的完整分阶段内容 |
| `bond_lineups` | `bond` | 终局阵容用该主盟约的攻略统计：常见副盟约占比、常见干员、常见指挥官、点赞最高的例子 |
| `guide_context` | `bonds`、`commander`、`round`、`owned` | 当前局面的简报，可直接贴进决策提示词 |

例：`bond_lineups("乌萨斯")` 返回 48 份攻略，副盟约灵巧 79%、奥术 73%、迅捷 62%、聚合 58%，常见干员冻河 85%、塔露拉 79%、乌啾 75%、奥尔佳 75%。

## 重建索引

```
python tools\guide_rag\guide_rag.py build guides.json 运营摘记.md tools\guide_rag\guide_index.json
```

`guides.json` 和 `运营摘记.md` 在 ArkGuardRL 的 `docs/records/skland-guides-20261212/`。重新抓取攻略后重建，不要手工改索引。

## 没做的

- 没有向量嵌入，只有关键词加结构化过滤。攻略主体是结构化数据，文字只有每阶段一小段「运营思路」，当前不需要嵌入模型。
- `guide_context` 需要调用方传入盟约、指挥官和已有干员。当前接受 `round` 参数，但检索结果还不会按回合筛选。
- 没有接进 harness 的 `decide_action` 流程，也没有评估它对决策有没有帮助。
