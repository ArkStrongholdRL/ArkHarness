# hyouv 模型接入

本分支的 `config.yaml` 已选择 [strong v0.7.0](https://github.com/hyouv/strong/releases/tag/v0.7.0) 的 `distill_run02_abyss_best.pt`。下方 sp-coop 教师 B 的调查对应另一套架构，不能据此认定该 Release 为复奏专用权重。

部署时把权重放入 `models/`，在 `paths.newsim_engine` 的同级目录克隆 `git clone --depth 1 --branch v0.7.0 https://github.com/hyouv/strong.git hyouv-strong-v070`，安装 requirements-screen.txt 中的依赖。权重和上游源码仅在本地保存。用原入口 `& ./.venv/Scripts/python.exe -B -m harness.live --new` 开局。Strong 存档位于 `logs/live/strong/`，R4 原存档保留。

准备阶段用上游 actionsFor 从 Harness 的影子局面生成候选，使用原版 encode_frame 和 act_single 确定性推理。日志 strong.action 保留模型动作，移动后继续决策，只有 g.ready 提交开战。实机撤回自动分配空手牌槽。主动指令、指令替换和个人选择尚无完整的模型执行通路。

## sp-coop 调查

基线为 ArkHarness 9fff848。上游固定在 [sp-coop 190db70](https://github.com/hyouv/sp-coop/tree/190db70c761a06268ab26a4dfc6de23d54df63a8/experiments/coop-target-layout-v062)，下文的上游路径相对此目录。

## 权重与复奏

本地 NEWSIM 目录把指挥官复奏映射为 `band_bonus`，被动为每回合首次晋升精锐额外获得一次奖励。棋子复奏是 `chess_char_2_07_a/b`，两者独立。

`config/distill-solo-v4-abcd.json` 将教师 B 标为 `band_bonus`，指定 `runs/solo_v4_arch_b_hard_to_abyss_20261210/best.pt`。这是训练机上的路径。检查了该提交和 [B 训练分支](https://github.com/hyouv/sp-coop/tree/5c388da636b33520e46cb05610510e221ee19b74/experiments/coop-target-layout-v062)，均未找到该权重。B 的训练配置禁选陈、乌萨斯指挥官和 ursusShip，仍允许多个指挥官。蒸馏脚本让四位教师在相同种子下自由选人，M0 学生混合四份轨迹。复现 B 需要教师权重、对应的代码提交及目录数据，胜率需另行评测。

## 接口

1. 在 `harness/decision.py` 的后端工厂之前区分模型。R4 的 `spec` 和 189 位掩码无法表示上游分层动作。按上游 `layout_rl/checkpoint.py` 核对 `target-layout-checkpoint/2`、`five-variable-inventory-views+layout_flag+growth_geom/3`、`economy19+joint_roster_layout145/2` 和 solo 变体。用 config 构造 TargetPolicy 并严格载入 state_dict。
2. 由 sidecar 映射一帧有稳定 UID 的局面，按 `src/layout_session.mjs` 构造可选动作和 layout_spec。上游 `layout_rl/observation.py` 编码自身和四个座位视图，每个视图至少 121 个 token。核对单人空座、完整 temp 溢出、地形、敌方及成长特征。实机看不到的字段要先用同局模拟器快照量化差异。禁止为此扫描全盘。
3. 用 `layout_rl/inventory_codec.py` 解码 19 类动作和各自的来源、目标、选项。按 UID 和实际槽位转换，推理前屏蔽执行器不支持的分支。当前 `harness/opening.py` 按局轮换指挥官，复奏专项回放需固定 band_bonus。首次晋升要覆盖连续两次奖励、第二次满手、跨轮重置。
4. PREP 的 g.ready 触发目标解码。按 `layout_rl/model.py` 的 decoded_plan 取 operators 和 summons。候选含场上和手牌，144 表示留在场外，其余按 36 格乘四向解码，行 9–12，列 2–10，方向顺序 RIGHT、UP、LEFT、DOWN。保留 UID、过滤留手者，把每个目标转换成 `{uid, to: [row, col], dir}`。用选择结果构造 build_layout_state，再交给 plan_layout。召唤物按 ownerUid 和 tokenId 单独关联。接入点应在 `harness/end_turn.py` 的 plan_end 之前，避免旧规则提前卖人、重选阵容。界面执行继续使用 MaaFW。
5. 首先离线对比上游原帧和映射帧的 token、合法动作、贪心选择及最终阵型。通过后再验证实机。旧 R4 棋谱仅可验证状态转换和执行计划。

## 已验证范围

用本地 game20 第 13 回合首个有状态的决策，将 8 名场上干员按 decoded_plan 的字段格式重建，保留账本 UID。用 m02 校准运行 plan_layout，原阵型产生 0 步，将 UID 32 原地改向右产生撤回和重新部署 2 步，重复目标格被拒绝。该实验只覆盖干员目标转换，未运行教师推理、召唤物解码或实机动作。
