# macOS 单人模拟（试验）

适用于 Apple Silicon Mac 上的原生明日方舟客户端。

## 准备环境

安装 uv、Python 3.12 和 Node.js。在仓库根目录运行以下命令，使用项目锁定的依赖。

```sh
uv sync --locked --no-default-groups
source .venv/bin/activate
```

解压 [v0.4.0 的 Windows x64 Portable 包](https://github.com/ArkStrongholdRL/ArkHarness/releases/tag/v0.4.0)，将下面的资源复制到源码目录。便携包内的 `data/` 和 `resource/` 对应源码目录中的 `assets/data/` 和 `assets/resource/`。

- `engines/newsim-lifted/`、`engines/alpha-ark/` 和 `models/alpha-ark/`
- `assets/data/catalog.json` 和 `assets/data/catalog-newsim.json`
- `integrations/field-recognition/`
- `assets/resource/image/commander/` 和 `assets/resource/image/commander-card/`
- 如需运行复奏模型，另复制 `models/adapter/models/`

OCR 模型不用复制，运行 `python tools/fetch_ocr.py` 下载。数字识别模型已在仓库中。

## 配置

首次使用时，将便携包中的 `config.yaml` 复制到仓库根目录。已有配置时请保留自己的文件。将 `device` 段改为下方内容，无需填写模拟器路径。

```yaml
device:
  controller: macos
```

v0.4.0 便携包默认使用 AlphaArk，`live.policy` 指向 `models/alpha-ark/econ-v0.3.0`。这里的 v0.3.0 是模型版本。沿用旧配置时，检查 `live.policy` 和 `paths.fallback_policy` 是否指向要使用的模型。也可以用 `--config 文件路径` 指定独立配置。

保持 `live.games` 为 1，将 `live.use_mumu` 设为 `false`，关闭多人、连打、自动重开、规则覆盖和录制。

## 启动

1. 打开《明日方舟》，停在「卫戍协议 → 个人模拟」入口。游戏内容区保持 16:9，推荐 1280 × 720。给终端授予屏幕录制权限。
2. 在已激活虚拟环境的终端执行 `python -m harness.live --probe`。确认输出中的 `screen.screen` 为 `entrance`，并核对 `policy`。若显示 `unknown`，请检查游戏是否停在个人模拟入口。Mac 下省略参数也只会读屏。
3. 给终端授予辅助功能权限。确认没有需要保留的游戏进度，再执行 `python -m harness.live --new`。中断后如本地存档与游戏仍为同一局，可用相同模型执行 `python -m harness.live --resume` 继续。没有可恢复的存档时，续跑会停止。

按 Ctrl+C 请求停止，等待进程退出后再操作游戏。运行中保持窗口可见，避免最小化、切换桌面或改变窗口尺寸。日志和存档位于 `logs/live/`。

## Android Emulator

在运行 ArkHarness 的同一台电脑上启动 Google Android Emulator，设为横屏 1280 × 720。用 Android SDK 的 `adb devices` 确认序列号和在线状态。将上面的原生客户端配置替换为以下内容，按实际情况修改 SDK 路径和序列号。

```yaml
device:
  controller: avd
  adb: /Users/yourname/Library/Android/sdk/platform-tools/adb
  address: emulator-5554
```

将 `live.use_mumu` 和 `recording.enabled` 设为 `false`。此模式通过 AVDExtras 读取模拟器共享内存，通过 MaaTouch 操作安卓触屏，无需 macOS 屏幕录制或辅助功能授权。若共享内存不可用，连接会报错。可手动切换到普通 ADB 配置排查。

进入个人模拟入口后，先用 `python -m harness.live --probe` 只读检查，再用 `python -m harness.live --new` 开始一局。AVD 模式下不要省略 `--probe` 来检查连接。
