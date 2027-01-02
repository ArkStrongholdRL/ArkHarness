<a href="docs/README.md"><img src="docs/images/hero.webp" alt="ArkHarness · 明日方舟卫戍协议" width="100%"></a>

<p align="center">
  <a href="docs/README.md#下载说明"><img src="docs/images/install.svg" alt="下载说明" height="38"></a>
  <a href="docs/README.md#首次准备"><img src="docs/images/models.svg" alt="使用指南" height="38"></a>
  <a href="docs/README.md#llm-接入"><img src="docs/images/guides.svg" alt="LLM 接入" height="38"></a>
  <a href="https://github.com/ArkStrongholdRL/ArkHarness/issues"><img src="docs/images/issues.svg" alt="问题反馈" height="38"></a>
  <a href="https://qm.qq.com/q/UStKTtlhGa"><img src="docs/images/qq.svg" alt="加入 QQ 群 1087240380" height="38"></a>
</p>

<p align="center">
  <img src="docs/images/arkharness-small.webp" alt="" width="32" height="32" align="absmiddle">
  <strong>ArkHarness · 《明日方舟》「卫戍协议」AI 自动化框架</strong>
  &nbsp;<a href="https://github.com/ModAVD/ModAVD"><img src="docs/images/modavd.svg" alt="推荐使用 ModAVD" height="36" align="absmiddle"></a>
</p>

- **轻松接入新模型**　模型开发者无需关心具体业务实现，只需要维护 adapter 即可。
- **布阵器**　[ArkGuardRL-Core](https://github.com/ArkStrongholdRL/ArkGuardRL-Core) 的 V3.2 布阵器，会看地图、敌人路线和干员技能配合来摆位。
- **插件扩展**　用插件实现直播互动、实时胜率统计等功能。

<img src="docs/images/start.svg" alt="01 快速启动" width="100%">

1. **下载启动器**　在 [Releases](https://github.com/ArkStrongholdRL/ArkHarness/releases) 下载 `-lite.zip`（体积小，首次启动联网安装）或 `-full.zip`（已包含全部依赖和模型），完整解压后双击 `ArkHarness.exe`。lite 的决策模型按需下载。
2. **连接设备**　将模拟器或 PC 端分辨率设为 **16:9**（推荐 1280 × 720），打开《明日方舟》。
3. **开始对局**　进入「卫戍协议」活动入口，在「对局」页选择模式和模型，然后点击开始！

macOS 原生客户端见 [Mac 使用指南](docs/macos/README.md)。

使用本机 AVD 时，可选择「AVD Extras」或手动[配置 AVDExtras 截图和 MaaTouch 触控](docs/macos/README.md#android-emulator)。

<img src="docs/images/multi.svg" alt="02 联合模拟" width="100%">

在「对局」页选择「联合模拟」，手动创建或加入私人房。

- **房主**　建房后点击「开始新局」，等待全体队员准备就绪。
- **队员**　进房后点击「开始新局」，等待房主开局。

![联合模拟准备阶段](docs/images/multiplayer.webp)

<img src="docs/images/adapters.svg" alt="03 扩展开发" width="100%">

![ArkHarness 架构图](docs/images/architecture.svg)

- **开发插件**　用 `events.subscribe` 订阅决策（`decision`）、阶段变化（`phase`）或结算（`match_result`）事件。[首领录像插件](harness/plugins/recording.py)演示了如何根据对局事件开始和结束录像。
- **接入本地模型**　按[适配器接口](harness/adapters/contract.py)声明模型需要的输入，再将输出转换为游戏指令。可参考 [AlphaArk](harness/adapters/alpha_ark/backend.py) 的实现。
- **接入大模型**　通过 [MCP 适配器](harness/adapters/mcp/backend.py)读取对局状态、执行操作，配合 [RAG 攻略检索](tools/guide_rag/README.md)查询玩法和策略。

<img src="docs/images/policies.svg" alt="04 关于模型" width="100%">

启动器支持 AlphaArk、Siracusa V23、Solo20 和 MCP，也欢迎大家来PR自己的模型适配器！

| 模型 | 训练与设计 |
| --- | --- |
| [**AlphaArk v0.3.2**](https://github.com/Archettto/alpha-ark) | Archettto 训练的模型，我们续训后支持多指挥官，权重仅供非商业使用，见 [NOTICE](NOTICE)。 |
| [**Siracusa V23**](https://github.com/JayziLi/siracusa-ai) | JayziLi 训练的铃兰叙拉古模型。支持铃兰主动指令，沿用 AlphaArk 站位。[使用说明](models/README.md#siracusa-v23) |
| [**Solo20**](models/README.md#solo20) | 发行包内置，支持更多指挥官和盟约。 |

<img src="docs/images/credits.svg" alt="05 特别感谢" width="100%">

感谢以下项目和开发者对 ArkHarness 的帮助与启发。

- **MaaFramework**　提供高效的自动化框架，负责界面识别和操作执行。
- **sganggs**　开发了 Protocol 模拟器。
- **Stardust-minus**　提出了将决策分为上下两层的分层强化学习（HRL）思路。
- **hyouv**　提出了结合端到端训练与知识蒸馏的方法。
- **Archettto**　训练了默认模型 [AlphaArk](https://github.com/Archettto/alpha-ark)。
- **JayziLi**　训练了铃兰叙拉古模型 [Siracusa V23](https://github.com/JayziLi/siracusa-ai)。
- **isHarryh**　整理了 [Ark-Models](https://github.com/isHarryh/Ark-Models)，启动器进度条里的苇草小人取自这里。素材版权归上海鹰角网络有限公司所有，不得用于商业用途。
- 以及...所有参与本项目的贡献者！

<a href="https://github.com/ArkStrongholdRL/ArkHarness/graphs/contributors"><img src="https://contrib.rocks/image?repo=ArkStrongholdRL/ArkHarness" alt="ArkHarness 贡献者"></a>

---

欢迎加入 [ArkHarness｜卫戍协议 AI 自动化](https://qm.qq.com/q/UStKTtlhGa) QQ 群（群号 `1087240380`），也欢迎[提交问题](https://github.com/ArkStrongholdRL/ArkHarness/issues)或贡献代码。

ArkHarness 采用 [GPL-3.0-only](LICENSE) 许可证。
