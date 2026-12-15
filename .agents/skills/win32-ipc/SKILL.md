---
name: win32-ipc
description: 在 ArkHarness 调试明日方舟 PC 客户端时，用 MaaFramework IpcController 连接管理员权限的 Win32 Provider，检查截图、窗口选择、输入模式和连接失败。用于 Win32 实机调试，ADB、模拟器和纯离线回放无需启动 Provider。
---

# Win32 管理员调试

普通权限运行 Codex、启动器和测试脚本。只有 `tools.win32_provider` 需要管理员权限。它在同一 Windows 登录会话内控制游戏窗口，客户端通过 MaaFramework 的 `IpcController` 复用这条连接。项目使用自己的 Provider，无需启动 Windows 子会话。

## 1. 确认环境

两个 PowerShell 都从同一仓库根目录运行。项目锁定版本见 `pyproject.toml` 和 `uv.lock`。本流程已用 [MaaFramework 6.1.0-beta.2](https://github.com/MaaXYZ/MaaFramework/releases/tag/v6.1.0-beta.2) 的 Python 绑定验证。

```powershell
.\.venv\Scripts\python.exe -X utf8 -c "from importlib.metadata import version; from maa.controller import IpcController; import zmq; print(version('maafw'), zmq.__version__)"
```

缺少绑定或依赖时先关闭占用环境的进程，在普通终端执行 `uv sync --locked`。只打开一个明日方舟 PC 游戏窗口，设为 16:9 窗口模式，保持可见、未最小化，连接期间不要缩放窗口。

## 2. 启动管理员端

先确认是否已有对应模式的 Provider，已有就复用。需要新启动时，由用户在管理员 PowerShell 执行以下命令，保持终端打开。不要提升整个开发环境的权限。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m tools.win32_provider
```

默认前台。其他模式在命令末尾追加表中一个参数。看到 `Win32 已连接` 和 `Win32 IPC · 窗口句柄:进程号 · 输入方式 · Ctrl+C 退出` 后，再连接客户端。

| 启动器选项 | 管理员端参数 | 客户端配置及探针模式 | 调试时注意 |
| --- | --- | --- | --- |
| 前台（推荐） | 无 | `seize` | FramePool 截图，运行时接管鼠标，支持项目快捷键 |
| 后台触控 | `--anchored-touch` | `anchored_touch` | FramePool 截图，不移动鼠标和窗口，遮挡时可能短暂置顶 |
| 后台（实验） | `--background` | `window_pos` | PrintWindow 截图，点击时窗口可能短暂移动 |

一次只连接一个客户端。切换模式时先结束客户端，再在管理员端按 Ctrl+C，用对应参数重启。游戏重启或窗口重建后，重新启动 Provider 并重新选择窗口。

## 3. 普通权限下只读自检

先结束占用连接的任务。探针直接调用 `connect_game`，无需修改配置。默认只取一帧，不点击、不拖拽、不发按键。将 `seize` 换成管理员端实际模式。

```powershell
.\.venv\Scripts\python.exe -X utf8 .agents\skills\win32-ipc\scripts\probe.py --method seize
```

退出码为 0 且输出 `OK  seize  1280 × 720  BGR`，表示连接成功并收到尺寸正确、非全黑的画面。需要目视核对时追加 `--save`，查看输出的 `debug/win32-ipc/probe-*.png`。截图成功仅证明截图通道可用。只有任务明确要求操作游戏时，才继续执行相应动作。

## 4. 接入启动器或脚本

- **启动器**。普通终端执行 `.\.venv\Scripts\python.exe -m tools.launcher`。在设备页选 Win32 和对应窗口，勾选「IPC（开发）」，选同一输入方式，再点「检查连接」。这一步还会检查界面识别。
- **脚本**。在现有配置的 `device` 下合并以下三项，保留其他必填字段。默认读取 `config.yaml`，可在普通终端用 `$env:ARK_HARNESS_CONFIG` 指定另一份完整配置。修改后重新启动脚本。启动器勾选状态不会自动应用到独立脚本。

```yaml
device:
  controller: win32
  win32_ipc: true
  win32_input: seize
```

使用 `harness.screen.capture.session()` 进入正式链路。需留存回归样例时运行 `.\.venv\Scripts\python.exe -X utf8 -m harness.screen.capture --screen win32-ipc`，样例写入 `samples/win32-ipc/`。普通脚本直接调用 `connect_window()` 会绕过 IPC。PC 使用 `resource_pc`，仅前台模式额外加载 `resource_pc_keys`。

## 5. 按失败位置排查

| 现象 | 先检查 |
| --- | --- |
| 提示管理员权限或只允许一个窗口 | 确认管理员终端、游戏进程和窗口数量。普通终端可执行 `.\.venv\Scripts\python.exe -X utf8 -c "from harness.screen.device.win32 import windows; print(windows())"` 查看匹配结果 |
| IPC 未就绪 | 比对双方模式和窗口。独立脚本若继承过期窗口，可在当前普通终端执行 `Remove-Item Env:ARK_HARNESS_WINDOW -ErrorAction SilentlyContinue` 后重新自动发现。启动器里重新选择窗口 |
| IPC 连接失败、超时 | 结束占用连接的客户端，检查管理员端是否仍在运行。每次连接使用新的会话信息，勿复用旧连接串 |
| 黑屏、尺寸异常 | 恢复窗口、检查客户区比例和管理员端的截图方式。先查 `debug/win32-provider/maafw.log` 和 `debug/win32-ipc/maafw.log` |
| 后台触控在左侧或上方副屏有偏移 | 核对 [虚拟屏幕坐标修复](https://github.com/MaaXYZ/MaaFramework/issues/1645) 和当前 Win32 模块版本。可移到主屏隔离问题 |
| 截图正常但节点不命中 | 核对 PC 校准和资源覆盖，再按 [MaaTrace 技能](../arkharness-maatrace/SKILL.md) 定位首个偏离节点，遵守根目录 AGENTS.md 的动作和重试约束 |

结束调试先停客户端，再关闭本次启动的管理员端。报告输入方式、失败阶段、错误摘要和检查结果。不要打印、落盘或转发 IPC 连接串、令牌或共享内存内容。分享日志前检查敏感信息。

维护时对照 `tools/win32_provider.py`、`harness/screen/device/ipc.py`、`harness/screen/device/win32.py` 和 `harness/screen/capture.py`。协议背景见 [MaaFramework IPC 控制器与 Provider 文档说明](https://github.com/MaaXYZ/MaaFramework/pull/1677)。
