# macOS 单人模拟（试验）

适用于 Apple Silicon Mac 上的原生明日方舟客户端。

自 v0.8 开始暂停提供 macOS 预编译包。请按下文从源码运行。

## 准备环境

安装 Git 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)，Python 3.12 由 uv 自动安装。在源码仓库根目录执行。

```sh
uv run tools/setup_workspace.py
source .venv/bin/activate
```

脚本会安装依赖，准备目录数据、识别模型、AlphaArk 和 Siracusa V23，生成 Mac 用的 `config.yaml`。重复运行会保留已有配置和启动器。

如果以前手动装过 AlphaArk，请移走仓库里的 `engines/alpha-ark/`。它会优先于 assets/static/alpha-ark。

## 配置

已有 `config.yaml` 时脚本不会改它，请自行确认 `device.controller` 是 `macos`。

将 `live.policy` 和 `paths.fallback_policy` 都设为 `models/alpha-ark/econ-v0.3.2`。保持 `live.games` 为 1，将 `live.use_mumu` 设为 `false`，关闭多人、连打、自动重开、规则覆盖和录制。也可以用 `--config 文件路径` 指定独立配置。

## 启动

使用命令行可直接跳到下方步骤。仅在自行构建桌面程序时，安装 Node.js 22 或以上版本和 [Rust](https://rustup.rs) 1.90 或以上版本，再从仓库根目录执行。

```sh
(cd ui && npm ci && npm run tauri -- build --no-bundle)
ui/src-tauri/target/release/arkharness
```

命令行启动步骤如下。

1. 打开《明日方舟》，停在「卫戍协议 → 个人模拟」入口。游戏内容区保持 16:9，推荐 1280 × 720。给终端授予屏幕录制权限。
2. 在已激活虚拟环境的终端执行 `python -m harness.live --probe`。确认输出中的 `screen.screen` 为 `entrance`，并核对 `policy`。若显示 `unknown`，请检查游戏是否停在个人模拟入口。Mac 下省略参数也只会读屏。
3. 给终端授予辅助功能权限。确认没有需要保留的游戏进度，再执行 `python -m harness.live --new`。中断后如本地存档与游戏仍为同一局，可用相同模型执行 `python -m harness.live --resume` 继续。没有可恢复的存档时，续跑会停止。

按 Ctrl+C 请求停止，等待进程退出后再操作游戏。运行中保持窗口可见，避免最小化、切换桌面或改变窗口尺寸。日志和存档位于 `logs/live/`。

## Android Emulator

在运行 ArkHarness 的同一台电脑上启动 Google Android Emulator，设为横屏 1280 × 720。桌面程序：在「设备」页选「安卓官方模拟器（AVD）」，再选搜到的设备。也可以用命令行：用 Android SDK 的 `adb devices` 确认序列号和在线状态。将上面的原生客户端配置替换为以下内容，按实际情况修改 SDK 路径和序列号。

```yaml
device:
  controller: avd
  adb: /Users/yourname/Library/Android/sdk/platform-tools/adb
  address: emulator-5554
```

将 `live.use_mumu` 和 `recording.enabled` 设为 `false`。此模式通过 AVDExtras 读取模拟器共享内存，通过 MaaTouch 操作安卓触屏，无需 macOS 屏幕录制或辅助功能授权。若共享内存不可用，连接会报错。可手动切换到普通 ADB 配置排查。

进入个人模拟入口后，先用 `python -m harness.live --probe` 只读检查，再用 `python -m harness.live --new` 开始一局。AVD 模式下不要省略 `--probe` 来检查连接。
