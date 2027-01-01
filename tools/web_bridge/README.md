# 网页卫与真机的本地桥接

开发原型。网页卫页面负责展示局面和收集玩家操作，ArkHarness 通过现有 MCP 会话控制一个已登录的真实客户端。真实客户端占用同盟席位。没有修改网页卫服务器或 ArkHarness 的 Pipeline。

## 本地联调

1. 在源码环境安装项目已有的 hud 可选依赖（使用 aiohttp），运行 `python -m tools.web_bridge --origin http://localhost:3000`。把来源换成自己信任的本地网页卫页面的 `location.origin`。只监听 127.0.0.1，默认端口 18761。
2. 在启动器选 MCP 和所需模式。网页玩家独占本次会话，请勿同时连接其他 Agent。桥接工具在仓库子工作树里运行时，可以通过 `--session E:/ArkHarness/config/agent-session.json` 指向实际启动器。不要分享会话文件和临时连接码。
3. 在网页卫独立开发入口中选用下方一种接法。启动器开始或接管后再主动读取。首次读取会解除启动器的 Agent 等待，真实游戏可能立刻开始操作。

## 网页卫 0.4.2

在本地网页卫开发服的独立页面里加载以下模块，使用站点自带的 store 和 gameActions。不要同时加载正常联网入口 main.js。桥接服务只向启动时指定的来源开放模块。页面需要允许访问本机 HTTP 和 WebSocket。

```js
import {net} from '/js/net.js'
import {store} from '/js/store.js'
import {actions} from '/js/ui/gameActions.js'
import {attachHarness} from 'http://127.0.0.1:18761/stronghold.mjs'

const panel = document.body.appendChild(document.createElement('section'))
const bridge = await attachHarness({
  net, store, token: prompt('本机连接码'),
  onFrame(frame) {
    panel.textContent = frame.error || frame.status || ('R' + frame.round + ' ' + frame.screen)
    for (const item of frame.legalActions ?? []) {
      const button = panel.appendChild(document.createElement('button'))
      button.textContent = JSON.stringify(item.command)
      button.onclick = () => bridge.choose(frame, item)
    }
  },
  onError(error) { panel.textContent = error.message },
})
await bridge.read()
```

已有界面的购买、选卡等仍调用 `actions.buy(slot)`、`actions.choice(idx)`。模块接管该页面的 net.request，决策被接收后自动等待下一帧。出错时手动调用 bridge.read() 重读，不重发。bridge.close() 后刷新页面才能恢复原联网入口。

准备、奖励、选卡、盟约组和指挥官阶段会同步 store.match.public 和 private。只展示真机存在的本方信息，未同步队友场地、战斗动画和结算。自选阵容使用上面的合法组合按钮。

## 仅使用底层客户端

```js
import { connectHarness } from 'http://127.0.0.1:18761/client.mjs'
const client = await connectHarness(prompt('本机连接码'))
const frame = await client.view()
// 将 frame.state 和 frame.legalActions 交给界面。仅在用户点击时执行以下函数。
async function choose(item) {
  await frame.act(item.action)
  return client.view()
}
```

每次 view 返回一份快照，操作回调绑定对应 revision。网页卫可把局内操作传给该帧的 request，例如玩家点击购买后调用 `frame.request('g.buy', {slot})`。不要同时向原游戏站发送同一操作。slot 是引擎槽号，uid 来自最新 state.self。只接收一步，accepted 仅代表决策已接收。下一帧才更新界面。等待时可能返回 starting、waiting 或 idle，继续读取即可。ended 或断线时停止提交。重新连接后读取新帧，禁止重发旧操作。

## 接口范围

- 沿用 ark-play-core 的 view / act 请求和动作字段。响应保留 Harness 的 state、screen、round、legalActions，未实现网页卫原生 m.public、m.private 推送和战斗回放。
- 商店、盟约组、指挥官、公共选卡和奖励直接使用 legalActions 中的 action。单人盟约组使用 bondGroup，setupRevision 可省略或为 0。自选阵容按名字组合选择，仍使用 select 扩展。选择 end 交给 Harness 自动布阵，ready 保留现有布阵。
- move 到棋盘时省略 dir 按网页卫默认朝右。equip 和 destroy 只接受可见装备栏物品。真机已穿戴装备只公开物品 ID，无法按网页卫 replaceUid 替换。可用 `frame.request('g.equip', {itemUid, targetUid, replaceSlot: 1})` 指定第二格。槽位从 0 开始，同名重复装备不能指定替换。
- 桥接未提供画卷、卸装、主动技能及技能选项、带 choiceId 的个人选择、插件选项、取消就绪、跳过指挥官和网页房间操作。简报确认由 Harness 处理。网页卫服务端支持的动作不一定能由真机执行。
- 仅在 manualLayout 为真时开放手动布局。没有自动就绪或断线代打。多人局倒计时继续运行，请先用离线记录验证页面。
