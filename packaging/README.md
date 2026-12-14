# ArkHarness · Windows x64

请先完整解压到可写的短路径，例如 D:\ArkHarness。双击 ArkHarness.exe。
内含 Lifted、Strong、Python 和 Node.js。首次启动默认选择 MuMu。使用其他模拟器时请先切换连接方式。

1. 打开模拟器，将分辨率设为 1280 × 720，进入「卫戍协议」活动入口。
2. 在「设备」页选择 ModAVD Extras、MuMu 或 ADB。ModAVD Extras 和 ADB 会自动搜索设备，多开时请核对实例。点击「检查连接」，检查不会点击游戏。
3. 首次建议用 Lifted 选择个人模拟、单局，点击「开始新局」。联合模拟请先手动进入私人房。
4. 点击「停止」会在当前操作结束后退出，不会主动结束游戏。继续对局请保持模型和游戏现场不变，点击「继续存档」。
5. 启动器保存设置到 config/launcher.yaml。对局日志及存档在 logs/live 下。分享日志前请清除个人信息。

## Agent 决策

在「对局」页选择 MCP，直接点「继续对局」或「开始新局」。个人模拟的「开始新局」会放弃旧局。

1. 点击「复制 Prompt」，发给支持本机 MCP 的 Agent。首次使用时，Agent 可按提示为 Codex、Claude Code 或其他兼容客户端注册 ArkHarness。若客户端要求重开会话，请在新会话里再发一次 Prompt。
2. 开局、续局和停止由启动器控制。Agent 用 `next_decision` 等待局面。若返回 `idle`，在启动器中选择「继续对局」或「开始新局」即可。
3. Agent 每回合用 `guide_context` 查攻略，带当前 `decisionId` 提交动作。首条决策从 Agent 取到局面后开始计时，单次限时 180 秒。点击「停止」会解除等待。游戏内倒计时仍会继续。

重开启动器后再次复制 Prompt 即可复用注册。移动安装目录后需更新客户端中的服务路径。仅向可信的 Agent 授予工具权限。

## Win32 实验模式

1. 无需安装 MuMu 或 ADB。打开 PC 客户端，使用 16:9 窗口模式，建议 1280 × 720，进入「卫戍协议」。
2. 在启动器选择「Win32（实验）」，点击「刷新」，选择游戏本体窗口。每次重开启动器或游戏后请重新选择。
3. 先点「检查连接」。该操作检查设备、截图和界面识别，不会加载模型或测试点击和拖拽。
4. 首次建议选择个人模拟、仅一局。运行中请保持窗口大小不变，不要最小化。
5. 若画面能识别但操作无效或偏移，请点「停止」，记下窗口分辨率、系统缩放比例、出问题的操作和启动器日志。

截图采用 FramePool，鼠标操作采用 PostMessage。游戏客户端能否响应后台操作仍需实测。

包含 ArkHarness、Lifted、hyouv/strong v0.7.0、Stronghold Protocol 引擎及本地推理和识别资源。
项目许可见 LICENSE。Strong 的说明与许可见 engines/hyouv-strong-v070 下的 NOTICE 和 LICENSE。
引擎上游 https://github.com/sganggs/Stronghold-Protocol ，本包包含适配后的运行源码。
Python 和 Node.js 许可见 runtime，Python 依赖许可见对应发行包目录。
