<a href="guide/README.md"><img src="public/hero.webp" alt="ArkHarness · 明日方舟卫戍协议" width="100%"></a>

<p align="center">
  <a href="guide/README.md#下载说明"><img src="public/install.svg" alt="下载说明" height="42"></a>
  <a href="guide/README.md#首次准备"><img src="public/models.svg" alt="使用指南" height="42"></a>
  <a href="guide/README.md#llm-接入"><img src="public/guides.svg" alt="LLM 接入" height="42"></a>
  <a href="https://github.com/ArkStrongholdRL/ArkHarness/issues"><img src="public/issues.svg" alt="问题反馈" height="42"></a>
</p>

<p align="center">
  <img src="public/arkharness-small.webp" alt="" width="24" height="24" align="absmiddle">
  <strong>ArkHarness · 《明日方舟》「卫戍协议」AI 自动化框架</strong>
  &nbsp;<a href="https://github.com/ModAVD/ModAVD"><img src="public/modavd.svg" alt="推荐使用 ModAVD" height="36" align="absmiddle"></a>
</p>

- **多人联合模拟** 单人、联合模拟都支持！
- **自动决策**　内置强化学习模型，根据商店、手牌和棋盘自动决定。亦可使用MCP协议供大模型接入！
- **插件化架构**　自己训练了模型？只需写好适配器即可直接接入，无需重复造轮子！也可以接入直播插件、实时胜率插件等~

<img src="public/start.svg" alt="01 快速启动" width="100%">

1. 在 [Releases](https://github.com/ArkStrongholdRL/ArkHarness/releases) 下载以 `-windows-x64-portable.zip` 结尾的便携包，解压后双击 `ArkHarness.exe`。
2. 将模拟器分辨率设为 **16:9**，打开《明日方舟》。在「设备」页选择连接方式.
3. 进入「卫戍协议」活动入口，在「对局」页选择配置后可直接开始

使用 PC 客户端可试用 [Win32 连接](packaging/README.md#win32-实验模式)。从源码运行请看[使用指南](guide/README.md#首次准备)。

<img src="public/multi.svg" alt="02 联合模拟" width="100%">

在「对局」页选择「联合模拟」，手动创建或加入私人房。

1. **房主** 建房后点击「开始新局」，等待全体准备就绪。
2. **队员** 进房后点击「开始新局」，等待房主开局。

![联合模拟准备阶段](public/multiplayer.webp)

<img src="public/adapters.svg" alt="03 扩展开发" width="100%">

想改变 AI 的下棋策略，可以接入新的决策模型。想记录下每回合的选择，也可以写一个插件，订阅核心发出的决策和结算事件。

![ArkHarness 架构图](public/architecture.svg)

- **开发插件**　在入口用 `events.subscribe` 注册订阅者，按需监听决策（`decision`）、阶段变化（`phase`）或结算（`match_result`）等信息。示例的[首领录像插件](harness/plugins/recording.py)展示了如何根据对局事件开始和结束录像。
- **接入本地模型**　按[适配器接口](harness/adapters/contract.py)声明模型需要的输入，将模型输出翻译成游戏指令。可参考已有的两个适配器的实现。
- **接入大模型**　提供 [MCP 适配器](harness/adapters/mcp.py)。配合[RAG](tools/guide_rag/README.md)，为大模型提供手把手攻略教学！

---

欢迎[提交问题](https://github.com/ArkStrongholdRL/ArkHarness/issues)或贡献代码。

ArkHarness 采用 [GPL-3.0-only](LICENSE) 许可证。
