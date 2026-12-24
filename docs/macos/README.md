# macOS 单人模拟（试验）

适用于 Apple Silicon Mac 上的原生明日方舟客户端。

普通用户请从 [Releases](https://github.com/ArkStrongholdRL/ArkHarness/releases/latest) 下载 `macos-arm64` 包，按包内「使用说明.md」操作，无需安装以下环境。没有该附件的旧版本和源码开发请继续往下看。

## 准备环境

安装 Git、GitHub CLI（`gh`）、uv、Python 3.12 和 Node.js 22 或以上版本。确保 `gh` 可以下载 GitHub Release 附件，首次使用可运行 `gh auth login`。以下命令在源码仓库根目录执行。

```sh
uv sync --locked --no-default-groups --group ocr
source .venv/bin/activate
uv pip install 'torch==2.15.0'
```

## 复制基础资源

解压 [ArkHarness v0.4.0 Windows x64 Portable 包](https://github.com/ArkStrongholdRL/ArkHarness/releases/tag/v0.4.0)，将 `pkg` 改成解压后含 `config.yaml` 的目录。**只复制基础资源**。包内的 `engines/alpha-ark/` 和 `models/alpha-ark/` 属于 AlphaArk v0.3.0，不能用于当前版本。

```sh
pkg="$HOME/Downloads/ArkHarness"
mkdir -p engines integrations assets/data assets/resource/image assets/resource/model/ocr
cp -R "$pkg/engines/newsim-lifted" engines/
cp -R "$pkg/integrations/field-recognition" integrations/
cp "$pkg/data/catalog.json" "$pkg/data/catalog-newsim.json" assets/data/
cp -R "$pkg/resource/image/commander" assets/resource/image/
cp "$pkg/resource/model/ocr/"{det.onnx,rec.onnx,keys.txt} assets/resource/model/ocr/
python tools/fetch_ocr.py
```

`fetch_ocr.py` 会校验刚复制的三个 OCR 文件。指挥官卡片模板由程序首次加载时生成。

如需运行复奏模型，另将包内的 `models/adapter/models/` 复制到仓库同名目录。

## 安装 AlphaArk v0.3.2

如果之前装过 AlphaArk，请先将仓库内已有的 `engines/alpha-ark/`、`.local/alpha-ark/` 和 `models/alpha-ark/` 移到仓库外备份。运行时优先加载 `engines/alpha-ark/`，旧文件会遮住新安装的源码。

```sh
python -B -X utf8 tools/install_alpha_ark.py --engine engines/newsim-lifted
```

脚本将固定版本的 AlphaArk 源码装到 `.local/alpha-ark/`，下载 `econ-v0.3.2`、`econ-v0.3.2.json` 和 `placement-v0.2.0.pt`，导出 `models/alpha-ark/placement.onnx`。看到 `AlphaArk v0.3.2 verified` 表示校验通过。PyTorch 仅用于导出，之后可运行 `uv sync --locked --no-default-groups` 恢复运行环境。

## 配置

首次使用时执行 `cp "$pkg/config.yaml" config.yaml`。已有配置请保留原文件。将整个 `device` 段替换为下方内容。

```yaml
device:
  controller: macos
```

将 `live.policy` 和 `paths.fallback_policy` 都设为 `models/alpha-ark/econ-v0.3.2`。保持 `live.games` 为 1，将 `live.use_mumu` 设为 `false`，关闭多人、连打、自动重开、规则覆盖和录制。也可以用 `--config 文件路径` 指定独立配置。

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
