# ArkHarness 使用指南

[返回首页](../README.md) · [单帧识别与离线回放](vision-replay/README.md)

## 下载说明

请在 [GitHub Releases](https://github.com/ArkStrongholdRL/ArkHarness/releases) 选择 lite（`-windows-x64-lite.zip`，体积小，首次启动联网安装）或 full（`-windows-x64-full.zip`，已包含全部依赖和模型）。完整解压后双击 `ArkHarness.exe`，按[使用说明](../packaging/README.md)检查连接。仓库的「Download ZIP」只有源码，需要自行配置环境和资源。

## 首次准备

从源码运行需要 Windows、Git 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)，Python 3.12 由 uv 自动安装。使用模拟器时准备 ADB 并将分辨率设为 **1280 × 720**。以下命令在项目根目录的 PowerShell 中运行。Mac 见 [macOS 说明](macos/README.md)。

### 1. 准备工作区

```powershell
uv run tools/setup_workspace.py
$run = '.\.venv\Scripts\python.exe'
```

uv 先按 [uv.lock](../uv.lock) 安装依赖，脚本再准备目录数据、识别模型、AlphaArk 和 Siracusa V23，并生成 `config.yaml`。更新代码后可以重新运行，已完成的步骤会跳过，已有的模型和配置不会被覆盖。

已有可用的虚拟环境，只想更新资源并保留本地安装的依赖时，使用 `uv run --no-sync tools/setup_workspace.py`。需要同步项目依赖并保留额外安装的包时，使用 `uv run --inexact tools/setup_workspace.py`。训练脚本需要的 PyTorch 用 `uv sync --group torch` 安装。

### 从工作区启动

准备和更新工作区无需 Node.js 或 Rust，也不会编译或替换启动器。已有启动器可以直接双击 `ArkHarness.exe`。只有源码时，可用 `& $run -m harness.live --help` 查看命令行用法。需要现成的桌面程序可下载上面的 Windows 发行包。

仅在自行构建 Windows 启动器时，才需要准备 Node.js、Rust MSVC 和 WebView2，关闭启动器后运行下列命令。

```powershell
& $run -B tools/package_windows.py --launcher-only
```

启动器在有随包运行环境时优先使用 `runtime`，否则使用仓库的 `.venv`。两者同时存在时，在根目录 `.env` 单独写一行 `ARK_HARNESS_DEV=1` 可指定开发环境。窗口标题会显示「开发版」。

启动器的「检查连接」只检查设备、截图和界面识别，完整模型检查可用命令行 `--probe`。开始或继续时才读取对局代码、模型和 Pipeline，修改后重新启动对局即可。修改桌面界面、C# 入口或 EXE 图标后，使用上面的独立构建命令更新启动器。

对局页的「截图延迟」取最近几次对局截图耗时的中位数，超过 250 ms 标黄，超过 500 ms 标红，命令行运行时同时打印提示。只计流程节点自己的截图，不额外截图。

### 2. 配置设备和模型

