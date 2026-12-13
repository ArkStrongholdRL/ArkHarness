# ArkHarness · Windows x64

请先完整解压到可写的短路径，例如 D:\ArkHarness。双击 ArkHarness.exe。
无需自行安装 Python、Node.js 或下载模型。默认使用 MuMu，也可以试用 Win32 连接 PC 客户端。

1. 打开 MuMu，将分辨率设为 1280 × 720，进入「卫戍协议」。
2. 在启动器中确认 MuMu 安装目录、ADB 程序和实例地址，点击「检查连接」。检查不会点击游戏。
3. 首次建议用 Lifted 选择个人模拟、单局，点击「开始新局」。联合模拟请先手动进入私人房。
4. 点击「停止」会在当前操作结束后退出，不会主动结束游戏。继续对局请保持模型和游戏现场不变，点击「继续存档」。
5. 启动器保存设置到 config/launcher.yaml。对局日志及存档在 logs/live 下。分享日志前请清除个人信息。

## Win32 实验模式

1. 无需安装 MuMu 或 ADB。打开 PC 客户端，使用 16:9 窗口模式，建议 1280 × 720，进入「卫戍协议」。
2. 在启动器选择「Win32（实验）」，点击「刷新」，选择游戏本体窗口。每次重开启动器或游戏后请重新选择。
3. 先点「检查连接」。该操作只检查截图、识别和模型加载，不会测试点击和拖拽。
4. 首次建议选择个人模拟、仅一局。运行中请保持窗口大小不变，不要最小化。
5. 若画面能识别但操作无效或偏移，请点「停止」，记下窗口分辨率、系统缩放比例、出问题的操作和启动器日志。

截图采用 FramePool，鼠标操作采用 PostMessage。游戏客户端能否响应后台操作仍需实测。

包含 ArkHarness、Lifted、hyouv/strong v0.7.0、Stronghold Protocol 引擎及本地推理和识别资源。
项目许可见 LICENSE。Strong 的说明与许可见 engines/hyouv-strong-v070 下的 NOTICE 和 LICENSE。
引擎上游 https://github.com/sganggs/Stronghold-Protocol ，本包包含适配后的运行源码。
Python 和 Node.js 许可见 runtime，Python 依赖许可见对应发行包目录。
