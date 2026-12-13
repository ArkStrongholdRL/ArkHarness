# hyouv 模型接入

本分支的 `config.yaml` 已选择 [strong v0.7.0](https://github.com/hyouv/strong/releases/tag/v0.7.0) 的 `distill_run02_abyss_best.pt`。[sp-coop 教师 B 的历史调研](../archive/sp-coop/README.md)单独归档。当前权重没有固定复奏。

部署时把权重放入 `models/`，在 `paths.newsim_engine` 的同级目录克隆 `git clone --depth 1 --branch v0.7.0 https://github.com/hyouv/strong.git hyouv-strong-v070`，安装 requirements-screen.txt 中的依赖。权重和上游源码仅在本地保存。用原入口 `& ./.venv/Scripts/python.exe -B -m harness.live --new` 开局。Strong 存档位于 `logs/live/strong/`，R4 原存档保留。

准备阶段用上游 actionsFor 从 Harness 的影子局面生成候选，使用原版 encode_frame 和 act_single 确定性推理。日志 strong.action 保留模型动作，移动后继续决策，只有 g.ready 提交开战。实机撤回自动分配空手牌槽。主动指令、指令替换和个人选择尚无完整的模型执行通路。

## 适配器边界

[Strong 适配器](../../harness/adapters/strong.py)在单人开局调用模型选择指挥官和盟约组。模型可以确认界面当前高亮的组。选择盟约组会改变禁用列表，模型没有单独输出主盟约。

直播插件通过 core 取得所选动作的概率。当前接口不接受外部指定指挥官或主盟约。其他模型的能力见[适配器说明](../../README.md#模型适配器与插件)。