「对局」页的「决策方式」分为[自动路由](../models/README.md#自动路由)和手动选择，Windows 还有 MCP。手动选择时，「决策模型」下拉框提供 [AlphaArk 多指挥官](../models/README.md#alphaark-多指挥官)、[Siracusa V23](../models/README.md#siracusa-v23) 和 [Solo20](../models/README.md#solo20) 等模型。「设备」页可切换以下连接方式，切换后用底部的「检查连接」验证设备。模拟器画面请设为 1280 × 720。

| 连接方式 | 所需设置 |
| --- | --- |
| MuMu | 安装目录、ADB 程序和实例地址。使用 MuMu 增强截图 |
| ADB | 自动搜索本机设备。可在下拉框中选择，也可手动填写 adb.exe 和实例地址或序列号 |
| ModAVD Extras | 自动搜索并填入 ModAVD 安装目录、adb.exe 和设备地址。手动选择安装目录时应包含 `extras/modavd_extras.dll`。截图和输入都使用 Extras，需要 MaaFramework 6.0 |
| 安卓官方模拟器（AVD） | Google Android Emulator。自动搜索，也可手动填写 ADB 程序和设备序列号。用 AVDExtras 读取共享内存截图，用 MaaTouch 触控。模拟器须和 ArkHarness 在同一台电脑上 |
| Win32（实验） | 选择正在运行的游戏窗口 |

从命令行使用 AVD 时，在 `config.yaml` 中设置 `device.controller: avd`。详见 [AVD 配置](macos/README.md#android-emulator)。

开发时可用 **Win32 IPC** 让普通权限的启动器和调试脚本复用管理员端。只打开一个游戏窗口，在项目根目录的管理员 PowerShell 运行 `.\.venv\Scripts\python.exe -m tools.win32_provider`，按下表追加参数。启动器选择 Win32 并勾选「IPC（开发）」。脚本设置 `device.controller: win32` 和 `device.win32_ipc: true`。每次只连接一个客户端，调试结束用 Ctrl+C 关闭管理员端。

| 输入方式 | 管理员端参数 | `device.win32_input` |
| --- | --- | --- |
| 前台（推荐） | 无 | `seize` |
| 后台触控 | `--anchored-touch` | `anchored_touch` |
| 后台（实验） | `--background` | `window_pos` |

副屏位于主屏左侧或上方时，后台触控需要 maafw 6.1.0rc1 或更高版本（[虚拟屏幕坐标修复](https://github.com/MaaXYZ/MaaFramework/pull/1691)），不必再手动替换 DLL。

默认读取项目根目录的 `config.yaml`。准备脚本会从 [config_example.yaml](../config_example.yaml) 生成它，请按本机安装位置修改设备的盘符和地址。

| 设置 | 用途 |
| --- | --- |
| `device.mumu`、`device.adb`、`device.address` | MuMu 安装目录、ADB 程序和实例地址 |
| `paths.models`、`live.policy` | 模型目录和本次使用的权重文件 |
| `live.multi` | `false` 为个人模拟，`true` 为联合模拟。个人模拟的「新局难度」对应 `live.regulation`，默认 `null` 沿用游戏选择，`highest` 每局选当前最高已解锁规程，也可指定模型支持的等级。未解锁或无法确定时会停止。 |
| `live.games`、`live.loop` | 指定对局数，或开启连续运行 |
| `live.overrides` | 启用额外的指挥官、经济和朝向规则，默认关闭 |
| `live.save_battle_layout` | 记录部署和开战前的布局，所有地图均采集部署截图和同名 JSON |
| `live.recognition_overlay` | 在 Windows 游戏窗口上叠加本次读屏的识别结果，默认关闭 |
| `live.observe_record` | 观战采集，默认关闭。开启后将回放存到 `logs/observe/<会话>/gameXX/`。准备阶段识别不确定的棋子显示橙色名牌，点击名牌可改干员、朝向、金色、阶级或标为空位，可撤销。标注绑定打开菜单时的那一帧，同一干员同一视角只留一条样本，换人即新样本；未标注的样本保留最难的一帧，状态为 `pending`，不可直接当训练真值。样本写入同目录的 `samples/`，协防快照共用同一格式。面板标题右侧的 ◆ 隐藏或显示棋子标记，▾ 折叠面板 |
| 观战手动识别 | 游戏窗口在前台时按 `Ctrl+Alt+F9` 暂停自动观战并识别当前棋盘。切换队友后再次按下重拍，按 `Ctrl+Alt+F10` 返回。开启采集后，原图、棋盘预测和手动标注单独保存到 `logs/observe/<会话>/others/gameXX/` |
| `hud.enabled`、`hud.danmaku_room` | 直播面板开关和直播间号。不使用直播时关闭面板 |

模型说明见[决策模型](../models/README.md)。

### 3. 识别资源

准备脚本从 `assets/static/ocr/` 安装按游戏字符集裁剪的识别模型和字典，从 MaaCommonAssets 下载 PP-OCRv6 small 文字检测模型到 `assets/resource/model/ocr/`，从 ModelScope 下载棋盘、手牌和装备模型，并逐个校验。游戏数据目录、AlphaArk 实战用表和指挥官头像在子模块 [ArkHarness-static](https://github.com/ArkStrongholdRL/ArkHarness-static) 里。

游戏更新后，用 `node tools/export_catalog.mjs <引擎目录> --version <数据版本>` 从 JS 引擎重新导出目录。按 [Core 的数据准备说明](https://github.com/ArkStrongholdRL/ArkGuardRL-Core/blob/v0.4.2/docs/commander.md#准备训练数据) 生成同版数据，把游戏表和 `SOURCE_FILES` 列出的实战资源分别同步到子模块的 `data/` 和 `alpha-ark/` 并提交，再更新主仓库的子模块指向。只有这一步需要 Node.js，运行和打包 Windows 版都不需要。仓库自带的 `assets/resource/model/ocr/digits/` 包含自训 v4 识别器和数字字典，仅用于 `only_rec: true`。需要检测文字位置时使用默认的 Small 模型。更新游戏字符集时，运行 `uv run --group ocr -m tools.build_global_ocr` 在静态子模块中重新生成识别模型和字典，先提交静态资源，再更新子模块指针和 `tools/fetch_ocr.py` 的 SHA-256，保留 `digits/`。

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
# 开新局，个人模拟可直接从模拟器桌面启动，可加 --regulation highest 或 --regulation 2 指定难度
& ./.venv/Scripts/python.exe -B -m harness.live --new

# 继续对局，入口明确显示没有进度时自动开新局
& ./.venv/Scripts/python.exe -B -m harness.live --resume

# 在任意回合接管当前局，按 live.multi 选择个人或联合模拟
& ./.venv/Scripts/python.exe -B -m harness.live --attach
```

- **接管当前局**　选好模式和模型，在任意回合的准备界面点击「接管当前局」。战斗、等待就绪或结算时会等到准备阶段，期间遇到选牌请手动完成。地图被遮挡时，在按钮旁手选地图，命令行可加 `--attach-stage M02`（按实际地图替换）。接管会新建独立存档，只运行这一局。无法从画面还原的历史操作不会补记。
- **继续对局**　启动器的「继续对局」和 `--resume` 共用入口。个人模拟显示「独立模拟」时自动开新局，显示「当前回合」但缺少本地存档时保留进度并停止。联合模拟沿用私人房流程，只有开启 `live.search` 才会搜寻队友。
- **连续开局**　设置 `live.loop: true` 和 `live.mode: auto`，使用 `--new`。按 `Ctrl+C` 停止脚本。
- **保留当前对局**　保持 `live.restart: false`。开启 `restart` 后执行 `--new` 会先结束旧局。
- **联合模拟**　设置 `live.multi: true`，手动建好或加入私人房后用 `--new` 启动；`live.room` 设为 `create` 或 `join` 时由脚本建房或加房（macOS 客户端除外）。房主选「不搜寻队友」并等队友就绪后再运行，脚本会点击「协议启动」。非房主会就绪并等待房主开局。启动器的「搜寻队友」（`live.search`，默认关闭）开启后，房主需在房间内自己切到搜寻模式，脚本看到「开始搜寻」后点击。续跑时保持同一份多人配置。
- **多人结算**　自己被淘汰后脚本等待同盟结算。`passedRounds` 记录同盟通过回合数。达到设定局数后停留在结算页，可手动选择「回到同盟」。

### 手动发表情

联合模拟中左下角显示「交流」时，可从项目根目录手动发送一次表情。页码从左到右为 0–3。每页的槽位从左到右，上排为 0、1、2，下排为 3、4、5。下面的命令选择最右页下排中间的表情。

```powershell
& ./.venv/Scripts/python.exe -m harness.screen.emote --config config/launcher.yaml --page 3 --slot 4
```

省略 `--page` 时使用面板当前页。指定页码时，根据底部分页指示器逐页滑动，只有识别到目标页才点击槽位。无法辨认页码时停止，不重发。

已有设备会话可调用 `harness.screen.emote.send_emote(tasker, slot=4, page=3)`，或在 Live 中调用 `self.flow("send-emote", page=3, slot=4)`。避免同时启动两个控制器。自动对局不会主动发表情。

直接调用 MaaFramework 时，任务入口为 `Emote.Send`。下面的 Pipeline 覆盖与上面的命令等价，无需注册自定义识别。要使用当前页，将 `Emote.Submit` 也绑定到 `Emote.Pick4`。

```json
{
  "Emote.Send": {
    "anchor": {"Emote.Submit": "Scene.EmotePage3", "Emote.PickSlot": "Emote.Pick4"}
  }
}
```

### 指定配置文件

旧配置升级时，请删除整个 `sim` 段，以及 `live` 下的 `seed`、`normal_layout`、`stage`、`holding_ids`、`rescan_holdings`、`board_occupancy_model`、`inspect_panels`、`once`、`probe` 和 `entrance_only`。随机种子固定为 0，规则布阵默认用于普通关。连接检查和进入活动改用 `--probe` 和 `--entrance-only`。

用 `--config` 为本次运行选择一份完整的 YAML 配置。文件路径相对当前工作目录，也支持绝对路径。配置内的相对路径仍以项目根目录为基准。优先级依次为 `--config`、环境变量 `ARK_HARNESS_CONFIG`、根目录的 `config.yaml`。

例如，本地已有 `config/dev.yaml` 时，可用同一份配置导出目录并开局。续跑时把 `--new` 换成 `--resume`。

```powershell
& ./.venv/Scripts/python.exe -B -m harness.catalog --config config/dev.yaml
& ./.venv/Scripts/python.exe -B -m harness.live --config config/dev.yaml --new
```

### 续跑与排查

续跑时保持原模型和模拟器对局一致。脚本按存档读取已记录的格位。如果提示位置无法读取，先保留现场和日志，避免手动移动干员后继续使用旧账本。

| 模型 | 对局记录 |
| --- | --- |
| AlphaArk | `logs/live/alpha-ark/game*/` |
| Solo20 | `logs/live/solo20-<盟约>/game*/`，例如 `solo20-yan` |
| MCP | `logs/live/mcp/game*/` |

每局的 `state.json` 保存续跑状态，`decisions.jsonl` 记录观测、决策和执行结果。`screen read` 记录本次读屏的生命、余额及覆盖前同回合的 Core 余额。快速刷新沿用上一帧生命时会标记 `lpCarried: true`，不能作为独立测量。`prep` 和 `starting battle` 保留决策时的待补读项、扫描状态和计数。开战记录的最终盘面来自执行账本，不能当作战后实测。设置 `live.save_battle_layout: true` 后，`deployment` 还会保存每次部署、移位或撤回后的截图和同名 JSON。

桌面启动器在对局异常停止且本次已写入决策日志时，自动将问题包保存到 `logs/reports/`，弹窗可打开文件位置。文件不会自动上传。主动停止、检查连接和观战不会生成问题包。问题包保留完整的本局决策日志。可选的 `live.bench_frames: true` 将准备期入口已有的原帧保存为同目录下的 `prep-<frameId>.png`，随问题包一起导出。默认关闭，不会额外截图或点击。分享前检查画面和日志是否含个人信息。找不到对应帧时不能用停机图代替。

训练 field 装备栏识别时，使用部署截图和同名 JSON 的 `equipment` 字段。五格从左到右排列，空位为 `null`，非空格记录 `screenSlot`、`kind`、`id`、`name`、`tier` 和 `isGolden`。标签来自记账，只包含独立装备栏，排除已穿戴装备和隐藏队列。裁剪时使用与截图视图对应的坐标。

训练整备区识别时，将截图与同名 JSON 配对，使用[整备区标定](../assets/calib/hand.json)中商店收起时的 `normal` 坐标。JSON 的 `hand` 与日志的 `battleLayout.hand` 相同，从左到右固定 10 格，空位为 `null`。标签来自记账，未经画面核验。建议先排除 `handUncertain: true` 的样本，再抽查遮挡、动画和错账。相邻帧可能重复，训练集与验证集请按对局划分。

### 识别叠层

在启动器「设置」页把「识别叠层」切到「开启」后启动任务，或在配置中设置 `live.recognition_overlay: true`。叠层保留最近一次读屏的标签，内容、位置、提示颜色或窗口尺寸变化时才重绘。动作执行后，标签会保留到下一次识别或离开准备阶段。窗口失焦或最小化时暂时隐藏。叠层不额外截图，鼠标点击可穿透。

- **模拟器** 支持按窗口标题自动定位 ModAVD 和 MuMu。若窗口未识别或标记偏移，保持模拟器在前台，将鼠标依次移到游戏画面左上角和右下角，各按一次 `Ctrl+Alt+F8`。避开工具栏和黑边。校准仅本次运行有效。
- **Win32** 直接绑定启动器选中的游戏窗口，按 16:9 客户区定位，无需手动校准。

### 单人开局

**低规程个人模拟**可在游戏中选好规程等级，停在「请选择模拟难度」界面。启动器选择已安装的 Solo20 模型，关闭「联合模拟」后开局。命令行可配置 `live.multi: false` 和 `live.policy: models/solo20/solo20-yan.onnx`，再用 `--new` 启动。Solo20 支持规程 1–20，模型名称中的 20 不限制游戏内的规程选择。自动路由会在 Siracusa 和 AlphaArk 不支持本局规程时改用 Solo20。

启动器按已安装的决策模型显示指挥官和盟约。切换模型会重置选择，切换决策方式时保留各自的选择。选择「自动」沿用适配器的开局策略，此时盟约列表只显示所有候选指挥官都支持的选项。指定目标后，启动器把 ID 写入 `live.commander` 和 `live.bond`，新局生效。

| 决策方式 | 可指定的指挥官 | 盟约选择 |
| --- | --- | --- |
| AlphaArk 多指挥官 | 自动优先复奏，也可指定其他支持的指挥官 | 简报时保留指定盟约 |
| Siracusa V23 | 铃兰 | 叙拉古 |
| Solo20 | 由所选模型决定 | 保留模型对应的核心盟约 |
| 自动路由 | 由选中的模型决定 | 由选中的模型决定 |
| MCP | 有头像模板的被动指挥官及支持点击或拖动指令的指挥官 | 简报时保留指定盟约 |

「保留盟约」只影响简报分组。

指定的指挥官不会被替换。账号没有解锁时脚本停止，提示解锁条件和可改选的指挥官，已开始的对局需手动处理。选择「自动」时，AlphaArk 多指挥官模型先找复奏，找不到再改用其他支持的指挥官。`live.mode: confirm` 只找复奏，开启 `live.overrides` 时除外。

`harness/adapters/` 按模型分文件夹：`alpha_ark`（v0.3.2）、`alpha_ark_v040`、`siracusa`、`solo20`、`wolf243`，以及大模型用的 `mcp`。每个文件夹的 `backend.py` 是适配器，`assets.py` 记录文件名、下载版本和校验值。接口、经济决策、布阵和模型列表等公用代码在外层。

适配器在 `harness/adapters/profiles.py` 声明指挥官 ID 到有序盟约 ID 的映射。启动器据此生成选项，运行时在 `Capabilities.describe()` 的 `opening.commanders` 中公布映射，并在单人开局校验指定组合。

### 自选编队

使用 AlphaArk、Solo20 或自动路由时，先在游戏的六个候选位中放入赤刃明霄陈和莫菲丝，位置不限。开局按名字识别，炎被禁用时跳过赤刃明霄陈，维多利亚被禁用时跳过莫菲丝。缺席的候选不会被其他干员替代。

适配器通过 `Capabilities.squad_picks` 声明最多两名干员的游戏内全名。MCP 在单人模式下从页面上识别到且符合盟约限制的候选中选零到两人。中途接入时如果缺少本局盟约信息，保留当前选择。

### 空场样张

首回合读到空场时，脚本把当前 1280 × 720 原图保存到 `samples/empty-board/<stageId>.png`。每张地图只留一张，已有文件不会覆盖。商店展开和收起时的棋盘坐标不同，做模板匹配时请先区分视角。

### 持仓推演与商店识别

程序会在准备阶段复用已知的手牌、棋盘和装备信息。遇到随机奖励、识别冲突或中途恢复时，会重新读取相关区域。可在决策日志的 `reads` 字段查看校准范围和原因。

普通商店先复用仍与当前卡面一致的商品。若本地有 Stronghold-Protocol 的资源目录，运行以下命令为移动端建立可选的干员立绘和装备图标索引，并为 PC 端建立装备图标索引。目录应包含 `char/portrait/` 和 `item/`。PC 端还可提供皮肤立绘，棋盘和备战区可单独启用[小人姿态模板](local-vision/README.md)。

```sh
python -m tools.build_shop_templates /path/to/Stronghold-Protocol/public/assets
```

自建索引保存在 `.local/shop-templates.npz`，优先于静态包中的同名文件。更新资源后重启运行进程，停用方法见[模板说明](local-vision/README.md)。匹配器检查最佳相似度、与次佳候选的分差以及当前目录中的 ID 唯一性。命中时 `shopEvidence` 标注 `source=template`，其中 `similarity` 是图像相关系数。缺失索引、布局不匹配或存在歧义时继续使用分类模型。替补干员仍需结合品阶和盟约消歧，价格可能受折扣影响时读取画面。

普通商店和免费奖励共用[商店卡面分类模型](https://modelscope.cn/models/HarcoChen/ArkHarness-ShopRecognition)。模型未命中时读取名称，只有同名跨品阶或需要模糊匹配时才读取品阶。OCR 兜底的卡面和候选信息按图片内容去重，保存在 `samples/shop-ocr/`，候选 ID 需要人工复核。训练脚本 `python -m tools.train_shop_faces` 只读取 `samples/shop-portraits/` 及其 `newsim/` 子目录中的已标注样本。

#### 免费干员奖励的本地模板

程序优先读 `.local/reward-templates.npz`，其次读 [ArkHarness-static](https://github.com/ArkStrongholdRL/ArkHarness-static/pull/13) 提供的 `recognition/reward-templates.npz`。静态目录在源码下为 `assets/static/`，在发行包中为 `static/`。两处均无可用文件时沿用原识别路径。本地索引不与静态包混用，损坏的本地索引会停用这项辅助识别。

如需停用，先移走本地索引，在 `.local/` 下创建空文件 `reward-templates.disabled` 并重启。删除该标记再重启即可恢复使用静态包。普通商店的索引独立保留。也可在源码根目录自行建库，命令只写本地目录。

建议用复核卡面、皮肤立绘及字形一起建库，先在目标界面的截图上验证。以下最小示例只索引通用立绘。金光、皮肤或卡框不同都可能导致大量留空。已进入干员模板分支的卡牌不会再用 OCR 补猜。

```sh
python -m tools.build_reward_templates --assets /path/to/Stronghold-Protocol/public/assets
```

`--assets` 读取 `char/portrait/char_*_[12].png`。也可使用 `--library` 指定本地 JSON，或同时使用两者。JSON 可包含 `observations` 和 `portraits` 两组数组。每项包含稳定的 `id`（charId）和相对 JSON 所在目录的 `file`。前者使用已复核的 58×74 整张商店卡图，后者使用 180×360 立绘。可给同一干员的一组相似图片填相同的 `group`，按复核优先级排列。构建时每组选择第一张仍在本地的图片，不同皮肤可以分组。每类样本至少需要两个不同 ID。

可选参数 `--font` 指向本地中文字体，构建时用当前目录中的名字生成字形模板。`--controls` 指向录播工作流的 `canonical` 目录，用于已校准的商店皮肤。目录应含 `shop/{empty,zero_cost,max_level}.png` 和 `levels/tier_1.png` 至 `tier_6.png`。只有冻结按钮无法确定阶段时，才会用同帧的零费徽标、空槽和干员图像共同补判奖励。位置与尺寸由 `assets/calib/` 中的槽位配置决定。

```sh
python -m tools.build_reward_templates --library /path/to/bank.json --font /path/to/font.ttf --controls /path/to/canonical
```

干员奖励按卡面、脸部、字形的顺序匹配。相似度至少 0.84，且领先其他干员至少 0.085。同一个 ID 的多套皮肤合并比较。已确认的干员行不通过模型补猜弱匹配。只接受当前目录中唯一且未被替代的普通干员 ID。`shopEvidence` 中的 `source=reward_template` 记录模板类型、最佳候选、相似度与分差。`weak_match` 表示分数或分差不足，`unresolved_id` 表示无法安全映射到当前商店。原有的可选奖励规则仍允许返回部分选项。

只有奖励干员的身份识别走这套模板。缺少可用索引、无法确认干员行、付费商店和装备奖励仍使用原有识别。等级、余额和其他界面控件仍可能使用 OCR。读取选项、点击前复核和点击后判定替换时都看当前帧对齐后的整行。邻格已确认干员行，目标格匹配太弱时继续留空。布局未稳定时不判已领取。模板不额外等待、截图或操作设备。自建索引、字体、标注和源图不会被打包脚本收集。

## LLM 接入

单人模式从第 0 回合开始规划。Agent 先选保留的盟约组，再选指挥官和自选编队。用户指定的盟约、指挥官优先。可选当前模式下有头像模板的被动指挥官和执行层支持的主动指挥官。选定后不会自动换成另一名。联合模拟沿用原开局流程。

开局的 `bondGroup`、`commander`、`squad` 阶段都用 `choose_action` 选择当前 `legalActions` 中的编号。只有一个选项时自动跳过。可根据首领、盟约效果和指挥官技能，在 `guide_context` 中按第 1 回合查询开局攻略。

在「对局」页把「决策方式」设为 MCP，直接点「继续对局」或「开始新局」。个人模拟的「开始新局」会放弃旧局。

1. 点击「复制 Agent 提示词」，发给支持本机 MCP 的 Agent。首次使用时，Agent 可按提示为 Codex、Claude Code 或其他兼容客户端注册 ArkHarness。若客户端要求重开会话，请在新会话里再发一次 Prompt。
2. 开局、续局和停止由启动器控制。Agent 用 `next_decision` 等待局面。若返回 `idle`，在启动器中选择「继续对局」或「开始新局」即可。
3. Agent 每回合用 `guide_context` 查攻略，带当前 `decisionId` 提交动作。首条决策从 Agent 取到局面后开始计时，单次限时 180 秒。点击「停止」会解除等待。游戏内倒计时仍会继续。

重开启动器后再次复制 Prompt 即可复用注册。移动安装目录后需更新客户端中的服务路径。仅向可信的 Agent 授予工具权限。

准备期的主动指令通过 `choose_action` 提交。点击指令选 `clickCommand`，拖动指令按目标 UID 选 `command`。投机骰子触发 `screen=command` 后，从 `commandChoice` 里选一项。部署和换位会校验已知干员的落点地形。

### 已有决策服务

如果已有提供 `decide_action` 的服务，可以从命令行启动对局。在 `config.yaml` 的 `live` 段设置 `backend: mcp`，HTTP 服务填写 `mcp_url`，stdio 服务填写 `mcp_command`。

[适配器](../harness/adapters/mcp/backend.py)会把对局状态和候选动作 `legalActions` 发给决策服务。服务可从中选一个动作，将它的 `id` 作为 `actionId` 返回。也可先请求本地攻略，收到 `ctx.guideResult` 后再返回动作。详见[攻略与布局工具](../tools/guide_rag/README.md)。

## 直播与录像

HUD 是直播画面上显示胜负、模型动作和概率的面板。默认同步时已安装所需依赖。关闭 `config.yaml` 的 `hud.enabled` 后，可以用 `uv sync --locked --no-group hud` 跳过 HUD 依赖。

在直播姬添加浏览器素材，或在 OBS 添加浏览器源。完整直播布局使用 `http://127.0.0.1:8765/?layout=deck`，推荐尺寸 1920×1080。把游戏画面放在浏览器源下层，对齐中间的透明区域。只需要窄面板时使用 `http://127.0.0.1:8765/obs_hud.html`，尺寸设为 360×900。

完整布局的底栏显示结束准备时预演一战的扣血。预演结果可能与实战有差异。首领回合和没有敌情时显示「—」。右侧金色区域显示下一局主盟约的实时领票者和各盟约票数。
AlphaArk 提供选中动作的概率。模型未提供的数据留空。HUD 根据当日结算日志恢复胜负，同一局只计一次。

- `hud.enabled` 控制 OBS 服务。只开显示时，模型不会等待投票。
- `hud.danmaku_control`（弹幕选卡）和 `hud.danmaku_primary`（弹幕选主盟约）需要适配器支持投票，AlphaArk 和 MCP 暂不支持，请保持关闭。
- 顶层配置 `recording.enabled` 单独控制 BOSS 录像，省略时沿用开启状态。录像从识别到 BOSS 战斗开始，存入当前对局目录的 `boss-r*.mp4`，录像状态另记在 `recordings.jsonl`。关闭 HUD 不影响录像。

离线预览可以单独运行 `& $run -X utf8 -m tools.obs_hud --mock`。切换到实战 HUD 前先退出 Mock，释放本机的 8765 端口。

## 开发与扩展

依赖在 [pyproject.toml](../pyproject.toml) 中维护。修改后执行 `uv lock`，同时提交依赖声明和锁文件。

### 测试

测试只回放截图，不连接设备。在仓库根目录用项目 Python 环境运行 `python -m test`。识别节点的用例写法见 AGENTS.md。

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

开启 Doctor 后，不停机的异常也会保留现场：提交被设备拒绝、同一回合内同一指令连续提交 3 次时，整屏截图和同名 JSON 存到当局目录的 `failures/`，每局每类最多 5 张。商店识别告警图同时改存整屏。问题包会带上本次运行的这两类图，各取最新 8 张。

调用 Codex 需要 Git 开发仓库和已登录、可从 PATH 启动的 Codex CLI。每次故障会启动独立的后台任务，无需打开聊天。已有任务运行时，新现场只归档。查看 `status.json` 了解进度，结束后阅读 `report.md` 并检查 `git diff`。失败时查看 `doctor.log`。Doctor 不自动提交或恢复对局。

**隐私提示**　日志会过滤常见凭据和连接地址，截图保留原图。Codex 模式会让模型访问现场和项目文件，可能产生用量。只想在本机留档时选 `local`。

### Windows 发行包

lite 首次启动需要联网安装依赖。下载前会测速，PyPI 依赖在官方源和国内镜像之间选择，Core、模型和更新包在 CNB 和 GitHub 之间选择，失败时换下一个源。所有文件按包内的哈希校验，测速结果记录在 `logs/update.log`。无法联网时请选择 full。完整解压后双击 `ArkHarness.exe`，按[使用说明](../packaging/README.md)检查连接。首次检查或启动时，设置会保存到 `config/launcher.yaml`。

本地构建需要 Windows x64、Python 3.12、uv、Node.js、Rust MSVC、WebView2 和 Visual Studio C++ x64 运行库分发文件。拉取 `assets/static` 子模块，运行 `python tools/fetch_ocr.py` 和 `python tools/fetch_field_models.py` 下载识别模型，设置有模型仓库读取权限的 `MODELSCOPE_TOKEN` 后，从仓库根目录执行

```powershell
uv sync --locked
& .\.venv\Scripts\python.exe tools/release_models.py
.\.venv\Scripts\python.exe tools/build_content.py
.\.venv\Scripts\python.exe tools/package_windows.py --release
```

默认生成 lite 包、full 包、`components.json` 和五个按内容哈希命名的组件包。加 `--update` 同时生成程序更新包。两个版本共用更新清单。Python 3.12 解释器保持不变。构建时从 `uv.lock` 导出带哈希的 `tools/runtime.txt`，清单变化后用内置 uv 同步依赖副本，下次启动切换。固定启动器、引导脚本或 Python 主次版本变化仍需要重新安装。按约定，`v0.y.z` 都能从 `v0.y.0` 热更新，所以这些文件只在 `y` 变化时修改，发版工作流会检查。v0.7.0 没有内置 uv，首次升级到此机制需另行解压。

新版首次打开主页后才算更新成功。启动报错、异常退出，或连续两次没能打开主页时，引导脚本会退回上一版，并记入 `update/rejected.json`。同一更新失败两次后不再自动安装，改为提供完整包。引导脚本只负责安装、恢复和记录，更新策略都在可热更新的 `tools/updater.py`。它与程序之间的约定写在 [bootstrap.py](../tools/bootstrap.py) 开头，修改前先读。打包时会用真实的 `ArkHarness.exe` 各演练一次成功和失败的更新。

同一版本独立更新 Solo20 时，使用原版本的 Core、适配器和相同的文件名重新构建模型组件。在原标签下先上传新的 `ArkHarness-solo20-<SHA256>.zip`，再把原发布资产 `components.json` 的 `groups.solo20` 替换成新生成的条目，递增 `revision`，同步到 CNB。保留旧压缩包供未刷新清单的用户下载。客户端仅接收对应标签和 Core 版本的兼容清单。AlphaArk 和 Siracusa 适配器还会核对内部权重，修改这些权重须随适配器发版。

打包分两步。`build_content.py` 从校验过的 `build/models.zip` 提取决策模型，选取本地资源和代码，以 `config_example.yaml` 生成默认配置，输出与平台无关的 `build/content`。`package_windows.py` 和 `package_macos.py` 再各自加上运行环境、启动器和设备配置，互不依赖。本地测试包只在打包前检查启动器、模型、引擎与离线识别，成功后在 `dist` 下输出 ZIP，并在终端打印 SHA256。正式发版时加上 `--release`，脚本会将每个包解压到含中文和空格的路径再检查一次。

### 启动器提示

「开局前」和「设备」页的提示写在 [hints.json](../assets/hints.json)，格式见 [hints.py](../tools/hints.py)。发行包先显示自带的提示，再从 CNB 的 `main` 读取最新版本，失败时改读 GitHub。改动合并到 `main` 后，[Sync hints](../.github/workflows/sync-hints.yml) 会推送到 CNB，已安装的启动器下次打开时生效，不用发版。同一文件的 `notice` 是公告，如 `{"title": "游戏更新", "text": "请等新版。"}`，不用时写 `null`。仅在打开启动器时检查，标题或正文变化就弹出。关闭后不再弹出，可在设置页重看。只对部分版本有效的提示或公告要写 `since` 或 `before`。源码运行时只读本地文件。

### GitHub Actions 自动打包

[Release 工作流](../.github/workflows/release.yml) 先核对版本号和 `uv.lock`，再构建公共资源。自 v0.8 开始，暂时提供 Windows x64 的 lite 包、full 包、组件包、热更新包及对应清单。Mac 用户可按 [macOS 说明](macos/README.md) 从源码运行。构建成功后自动创建 GitHub Release 草稿，供维护者验证，不自动公开。

手动发版时，在 Actions → Release → Run workflow 选择 `main`。填写 `patch`（默认）、`minor`、`major` 或更高的目标版本号，如 `v0.9.0rc1`。工作流先读取 ArkGuardRL-Core 的最新正式版，核对 Windows 和 macOS 安装包的 SHA256，缺包或校验失败时停止。随后同步更新 `pyproject.toml`、`uv.lock` 和 `assets/interface.json`，推送 `release/vX.Y.Z` 分支并尝试创建 PR。如果仓库禁止 Actions 创建 PR，点击运行摘要里的「创建版本 PR」即可。

保留 PR 标题 `release: vX.Y.Z`，检查通过后由维护者合并到 `main`。[Tag merged release](../.github/workflows/release-tag.yml) 核对分支、标题和合并后的项目版本，再给合并提交打标签并触发 Release。仍可在 `main` 历史上手动推送与项目版本一致的 `v*` 标签来构建。自动打标签前和标签构建时均复查 Core 最新正式版和识别模型。补丁版还会在创建版本分支前检查正式版基线 `vX.Y.0` 和启动文件兼容性。若只有 `v0.9.0rc1`，请先指定 `0.9.0` 转正，再使用 `patch`。

预发布版按 PEP 440 命名，如 `v0.8.0b1`、`v0.8.0rc1`，用 `uv version --bump minor --bump beta` 改版本号，之后每次用 `uv version --bump beta`，转正用 `uv version --bump stable`。草稿会自动标为 Pre-release，公开时保留这个标记，并照常同步到 CNB。只有在设置页打开「接收测试版」的用户会收到预发布版，正式版发布后再升到正式版。没有设置过时，装着预发布版就算打开。关闭后不会降级，等下一个正式版。正式版的更新内容从上一个正式版算起。

更新内容由 [git-cliff](https://git-cliff.org) 按提交标题生成，规则见 [cliff.toml](../.github/cliff.toml)。`model` 归入「新模型」，`feat`、`fix`、`hotfix`、`perf` 和不带类型的提交也会列出，所以 PR 标题要写成用户能看懂的一句话。公开草稿前可以再修改。本地预览运行 `uvx git-cliff@2.14.2 --config .github/cliff.toml --unreleased`。

草稿公开后，[Mirror to CNB](../.github/workflows/mirror-cnb.yml) 先推送 `main` 和标签，再把同一批附件传到 [CNB](https://cnb.cool/harcochen/ArkHarness/-/releases)，全部传完才公开 CNB 版本。需要仓库 secret `CNB_TOKEN`（`repo-code:rw` 和 `repo-release:rw`）。不要直接向 CNB 的 `main` 提交，分叉后推送会失败。附件校验通过后，只有 GitHub 当前标为 Latest 的版本才会在 CNB 设为最新版。补同步旧版时，在 Actions 的 Mirror to CNB 中选择 `main`，填写目标标签并手动运行。直接重跑历史任务会沿用旧工作流。启动器先查 CNB，失败或没有新版时再查 GitHub。

识别模型、目录数据和头像都按固定版本下载。Python 环境按 uv.lock 重建，并在构建目录和中文空格路径下各跑一次离线冒烟测试。

识别模型发布在 ModelScope 的 [ark-field](https://modelscope.cn/models/HarcoChen/ark-field)，发版准备时运行 `python tools/update_recognition.py`，将场上、手牌、装备、金色识别、配套词表和数字 OCR 锁定在同一提交，并检查 MaaCommonAssets 的 PP-OCRv6 检测模型。提交号和 SHA256 记录在 `tools/recognition.json`。若上游装备推理代码或静态仓库的 OCR、商店头像模型变化，流程暂停，需先审查代码或更新子模块及对应校验值。

[模型适配器](../harness/adapters/) · [直播插件](../harness/plugins/) · [识别模板](../assets/resource/image/) · [MaaFW Pipeline](../assets/resource/pipeline/)
