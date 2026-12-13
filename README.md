# ArkHarness · 明日方舟「卫戍协议」自动化脚本

![卫戍协议](public/hero.png)

ArkHarness 在 Windows 上通过 MaaFramework 操作 MuMu 模拟器。它可以从活动入口开局，读取简报、商店、手牌和棋盘，按模型决策购买、刷新、升本、选奖励、装备和布阵，再进入战斗并等待结算。支持单局、连续开局和中断续跑。

[首次准备](#首次准备) · [启动](#启动) · [模型与权重](models/README.md) · [直播与录像](#直播与录像) · [开发与扩展](#开发与扩展)

## 首次准备

需要 Windows、MuMu 模拟器、ADB、Python 3.12、uv 和 Node.js。把模拟器分辨率设为 **1280 × 720**。以下命令在项目根目录的 PowerShell 中运行。

### 1. 安装依赖

```powershell
uv sync --locked
$run = '.\.venv\Scripts\python.exe'
```

首次同步会创建项目虚拟环境，按 [uv.lock](uv.lock) 安装 Windows x64、Python 3.12 对应的依赖，包含 CPU 版 PyTorch 和 HUD。已有自行安装的依赖需要保留时，使用 `uv sync --locked --inexact`。发布包解压后在含有 `pyproject.toml` 的目录执行同样的命令。

### 2. 配置设备和模型

默认读取项目根目录的 [config.yaml](config.yaml)。仓库里的盘符、地址和路径是示例，按本机安装位置填写。

| 设置 | 用途 |
| --- | --- |
| `device.mumu`、`device.adb`、`device.address` | MuMu 安装目录、ADB 程序和实例地址 |
| `paths.engine`、`paths.newsim_engine`、`paths.catalog` | 引擎、V3_1_1 引擎和游戏数据目录 |
| `paths.models`、`live.policy` | 模型目录和本次使用的权重文件 |
| `live.multi` | `false` 为个人模拟，`true` 为联合模拟 |
| `live.games`、`live.loop` | 指定对局数，或开启连续运行 |
| `live.overrides` | 启用额外的指挥官、经济和朝向规则，默认关闭 |
| `live.save_battle_layout` | 每次部署后保存 PNG 和布局，开战前记录最终布局 |
| `hud.enabled`、`hud.danmaku_room` | 直播面板开关和直播间号。不使用直播时关闭面板 |

仓库配置选择 [Lifted 单人规程 20](models/lifted/README.md)，发布包示例选择 [Strong v0.7.0](models/strong/README.md)。引擎、游戏数据、OCR 文件和权重需要另行准备。切换模型请查看[文件清单](models/README.md)。

### 3. 准备识别资源

把 PP-OCRv6 small 的 `det.onnx`、`rec.onnx`、`keys.txt` 放进 `resource/model/ocr/`。导出游戏数据目录并生成数字识别资源。

```powershell
& $run -X utf8 -m harness.catalog
uv run --locked --group ocr python tools/build_digit_ocr.py
```

切换引擎或数据版本后重新导出目录。更换 OCR 模型后重新生成数字识别资源。

## 启动

打开模拟器，进入「卫戍协议」。首次运行可用 `--probe` 临时切到只读模式，检查后自动退出，不改配置。脚本会打印当前界面、模型和设备信息，不会点击游戏。

```powershell
& ./.venv/Scripts/python.exe -B -m harness.live --probe
```

检查通过后，建议先用 `games: 1`、`loop: false` 跑一局。下面三条命令按需要选一条。

```powershell
# 从活动入口开新局
& ./.venv/Scripts/python.exe -B -m harness.live --new

# 按最新存档继续未完成的对局
& ./.venv/Scripts/python.exe -B -m harness.live --resume

# 从当前界面接管
& ./.venv/Scripts/python.exe -B -m harness.live
```

- **连续开局**　设置 `live.loop: true` 和 `live.mode: auto`，使用 `--new`。按 `Ctrl+C` 停止脚本。
- **保留当前对局**　保持 `live.restart: false`。开启 `restart` 后执行 `--new` 会先结束旧局。
- **联合模拟**　设置 `live.multi: true`，手动建好或加入私人房后用 `--new` 启动。房主选「不搜寻队友」并等队友就绪后再运行，脚本会点击「协议启动」。非房主会就绪并等待房主开局。续跑时保持同一份多人配置。
- **多人结算**　自己被淘汰后脚本等待同盟结算。`passedRounds` 记录同盟通过回合数。达到设定局数后停留在结算页，可手动选择「回到同盟」。
- **只进入活动**　运行 `python -m harness.live --entrance-only`，打开 `live.multi` 指定的页签后退出。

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

每局的 `state.json` 保存续跑状态，`decisions.jsonl` 记录观测、决策和执行结果。设置 `live.save_battle_layout: true` 后，每次部署或移位完成都会保存一张准备期 PNG，配套的 `deployment` 日志记录文件名和当步全场布局。`starting battle` 仍记录最终布局。

### R4 单人规程 20

把 `paths.newsim_engine` 指向 R4 对应的训练引擎，设置 `live.policy: models/r4/upper-r4-42941376.pt` 和 `live.multi: false`，重新运行 `harness.catalog` 后用 `--new` 启动。R4 使用规则布阵。需要逐步确认时可以使用 `mode: confirm` 并关闭循环。

## 直播与录像

HUD 是直播画面上显示胜负、模型动作和概率的面板。默认同步时已安装所需依赖。关闭 `config.yaml` 的 `hud.enabled` 后，可以用 `uv sync --locked --no-group hud` 跳过 HUD 依赖。

在直播姬添加浏览器素材，或在 OBS 添加浏览器源。URL 填 `http://127.0.0.1:8765/obs_hud.html`，尺寸设为 360×900。
本地 PPO 提供前三个合法动作和概率。Strong 提供选中动作及其概率。模型未提供的数据留空。HUD 根据当日结算日志恢复胜负，同一局只计一次。

- `hud.enabled` 控制 OBS 服务。只开显示时，模型不会等待投票。
- `hud.danmaku_control` 默认关闭。显式开启后，支持投票的本地 PPO 在选卡时等待 `hud.danmaku_wait_seconds` 秒。日志中的 `proposedActionId`、`actionId` 和 `decisionSource` 分别记录原建议、最终动作和决策来源。
- 顶层配置 `recording.enabled` 单独控制 BOSS 录像，省略时沿用开启状态。录像从识别到 BOSS 战斗开始，存入当前对局目录的 `boss-r*.mp4`，录像状态另记在 `recordings.jsonl`。关闭 HUD 不影响录像。

离线预览可以单独运行 `& $run -X utf8 -m tools.obs_hud --mock`。切换到实战 HUD 前先退出 Mock，释放本机的 8765 端口。

## 开发与扩展

依赖在 [pyproject.toml](pyproject.toml) 中维护。修改后执行 `uv lock`，同时提交依赖声明和锁文件。`python tools/build_release.py` 从当前提交构建 Windows ZIP 和 SHA256 文件。推送与项目版本匹配的 `vX.Y.Z` 标签后，[发布工作流](.github/workflows/release.yml) 会创建 GitHub Release 草稿。

[模型适配器](harness/adapters/) · [直播插件](harness/plugins/) · [识别模板](resource/image/) · [MaaFW Pipeline](resource/pipeline/)
