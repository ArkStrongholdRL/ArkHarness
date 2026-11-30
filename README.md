![ArkHarness 封面：卫戍协议强化学习](public/hero.png)

![Windows](https://img.shields.io/badge/platform-Windows-0078D4)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![MaaFramework](https://img.shields.io/badge/powered%20by-MaaFramework-5865F2)

明日方舟「卫戍协议」规程Harness。Windows + MuMu + MaaFramework。

还不算非常完整，目前只按照自己的需求完善了模板，接入其他模型可以修改调用点`live.py`
## 首次准备

需要 MuMu、ADB、Node.js、uv。在 [config.yaml](config.yaml) 中填写本机的 `paths` 和 `device`。相对路径以项目根目录为基准。ADB 地址也在 `device.address` 中设置。

```powershell
uv venv --python 3.12
uv pip install -r requirements-screen.txt
uv pip install torch --index-url https://download.pytorch.org/whl/cpu

$run = '.\.venv\Scripts\python.exe'
& $run -X utf8 -m harness.catalog
```

把 PP-OCRv6 small 的 `det.onnx`、`rec.onnx`、`keys.txt` 放进 `resource/model/ocr/`。已有匹配的 `data/catalog.json` 可跳过导出。

放好 OCR 文件后生成数字专用识别资源。更新原始 OCR 模型后重新运行这一步。

```powershell
uv run --with onnx python tools/build_digit_ocr.py
```

## 启动

MuMu 设为 1280×720，进入「卫戍协议」入口。

先用 `config.yaml` 中填写的 ADB 路径和地址建立连接。例如：

```powershell
& 'D:\ADB\platform-tools\adb.exe' connect 127.0.0.1:16384
```

在 `config.yaml` 的 `live` 段设置运行参数，启动方式由命令行指定。

```powershell
$run = '.\.venv\Scripts\python.exe'
& $run -X utf8 -m harness.live --resume
```

| 用途 | 启动参数 | `live` 设置 |
| --- | --- | --- |
| 检查连接和模型 | 无参数，读取当前画面 | `mode: observe`、`probe: true` |
| 自动开新局 | `--new` | `mode: auto`、`probe: false` |
| 自动续跑 | `--resume` | `mode: auto`、`probe: false` |
| 返回入口再开新局 | `--restart` | `mode: auto`、`probe: false` |

`live.policy` 为空时，续档沿用存档模型，新局优先加载 `models/P14-model-81M.pt`，缺少时使用 `paths.fallback_policy`。将 `live.overrides` 设为 `false` 可切回基础规则。日志位于 `logs/live/`。

实机测试新布阵器时使用 `mode: auto` 和 `normal_layout: true`。普通回合的提案、采用或回退原因记录在 `logs/live/<game>/decisions.jsonl` 的 `normal layout` 条目里。

将 `live.save_battle_layout` 设为 `true` 后，每回合点击准备就绪前会把跟踪器里的最终站位、朝向和装备写到同一日志的 `starting battle` 条目，字段名为 `battleLayout`。

离线模拟读取 `sim` 段。商店模板采集读取 `live` 段，使用 `mode: auto`、`overrides: true` 和 `probe: false`。

```powershell
& $run -X utf8 -m harness.sim
& $run -X utf8 -m tools.collect_shop_portraits
```

离线评测的 Node 入口和首领回放脚本位于 `test/`。首领回放可用 `node test/replay_boss.mjs logs/live/game12 14` 启动。

## OBS 直播 HUD

在项目根目录安装 HUD 依赖。实战 HUD 由 `config.yaml` 的 `hud.enabled` 控制。设为 `true` 后照常启动 `harness.live`。

```powershell
uv pip install 'aiohttp>=3.12,<4'
$run = '.\.venv\Scripts\python.exe'
```

在直播姬添加浏览器素材，或在 OBS 添加浏览器源。URL 填 `http://127.0.0.1:8765/obs_hud.html`，尺寸设为 360×900。
侧栏会显示模型的前三个合法动作及其概率、盟约层数、悬赏估计和本次运行中确认的刷新与锁血统计。

离线预览可以单独运行 `& $run -X utf8 -m tools.obs_hud --mock`。切换到实战 HUD 前先退出 Mock，释放本机的 8765 端口。
