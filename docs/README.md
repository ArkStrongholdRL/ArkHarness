# ArkHarness 项目导航

| 要做的事 | 入口 |
| --- | --- |
| 安装、启动或恢复对局 | [运行说明](../README.md#首次准备) · [默认配置](../config.yaml) |
| 构建 Windows ZIP、创建发布草稿 | [打包与发布](release/README.md) |
| 切换模型、核对权重位置 | [模型目录](../models/README.md) · [Strong v0.7.0](hyouv-fuzou/README.md) |
| 接入模型或直播插件 | [能力声明](development/README.md#模型适配器与插件) · [事件订阅](../harness/plugins/__init__.py) |
| 调整设备操作 | [MaaFW Pipeline](../resource/pipeline/) · [设备桥接](../harness/screen/) |
| 排查实机识别和预演差异 | [单人规程 20 校准](live-calibration/README.md) · [离线测试](../test/) |
| 离线回放和模板维护 | [开发与验证](development/README.md) |

## 文件放置

- `harness/adapters/` 放各模型的观测编码和指令翻译，`harness/plugins/` 放直播、录制等订阅者。
- `bridge/` 放 Node 侧车代码，`data/` 放数据表和快照，`calib/` 放标定数据。
- `tools/` 放维护脚本。[危险格处理脚本](../tools/patch_hazard_tiles.py)读取指定引擎的数据。用 `python tools/patch_hazard_tiles.py <引擎目录> --dry` 预览变更。[关卡快照](../data/stages-act3-hazard.json)单独保存在数据目录。
- `docs/archive/` 放历史资料。本地的 `reports/`、`migrations/` 和早期架构草案保留当时的路径与假设。
- `logs/live/` 保存对局记录，`debug/` 和 `samples/` 保存本地调试产物。
