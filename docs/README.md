# ArkHarness 使用指南

[返回首页](../README.md) · [单帧识别与离线回放](vision-replay/README.md)

## 下载说明

请在 [GitHub Releases](https://github.com/ArkStrongholdRL/ArkHarness/releases) 查找以 `-windows-x64-portable.zip` 结尾的便携包。完整解压后双击 `ArkHarness.exe`，按[使用说明](../packaging/README.md)检查连接。仓库的「Download ZIP」只有源码，需要自行配置环境和资源。

## 首次准备

从源码运行需要 Windows、Python 3.12、uv 和 Node.js。使用模拟器时准备 ADB 并将分辨率设为 **1280 × 720**。以下命令在项目根目录的 PowerShell 中运行。

### 1. 安装依赖

```powershell
uv sync --locked
$run = '.\.venv\Scripts\python.exe'
```

首次同步会创建项目虚拟环境，按 [uv.lock](../uv.lock) 安装 Windows x64、Python 3.12 对应的依赖，包含 CPU 版 PyTorch 和 HUD。已有自行安装的依赖需要保留时，使用 `uv sync --locked --inexact`。

### 从工作区启动

在 Windows 上可直接执行 `& $run -B -X utf8 -m tools.launcher`。如果想双击启动，在项目根目录执行一次下面的命令，生成本地 `ArkHarness.exe`。

```powershell
& $run -B tools/package_windows.py --launcher-only
```

启动器在有随包运行环境时优先使用 `runtime`，否则使用仓库的 `.venv`。两者同时存在时，在根目录 `.env` 单独写一行 `ARK_HARNESS_DEV=1` 可指定开发环境。窗口标题会显示「开发版」。

打开界面后会在后台预热 PyTorch。启动器的「检查连接」只检查设备、截图和界面识别，完整模型检查可用命令行 `--probe`。开始或继续时才读取对局代码、模型和 Pipeline，修改后重新启动对局即可。修改启动器界面后请关闭窗口再打开。只有修改 C# 入口或 EXE 图标时才需要重新编译入口。

### 2. 配置设备和模型

Portable 的「对局」页可选择复奏、复奏β 或 MCP。Full 额外提供 Strong 和 PyTorch。复奏和复奏β均可用于个人模拟和联合模拟，联合模拟尚未评测。「设备」页可切换以下连接方式，切换后用底部的「检查连接」验证设备。模拟器画面请设为 1280 × 720。

| 连接方式 | 所需设置 |
| --- | --- |
| MuMu | 安装目录、ADB 程序和实例地址。使用 MuMu 增强截图 |
| ADB | 自动搜索本机设备。可在下拉框中选择，也可手动填写 adb.exe 和实例地址或序列号 |
| AVD Extras | 本机 Google Android Emulator，选择 `emulator-5554` 等序列号。AVDExtras 共享内存截图，MaaTouch 触控。详见 [AVD 配置](macos/README.md#android-emulator) |
| ModAVD Extras | 自动搜索并填入 ModAVD 安装目录、adb.exe 和设备地址。手动选择安装目录时应包含 `extras/modavd_extras.dll`。截图和输入都使用 Extras，需要 MaaFramework 6.0 |
| Win32（实验） | 选择正在运行的游戏窗口 |

开发时可用 **Win32 IPC** 让普通权限的启动器和调试脚本复用管理员端。只打开一个游戏窗口，在项目根目录的管理员 PowerShell 运行 `.\.venv\Scripts\python.exe -m tools.win32_provider`，按下表追加参数。启动器选择 Win32 并勾选「IPC（开发）」。脚本设置 `device.controller: win32` 和 `device.win32_ipc: true`。每次只连接一个客户端，调试结束用 Ctrl+C 关闭管理员端。

| 输入方式 | 管理员端参数 | `device.win32_input` |
| --- | --- | --- |
| 前台（推荐） | 无 | `seize` |
| 后台触控 | `--anchored-touch` | `anchored_touch` |
| 后台（实验） | `--background` | `window_pos` |

当副屏位于主屏左侧或上方时，后台触控需要包含[虚拟屏幕坐标修复](https://github.com/MaaXYZ/MaaFramework/issues/1645)的 Win32 控制模块。重装 maafw 可能覆盖本地替换的 DLL。

默认读取项目根目录的 `config.yaml`。首次从源码运行时，如果还没有该文件，复制 [config_example.yaml](../config_example.yaml) 并改名为 `config.yaml`，按本机安装位置修改盘符、地址和路径。

| 设置 | 用途 |
| --- | --- |
| `device.mumu`、`device.adb`、`device.address` | MuMu 安装目录、ADB 程序和实例地址 |
| `paths.engine`、`paths.newsim_engine`、`paths.catalog` | 引擎、V3_1_1 引擎和游戏数据目录 |
| `paths.models`、`live.policy` | 模型目录和本次使用的权重文件 |
| `live.multi` | `false` 为个人模拟，`true` 为联合模拟 |
| `live.games`、`live.loop` | 指定对局数，或开启连续运行 |
| `live.overrides` | 启用额外的指挥官、经济和朝向规则，默认关闭 |
| `live.save_battle_layout` | 记录部署和开战前的布局，所有地图均采集部署截图和同名 JSON |
| `live.recognition_overlay` | 在 Windows 游戏窗口上叠加本次读屏的识别结果，默认关闭 |
| `live.observe_record` | 观战采集，默认关闭。开启后将回放存到 `logs/observe/<会话>/gameXX/`。准备阶段识别不确定的棋子显示橙色名牌，点击名牌可改干员、朝向、金色、阶级或标为空位，可撤销。标注绑定打开菜单时的那一帧，同一干员同一视角只留一条样本，换人即新样本；未标注的样本保留最难的一帧，状态为 `pending`，不可直接当训练真值。样本写入同目录的 `samples/`，协防快照共用同一格式。面板标题右侧的 ◆ 隐藏或显示棋子标记，▾ 折叠面板 |
| 观战手动识别 | 游戏窗口在前台时按 `Ctrl+Alt+F9` 暂停自动观战并识别当前棋盘。切换队友后再次按下重拍，按 `Ctrl+Alt+F10` 返回。开启采集后，原图、棋盘预测和手动标注单独保存到 `logs/observe/<会话>/others/gameXX/` |
| `hud.enabled`、`hud.danmaku_room` | 直播面板开关和直播间号。不使用直播时关闭面板 |

仓库配置选择 [Lifted](../models/lifted/README.md)。引擎、游戏数据、OCR 文件和权重需要另行准备。切换模型请查看[文件清单](../models/README.md)。

### 3. 准备识别资源

运行 `python tools/fetch_ocr.py`，从 MaaCommonAssets 下载 PP-OCRv6 small 到 `assets/resource/model/ocr/` 并校验，然后导出游戏数据目录。

```powershell
& $run -X utf8 -m harness.catalog
```

切换引擎或数据版本后重新导出目录。仓库自带的 `assets/resource/model/ocr/digits/` 包含自训 v4 识别器和数字字典，仅用于 `only_rec: true`。需要检测文字位置时使用默认的 Small 模型。更新 Small 时保留 `digits/`。

## 启动

启动模拟器并确保 ADB 已连接。官服账号已登录时，可以直接从模拟器桌面打开「卫戍协议」。脚本会点击 START 和「开始唤醒」，从首页活动横幅或「终端 → 卫戍协议·规程」进入活动。按 `live.multi` 停在个人模拟或联合模拟页，不开局、不匹配。

```powershell
& ./.venv/Scripts/python.exe -B -m harness.live --entrance-only
```

登录时会自动关闭「今日配给」、月签到和公告页。首次登录和游戏更新仍需手动处理。只想检查连接可用 `--probe`，它会打印当前界面、模型和设备信息，不会点击游戏或更改配置。

```powershell
& ./.venv/Scripts/python.exe -B -m harness.live --probe
```

检查通过后，建议先用 `games: 1`、`loop: false` 跑一局。下面三条命令按需要选一条。

```powershell
# 开新局，个人模拟可直接从模拟器桌面启动
& ./.venv/Scripts/python.exe -B -m harness.live --new

# 继续对局，入口明确显示没有进度时自动开新局
& ./.venv/Scripts/python.exe -B -m harness.live --resume

# 在任意回合接管当前局，按 live.multi 选择个人或联合模拟
& ./.venv/Scripts/python.exe -B -m harness.live --attach
```

- **接管当前局**　选好模式和模型，在任意回合的准备界面点击「接管当前局」。战斗、等待就绪或结算时会等到准备阶段，期间遇到选牌请手动完成。地图被遮挡时，在按钮旁手选地图，命令行可加 `--attach-stage M02`（按实际地图替换）。接管会新建独立存档，只运行这一局。无法从画面还原的历史操作不会补记。
- **继续对局**　启动器的「继续对局」和 `--resume` 共用入口。个人模拟显示「独立模拟」时自动开新局，显示「当前回合」但缺少本地存档时保留进度并停止。联合模拟沿用私人房流程，不会自动搜寻队友。
- **连续开局**　设置 `live.loop: true` 和 `live.mode: auto`，使用 `--new`。按 `Ctrl+C` 停止脚本。
- **保留当前对局**　保持 `live.restart: false`。开启 `restart` 后执行 `--new` 会先结束旧局。
- **联合模拟**　设置 `live.multi: true`，手动建好或加入私人房后用 `--new` 启动。房主选「不搜寻队友」并等队友就绪后再运行，脚本会点击「协议启动」。非房主会就绪并等待房主开局。续跑时保持同一份多人配置。
- **多人结算**　自己被淘汰后脚本等待同盟结算。`passedRounds` 记录同盟通过回合数。达到设定局数后停留在结算页，可手动选择「回到同盟」。

### 指定配置文件

旧配置升级时，请删除整个 `sim` 段，以及 `live` 下的 `seed`、`normal_layout`、`stage`、`holding_ids`、`rescan_holdings`、`board_occupancy_model`、`inspect_panels`、`once`、`probe` 和 `entrance_only`。随机种子固定为 0，规则布阵默认用于普通关。连接检查和进入活动改用 `--probe` 和 `--entrance-only`。

用 `--config` 为本次运行选择一份完整的 YAML 配置。文件路径相对当前工作目录，也支持绝对路径。配置内的相对路径仍以项目根目录为基准。优先级依次为 `--config`、环境变量 `ARK_HARNESS_CONFIG`、根目录的 `config.yaml`。

例如，本地已有 `models/r4/config.yaml` 时，可用同一份配置导出目录并开局。续跑时把 `--new` 换成 `--resume`。

```powershell
& ./.venv/Scripts/python.exe -B -m harness.catalog --config models/r4/config.yaml
& ./.venv/Scripts/python.exe -B -m harness.live --config models/r4/config.yaml --new
```

### 续跑与排查

续跑时保持原模型、引擎和模拟器对局一致。脚本按存档读取已记录的格位。如果提示位置无法读取，先保留现场和日志，避免手动移动干员后继续使用旧账本。

| 模型 | 对局记录 |
| --- | --- |
| Strong | `logs/live/strong/game*/` |
| Lifted | `logs/live/lifted/game*/` |
| R4 | `logs/live/r4/game*/` |
| 其他本地策略 | `logs/live/game*/` |

每局的 `state.json` 保存续跑状态，`decisions.jsonl` 记录观测、决策和执行结果。设置 `live.save_battle_layout: true` 后，所有地图的 `deployment` 都会记录每次部署、移位或撤回后的棋盘、手牌和装备栏，并保存截图和同名 JSON。`starting battle` 记录最终布局。

训练 field 装备栏识别时，使用部署截图和同名 JSON 的 `equipment` 字段。五格从左到右排列，空位为 `null`，非空格记录 `screenSlot`、`kind`、`id`、`name`、`tier` 和 `isGolden`。标签来自记账，只包含独立装备栏，排除已穿戴装备和隐藏队列。裁剪时使用与截图视图对应的坐标。

训练整备区识别时，将截图与同名 JSON 配对，使用[整备区标定](../assets/calib/hand.json)中商店收起时的 `normal` 坐标。JSON 的 `hand` 与日志的 `battleLayout.hand` 相同，从左到右固定 10 格，空位为 `null`。标签来自记账，未经画面核验。建议先排除 `handUncertain: true` 的样本，再抽查遮挡、动画和错账。相邻帧可能重复，训练集与验证集请按对局划分。

### 识别叠层

在启动器「设置」页把「识别叠层」切到「开启」后启动任务，或在配置中设置 `live.recognition_overlay: true`。叠层保留最近一次读屏的标签，内容、位置、提示颜色或窗口尺寸变化时才重绘。动作执行后，标签会保留到下一次识别或离开准备阶段。窗口失焦或最小化时暂时隐藏。叠层不额外截图，鼠标点击可穿透。

- **模拟器** 支持按窗口标题自动定位 ModAVD 和 MuMu。若窗口未识别或标记偏移，保持模拟器在前台，将鼠标依次移到游戏画面左上角和右下角，各按一次 `Ctrl+Alt+F8`。避开工具栏和黑边。校准仅本次运行有效。
- **Win32** 直接绑定启动器选中的游戏窗口，按 16:9 客户区定位，无需手动校准。

### 单人开局

启动器按已安装的决策模型显示指挥官和盟约。切换模型或模拟模式会重置选择。选择「自动」沿用适配器的开局策略，此时盟约列表只显示所有候选指挥官都支持的选项。指定目标后，启动器把 ID 写入 `live.commander` 和 `live.bond`，新局生效。

| 决策方式 | 可指定的指挥官 | 盟约选择 |
| --- | --- | --- |
| Lifted | 复奏 | 优先使用选定的主盟约 |
| 复奏、复奏β | 复奏 | 乌萨斯、莱塔尼亚、叙拉古、维多利亚、炎 |
| R4 | 杰西卡、华法琳、复奏 | 简报时保留指定盟约 |
| Strong、MCP | 当前模式有头像模板的被动指挥官 | 简报时保留指定盟约 |

「保留盟约」只影响简报分组。复奏和复奏β分别使用 `models/adapter/models/` 下的 `fuzou-multi.pt` 和 `fuzou-latest.pt`，需要交付包中的 `engine/` 和 PyTorch。β 是续训快照。铃兰的主动技能尚未接通。

适配器在 `harness/adapters/profiles.py` 声明指挥官 ID 到有序盟约 ID 的映射。启动器据此生成选项，运行时在 `Capabilities.describe()` 的 `opening.commanders` 中公布映射，并在单人开局校验指定组合。

### 自选编队

使用复奏、复奏β、Lifted 或 R4 时，先在游戏的六个候选位中放入赤刃明霄陈和莫菲丝，位置不限。开局按名字识别，炎被禁用时跳过赤刃明霄陈，维多利亚被禁用时跳过莫菲丝。缺席的候选不会被其他干员替代。

适配器通过 `Capabilities.squad_picks` 声明最多两名干员的游戏内全名。Strong 保留当前选择。MCP 在单人模式下从页面上识别到且符合盟约限制的候选中选零到两人。中途接入时如果缺少本局盟约信息，保留当前选择。

### 空场样张

首回合读到空场时，脚本把当前 1280 × 720 原图保存到 `samples/empty-board/<stageId>.png`。每张地图只留一张，已有文件不会覆盖。商店展开和收起时的棋盘坐标不同，做模板匹配时请先区分视角。

### 持仓推演与商店识别

运行时用规则引擎的持仓账本维护干员、朝向、手牌和装备。普通地图连续进入下一回合时，沿用没有变化的区域。准备画面的已有截图用于发现冲突，模糊预测不会覆盖已知身份。可以确定落点和身份的固定奖励直接记账。已提交的物资选配在落点唯一、占用相符且没有合成时直接入账。部署数相符且能看到相邻干员时，伸入上一格的无名轮廓不会单独触发棋盘重读。手牌中唯一一份已升阶干员不会因同名普通卡预测而降阶，位置冲突优先复核涉及的槽位。断线重连和中途恢复会重新校准。决策日志中的 `carriedAreas` 记录跨回合沿用的区域，`projectedGrant` 记录推演的固定奖励，`reads` 记录仍需校准的区域和原因。

单一装备池的回合赠装可复用下方的原图索引。按空槽顺序在池内匹配图标，先在账本副本上推演整批入库和已穿戴装备的合成，再核对装备栏占用和金色光效。全部相符后才入账，日志的 `projectedPool` 记录抽取和合成后的 ID。缺失索引、候选不唯一、装备架内合成或画面与推演冲突时，按可确定的范围校准。

卖出干员触发随机赠卡时，先按空位顺序确认新手牌。若装备原样返还，只核对返还槽。若新卡额外赠送一件池内装备，按图标和账本推演合成，金色光效有疑问时单查该槽的详情。首领地图只对手牌卖出启用这条路径。部署人数冲突、有升阶风险、赠装无法确定或中途恢复时，仍扩大读取范围。

棋盘相邻格重叠且上方占用缺少身份时，改用界面剩余位置数。棋盘复核成功后，按这次复核更新部署数，避免旧读数触发重复校准。交易比较允许模拟器为未变动且朝向未知的干员填入默认向右，账本继续保留未知朝向。

普通商店先复用仍与当前卡面一致的商品。若本地有 Stronghold-Protocol 的资源目录，运行以下命令为移动端建立可选的干员立绘和装备图标索引。目录应包含 `char/portrait/` 和 `item/`。

```sh
python -m tools.build_shop_templates /path/to/Stronghold-Protocol/public/assets
```

索引保存在 `.local/shop-templates.npz`，只在本机使用。更新资源后重新生成并重启运行进程。移走索引并重启即可停用。匹配器检查最佳相似度、与次佳候选的分差以及当前目录中的 ID 唯一性。命中时 `shopEvidence` 标注 `source=template`，其中 `similarity` 是图像相关系数。缺失索引、布局不匹配或存在歧义时继续使用分类模型。替补干员仍需结合品阶和盟约消歧，价格可能受折扣影响时读取画面。

普通商店和免费奖励共用[商店卡面分类模型](https://modelscope.cn/models/HarcoChen/ArkHarness-ShopRecognition)。模型未命中时读取名称，只有同名跨品阶或需要模糊匹配时才读取品阶。OCR 兜底的卡面和候选信息按图片内容去重，保存在 `samples/shop-ocr/`，候选 ID 需要人工复核。训练脚本 `python -m tools.train_shop_faces` 只读取 `samples/shop-portraits/` 及其 `newsim/` 子目录中的已标注样本。

### R4 单人规程 20

把 `paths.newsim_engine` 指向 R4 对应的训练引擎，设置 `live.policy: models/r4/upper-r4-42941376.pt` 和 `live.multi: false`，重新运行 `harness.catalog` 后用 `--new` 启动。R4 使用规则布阵。需要逐步确认时可以使用 `mode: confirm` 并关闭循环。

## LLM 接入

单人模式从第 0 回合开始规划。Agent 先选保留的盟约组，再选指挥官和自选编队。用户指定的盟约、指挥官优先。指挥官候选限当前模式支持且有头像模板的被动指挥官，不会自动换成另一名。联合模拟沿用原开局流程。

开局的 `bondGroup`、`commander`、`squad` 阶段都用 `choose_action` 选择当前 `legalActions` 中的编号。只有一个选项时自动跳过。可根据首领、盟约效果和指挥官被动，在 `guide_context` 中按第 1 回合查询开局攻略。

在「对局」页选择 MCP，直接点「继续对局」或「开始新局」。个人模拟的「开始新局」会放弃旧局。

1. 点击「复制 Prompt」，发给支持本机 MCP 的 Agent。首次使用时，Agent 可按提示为 Codex、Claude Code 或其他兼容客户端注册 ArkHarness。若客户端要求重开会话，请在新会话里再发一次 Prompt。
2. 开局、续局和停止由启动器控制。Agent 用 `next_decision` 等待局面。若返回 `idle`，在启动器中选择「继续对局」或「开始新局」即可。
3. Agent 每回合用 `guide_context` 查攻略，带当前 `decisionId` 提交动作。首条决策从 Agent 取到局面后开始计时，单次限时 180 秒。点击「停止」会解除等待。游戏内倒计时仍会继续。

重开启动器后再次复制 Prompt 即可复用注册。移动安装目录后需更新客户端中的服务路径。仅向可信的 Agent 授予工具权限。

### 已有决策服务

如果已有提供 `decide_action` 的服务，可以从命令行启动对局。在 `config.yaml` 的 `live` 段设置 `backend: mcp`，HTTP 服务填写 `mcp_url`，stdio 服务填写 `mcp_command`。

[适配器](../harness/adapters/mcp.py)会把对局状态和候选动作 `legalActions` 发给决策服务。服务可从中选一个动作，将它的 `id` 作为 `actionId` 返回。也可先请求本地攻略，收到 `ctx.guideResult` 后再返回动作。详见[攻略与布局工具](../tools/guide_rag/README.md)。

## 直播与录像

HUD 是直播画面上显示胜负、模型动作和概率的面板。默认同步时已安装所需依赖。关闭 `config.yaml` 的 `hud.enabled` 后，可以用 `uv sync --locked --no-group hud` 跳过 HUD 依赖。

在直播姬添加浏览器素材，或在 OBS 添加浏览器源。完整直播布局使用 `http://127.0.0.1:8765/?layout=deck`，推荐尺寸 1920×1080。把游戏画面放在浏览器源下层，对齐中间的透明区域。只需要窄面板时使用 `http://127.0.0.1:8765/obs_hud.html`，尺寸设为 360×900。

完整布局的底栏显示本回合采用的布阵方案在预演中的平均扣血。预演结果可能与实战有差异。没有可用预演时显示「—」。右侧金色区域显示下一局主盟约的实时领票者和各盟约票数。
本地 PPO 提供前三个合法动作和概率。Strong 提供选中动作及其概率。模型未提供的数据留空。HUD 根据当日结算日志恢复胜负，同一局只计一次。

- `hud.enabled` 控制 OBS 服务。只开显示时，模型不会等待投票。
- **弹幕选下一局主盟约**　使用 Lifted，开启 `hud.enabled` 和 `hud.danmaku_primary`，填写 `hud.danmaku_room`。连续开局时，第一局按默认顺序选择。进入对局后，观众直接发「乌萨斯」「莱塔尼亚」「炎」「维多利亚」「谢拉格」或「叙拉古」，每人以最后一次有效投票为准。HUD 实时显示票数。
- 下一局读到简报时收票，按票数从高到低选择可用的主盟约，平票按上面的顺序。不开倒计时，不影响本局选卡。已采用的票数随对局存档，尚未收票的投票在进程退出时清空。
- `hud.danmaku_control` 默认关闭。显式开启后，支持投票的本地 PPO 在选卡时等待 `hud.danmaku_wait_seconds` 秒。日志中的 `proposedActionId`、`actionId` 和 `decisionSource` 分别记录原建议、最终动作和决策来源。
- 顶层配置 `recording.enabled` 单独控制 BOSS 录像，省略时沿用开启状态。录像从识别到 BOSS 战斗开始，存入当前对局目录的 `boss-r*.mp4`，录像状态另记在 `recordings.jsonl`。关闭 HUD 不影响录像。

离线预览可以单独运行 `& $run -X utf8 -m tools.obs_hud --mock`。切换到实战 HUD 前先退出 Mock，释放本机的 8765 端口。

## 开发与扩展

依赖在 [pyproject.toml](../pyproject.toml) 中维护。修改后执行 `uv lock`，同时提交依赖声明和锁文件。

### 测试

测试不连接设备，在仓库根目录用项目 Python 环境运行 `python -m test [分组…]`，不带参数时运行 core。

| 分组 | 目录 | 内容 | 何时运行 |
| --- | --- | --- | --- |
| `core` | `test/` | 自动对局主业务：Pipeline 路由、读屏、决策和适配器 | 每次提交前 |
| `plugins` | `test/plugins/` | `harness/plugins/` 下的订阅者和观战入口：叠层、录像、直播、采集、Doctor | PR 的 CI |
| `tools` | `test/tools/` | 启动器、更新器和 Agent 工具 | PR 的 CI |

新增测试只覆盖主业务的路由、识别和决策。插件和工具的测试放进对应目录，不进 core。`test/test_*.py` 是本机实验，不属于任何分组。

### Doctor 故障诊断

Doctor 默认关闭。在项目根目录的 `config.yaml` 中配置。使用开发启动器且没有该文件时，修改 `config/launcher.yaml`，下一次开局生效。

```yaml
doctor:
  enabled: true
  agent: codex
  auto_fix: true
```

| 配置 | 发生故障时 |
| --- | --- |
| `agent: local` | 只保存现场，不调用 Codex |
| `agent: codex` 和 `auto_fix: false` | 用 Codex CLI 只读分析 |
| `agent: codex` 和 `auto_fix: true` | 允许 Codex 在当前工作区修改代码并运行离线测试 |

启动对局初始化失败、对局 STOP 或未处理异常时，查看启动器日志中的 `logs/doctor/<时间-编号>/`。打开 `incident.json` 查看异常栈、Git 版本和运行选项。对局中还会记录当前记账、手牌、棋盘、最近最多 30 条决策、MaaFramework 日志末尾和已有的停机截图。手动停止、检查连接和启动前的 ADB 离线检查不会触发修复。

调用 Codex 需要 Git 开发仓库和已登录、可从 PATH 启动的 Codex CLI。每次故障会启动独立的后台任务，无需打开聊天。已有任务运行时，新现场只归档。查看 `status.json` 了解进度，结束后阅读 `report.md` 并检查 `git diff`。失败时查看 `doctor.log`。Doctor 不自动提交或恢复对局。

**隐私提示**　日志会过滤常见凭据和连接地址，截图保留原图。Codex 模式会让模型访问现场和项目文件，可能产生用量。只想在本机留档时选 `local`。

### Windows 便携包

通常下载 `-windows-x64-portable.zip`，需要 Strong 时下载 `-windows-x64-full.zip`。两个包都包含 Win32 补丁和商店、棋盘、手牌、装备栏识别模型。完整解压后双击 `ArkHarness.exe`，按[使用说明](../packaging/README.md)检查连接。首次检查或启动时，设置会保存到 `config/launcher.yaml`。

本地构建需要 Windows x64、含 Tcl/Tk 的 Python 3.12、uv、Node.js 和 Visual Studio C++ x64 运行库分发文件。构建使用 models/adapter/onnx/ 下的 fuzou-multi 和 fuzou-latest 两组 .onnx 与 .spec.json 文件。准备好 OCR、指挥官和商店模板、integrations/field-recognition/、游戏数据和 newsim-lifted 引擎后，从仓库根目录执行

```powershell
uv sync --locked
# 同步后确认 .venv 中的 MaaWin32ControlUnit.dll 已替换为项目补丁版
cd ui; npm ci; npm run build; cd ..
.\.venv\Scripts\python.exe tools/build_content.py --engine ..\ArkHarness-engine\newsim-lifted
.\.venv\Scripts\python.exe tools/package_windows.py --release
# Full 还需准备 models/strong/distill_run02_abyss_best.pt 和 Strong v0.7.0
.\.venv\Scripts\python.exe tools/build_content.py --variant full --strong ..\ArkHarness-engine\hyouv-strong-v070
.\.venv\Scripts\python.exe tools/package_windows.py --variant full --release
```

脚本校验开发环境中的 Win32 补丁和官方 DLL 的 SHA256，并在解压后再次验证补丁。默认生成完整包。加 `--update` 会同时生成热更新包，Portable 和 Full 各一份。启动器只在基础文件指纹（运行环境、模型、引擎）一致时使用，否则提示下载完整包。

打包分两步。`build_content.py` 从当前工作区选取引擎、模型、资源和代码，以 `config_example.yaml` 生成默认配置，输出与平台无关的 `build/content/portable` 或 `full`。`package_windows.py` 和 `package_macos.py` 再各自加上运行环境、启动器和设备配置，互不依赖。本地测试包只在打包前检查启动器、模型、引擎与离线识别，成功后在 `dist` 下输出 ZIP，并在终端打印 SHA256。正式发版时加上 `--release`，脚本会将每个包解压到含中文和空格的路径再检查一次。

### GitHub Actions 自动打包

[Release 工作流](../.github/workflows/release.yml) 先核对版本号和 `uv.lock`，再构建一次 Portable 和 Full 的公共内容，由 Windows 和 macOS 任务并行打包。Windows 输出两种完整包和热更新包，macOS 目前只输出 Portable，不参与热更新。启动器页面源码在 `ui/`，在 Mac 上从源码运行启动器前也要先执行 `npm ci && npm run build`。手动触发只生成 Actions 产物。推送与项目版本一致的 `vX.Y.Z` 标签后，全部通过才创建 GitHub Release 草稿，不自动公开。

更新内容由 [git-cliff](https://git-cliff.org) 按提交标题生成，规则见 [cliff.toml](../.github/cliff.toml)。`feat`、`fix`、`perf` 和不带类型的提交会列出，其余类型省略，所以 PR 标题要写成用户能看懂的一句话。公开草稿前可以再修改。本地预览运行 `uvx git-cliff@2.14.2 --config .github/cliff.toml --unreleased`。

草稿公开后，[Mirror to CNB](../.github/workflows/mirror-cnb.yml) 先推送 `main` 和标签，再把同一批附件传到 [CNB](https://cnb.cool/harcochen/ArkHarness/-/releases)，全部传完才公开 CNB 版本。需要仓库 secret `CNB_TOKEN`（`repo-code:rw` 和 `repo-release:rw`）。不要直接向 CNB 的 `main` 提交，分叉后推送会失败。失败后可手动重跑并填写标签。启动器先查 CNB，失败或没有新版时再查 GitHub。

首次使用前，按上文在受信任的 Windows 环境构建 Full，将完整 ZIP 放到 runner 可以直接下载的 HTTPS 地址。不要将密钥写入地址。进入仓库 Settings → Secrets and variables → Actions → Variables 设置两个变量。

- `RELEASE_FULL_URL` 指向已验证的 Full ZIP，后续可以用已发布版本的 GitHub Release 附件直链。
- `RELEASE_FULL_SHA256` 填写构建时打印的 64 位哈希值，已发布的附件也可在 Release 页面查看。

也可以在 Run workflow 中临时填入 `full_url` 和 `full_sha256`。脚本先验证整包哈希，再提取引擎、目录数据、OCR、头像模板、识别和决策模型及补丁 DLL。商店模型和应用代码取自当前提交。Python 环境按 uv.lock 重建，两个包分别在构建目录和中文空格路径下通过离线冒烟测试。模型、引擎、目录数据或补丁变更时，先在本地重建 Full，再同时更新地址和哈希。

干员识别权重仅随 Windows 整包分发，不单独上传模型平台。

[模型适配器](../harness/adapters/) · [直播插件](../harness/plugins/) · [识别模板](../assets/resource/image/) · [MaaFW Pipeline](../assets/resource/pipeline/)
