# 桌面程序

`src/` 是 Svelte 界面，`src-tauri/` 是 Tauri 外壳，`tools/desktop.py` 是它调用的 Python 入口。Windows 和 macOS 发行包共用此界面。

- 只改界面：`npm run dev`，用浏览器打开 <http://localhost:5173>，页面使用 `src/mock.js` 的假数据。网址后加 `?view=match`、`?view=error` 或 `?view=resume` 直接看对应画面，`?view=match&options` 看多个候选。Windows 版的页面加 `?system=windows`，再加 `&via=win32`、`avd`、`adb`、`modavd` 看不同的连接方式，加 `&none` 看没有找到设备，加 `&lite` 看模型尚未下载的 lite 版，加 `&full` 看需要完整包的更新。
- 连着真实程序改：`npx tauri dev`。需要先准备好仓库根目录的 Python 环境。
- 编译：`npx tauri build --no-bundle`。

界面和外壳之间的调用与事件都列在 `src/bridge.js`。下拉框、标签页、开关这些控件用 [Bits UI](https://bits-ui.com)，它只管交互，样式写在 `src/components/`。颜色只在 `src/theme.css` 定义。
