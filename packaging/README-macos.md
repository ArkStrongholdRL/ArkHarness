# ArkHarness · macOS（试验）

适用于 Apple Silicon Mac 上的原生明日方舟客户端，仅支持个人模拟单局。

## 首次使用

1. 解压到固定目录。`ArkHarness.app` 和 `app` 文件夹要放在一起，不要单独移动。
2. 本软件没有 Apple 开发者签名，直接打开会被系统拦截。打开「终端」，输入 `xattr -dr com.apple.quarantine `（末尾有空格），把解压出的 ArkHarness 文件夹拖进终端，按回车。只需执行一次。
3. 双击 `ArkHarness.app`。
4. 点击「检查连接」和「开始新局」时，缺少的「屏幕录制」或「辅助功能」权限会自动打开对应的系统设置。允许 ArkHarness 后，退出并重新打开 ArkHarness。

## 使用

1. 打开《明日方舟》，停在「卫戍协议 → 个人模拟」入口。窗口保持 16:9，推荐 1280 × 720。
2. 点击「检查连接」。该操作只截图，不会点击游戏。
3. 点击「开始新局」。中断后保持模型和游戏现场不变，点击「继续对局」。
4. 点击「停止」会在当前操作结束后退出。运行时不要最小化游戏、切换桌面或调整窗口大小。

有新版本时，窗口右上角会提示。更新时下载并解压新包，再把旧的 `app/config` 和 `app/logs` 移到新的 `app` 文件夹，即可沿用设置和存档。如果更新后权限失效，在系统设置的权限列表中移除旧的 ArkHarness，再重新允许。

设置在 `app/config/launcher.yaml`，对局日志及存档在 `app/logs/live`。分享日志前请清除个人信息。

发行包内含 AlphaArk、Siracusa V23 和 Solo20，决策模型仅供非商业使用，详见 NOTICE。项目许可见 LICENSE。Python 许可见 `app/runtime`。
