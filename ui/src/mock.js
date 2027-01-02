// Recorded-looking data for designing in a browser. ?view=match|error|resume|opening|broken|rollback picks a starting point, ?start=1200 takes that many ms to open.
import { hints } from '../../assets/hints.json'

const query = new URLSearchParams(location.search)
const view = query.get('view') ?? ''
const windows = query.get('system') === 'windows'
const CONNECTIONS = (windows
  ? [['win32', 'PC 客户端'], ['mumu', 'MuMu 模拟器'], ['avd', '安卓官方模拟器（AVD）'], ['modavd', 'ModAVD'], ['adb', '其他模拟器（ADB）']]
  : [['macos', 'Mac 客户端'], ['avd', '安卓官方模拟器（AVD）']]).map(([key, name]) => ({ key, name }))
const listeners = new Set()
const send = (event) => listeners.forEach((f) => f(event))
const time = () => new Date().toLocaleTimeString('zh-CN', { hour12: false })
const line = (text, tag = '') => send({ kind: 'line', time: time(), text, tag })
let seen
let timer, step = 0, saved = view === 'resume' || view === 'error'

const SCRIPT = [
  () => { send({ kind: 'facts', round: 6, funds: 18, band: '复奏', bond: '乌萨斯', enemies: '源石虫 ×12、重装防御者 ×3' }); line('第 6 回合', 'round') },
  () => { decide(.58, [['买入 早露（3 费）', .71, 1], ['刷新商店', .18], ['升级商店', .06]]); line('购买 早露 · 资金 18 → 15'); send({ kind: 'facts', funds: 15 }) },
  () => { decide(.59, [['刷新商店', .52, 1], ['买入 古米（2 费）', .37], ['结束准备', .08]]); line('刷新商店 · 资金 15 → 14'); send({ kind: 'facts', funds: 14 }) },
  () => { decide(.61, [['结束准备', .83, 1], ['冻结商店', .11], ['刷新商店', .04]]); line('部署 早露 至 (2, 4)，朝右') },
  () => { send({ kind: 'forecast', loss: .4, hp: 26 }); send({ kind: 'latency', ms: 312, level: 'warn' }); line('开始战斗') },
  () => { send({ kind: 'facts', round: 7, funds: 22, enemies: '高阶术师 ×4、无人机 ×6' }); line('第 7 回合', 'round') },
  () => { line('场上合成 · 古米 · 位置 (3, 2)'); decide(.64, [['买入 凛冬（4 费）', .62, 1], ['升级商店', .21], ['刷新商店', .13]]) },
  () => { line('购买 凛冬 · 资金 22 → 18 · 触发合成'); send({ kind: 'facts', funds: 18 }) },
  () => { decide(.66, [['升级商店', .55, 1], ['结束准备', .3], ['刷新商店', .12]]) },
]
// AlphaArk reports only its choice. ?view=match&options shows a model that reports the alternatives too.
const full = new URLSearchParams(location.search).has('options')
const bonds = [['乌萨斯', 5, 2, 14], ['突袭', 3, 1, 6], ['灵巧', 2, 1, 0], ['奇迹', 1, 0, 0]].map(([name, count, tier, layers]) => ({ name, count, tier, layers }))
const decide = (winProb, rows) =>
  send({ kind: 'decision', hp: 26, level: 4, bonds, winProb: full ? winProb : null,
         options: rows.slice(0, full ? 3 : 1).map(([label, prob, chosen]) => ({ label, prob, chosen: !!chosen })) })
const state = (rest) => send({ kind: 'state', running: false, probing: false, stopping: false, status: '就绪', error: null, ...rest })

function play() {
  state({ running: true, status: '对局中' })
  if (view === 'match') { SCRIPT.forEach((f) => f()); step = SCRIPT.length }
  timer = setInterval(() => SCRIPT[step++ % SCRIPT.length](), 1500)
}

const profile = {
  levels: [20, 20],
  name: 'AlphaArk 多指挥官',
  commanders: [
    { key: '', name: '自动', bonds: [] },
    { key: 'band_bonus', name: '复奏', bonds: [{ key: 'ursusShip', name: '乌萨斯' }, { key: 'yanShip', name: '炎' }] },
    { key: 'band_gain', name: '铃兰', bonds: [{ key: 'siracusaShip', name: '叙拉古' }] },
  ],
}

const components = [['alpha', 'AlphaArk 多指挥官', 96], ['alpha040', 'AlphaArk v0.4.0', 41], ['siracusa', 'Siracusa V23', 58], ['solo20', 'Solo20', 34]]
  .map(([key, name, size]) => ({ key, name, size: size * 1048576, version: '1a2b3c4d', installed: key === 'solo20', ready: key === 'solo20', update: key === 'solo20' }))

export default {
  async components(action, key) {
    for (let percent = 0; action === 'install' && percent <= 100; percent += 20) {
      send({ kind: 'progress', message: `正在下载 ${components.find((c) => c.key === key).name}`, percent })
      await new Promise((done) => setTimeout(done, 300))
    }
    if (key) Object.assign(components.find((c) => c.key === key), { installed: action === 'install', ready: action === 'install', update: false })
    return components.map((c) => ({ ...c }))
  },
  async init() {
    if (view === 'opening') await new Promise(() => {})
    if (query.has('start')) await new Promise((done) => setTimeout(done, +query.get('start') || 1200))
    if (view === 'broken') throw '找不到程序文件，请重新解压完整的安装包。'
    const profiles = [profile, { name: 'Siracusa V23', levels: [20, 20], commanders: profile.commanders.filter((c) => c.key !== 'band_bonus') },
                      { name: '自动路由', levels: [1, 20], commanders: [{ key: '', name: '自动', bonds: [] }] }, { ...profile, name: 'AlphaArk v0.4.0' }]
    profiles.push({ ...profile, name: 'Solo20', levels: [1, 20], routes: profile.commanders[1].bonds })
    if (windows) profiles.push(...['MCP', '网页卫'].map((name) => ({ ...profile, name, levels: [1, 20] })))
    const routes = [['siracusa', 'Siracusa V23', '叙拉古', 20], ['alpha', 'AlphaArk 多指挥官', '全盟约', 20], ['solo20', 'Solo20', '7 盟约', 1], ['alpha040', 'AlphaArk v0.4.0', '全盟约', 20]]
      .slice(0, query.has('lite') ? 3 : 4).map(([key, name, limit, low]) => ({ key, name, limit, levels: [low, 20] }))
    return { version: 'v0.5.0', hints: hints.map((h) => ({ when: {}, ...h })), system: windows ? 'windows' : 'macos', admin: false, token: '', beta: false, rolledBack: view === 'rollback' ? '0.5.1' : null, profiles, routes, components: query.has('lite') ? components.map((c) => ({ ...c })) : null, maps: ["M02", "M05"], prompt: '连接本机 MCP……', connections: CONNECTIONS,
             selected: { route: routes.map((r) => r.key), model: profile.name, commander: 'band_bonus', bond: 'ursusShip', regulation: '', input: 'seize', stage: '', record: false, overlay: false, loop: false, multi: query.has('multi'), room: 'join', search: false, alliance: '',
                         via: query.get('via') ?? (windows ? 'mumu' : 'macos'), window: '', address: '127.0.0.1:16384', adb: '', mumu: '', modavd: '' } }
  },
  listen(f) {
    listeners.add(f)
    if (view === 'match') play()
    if (view === 'error') {
      line('正在继续对局  ·  ' + profile.name, 'accent')
      line('STOP: 商店读数与账本不一致：第 3 格', 'error')
      send({ kind: 'report', name: 'ArkHarness-report-20261231-204835.zip' })
      state({ status: '对局停下了', error: '商店读数与账本不一致：第 3 格' })
    }
  },
  async ready() {},
  async devices() {
    if (query.has('none')) return []
    return [
      { key: '1:2', name: '明日方舟', via: ['win32'], settings: { window: '1:2' } },
      { key: '127.0.0.1:16384', name: 'MuMu  ·  127.0.0.1:16384', via: ['mumu', 'adb'], settings: { address: '127.0.0.1:16384', adb: 'D:\\MuMu\\nx_main\\adb.exe', mumu: 'D:\\MuMu' } },
      { key: 'emulator-5554', name: 'Pixel  ·  emulator-5554', via: ['avd', 'adb', 'modavd'], settings: { address: 'emulator-5554', adb: 'D:\\sdk\\adb.exe', modavd: 'D:\\ModAVD' } },
    ]
  },
  async elevate() { throw '没有获得管理员权限，无法控制 PC 客户端。' },
  async saved() { return saved },
  async hints() {
    if (!query.has('notice')) return null
    const notice = { title: '游戏更新', text: '今天的游戏更新后识别可能出错，请等新版。\n\n已经开始的对局建议手动打完。', id: 'a' }
    return { hints: [{ at: 'start', text: '游戏刚更新，请等新版', when: {}, important: true }, ...hints], notice: { ...notice, seen: seen === notice.id } }
  },
  async see(id) { seen = id },
  async start(flag, selection) {
    if (flag !== '--probe' && selection.model === '网页卫') {
      state({ running: true, status: '对局中' })
      const room = (wait, status, code = 'KQWD', key = 'n3Xq0bV7tYc2mLr8sZ1aGw') => setTimeout(() => send({ kind: 'room', status, code, key }), wait)
      room(800, 'open')
      room(8000, 'paired')
      return setTimeout(play, 8500)
    }
    if (flag === '--observe') return state({ running: true, status: '观战中' })
    if (flag !== '--probe') return play()
    state({ running: true, probing: true, status: '正在检查连接' })
    setTimeout(() => { line('连接成功  ·  当前界面 entrance', 'accent'); state({ status: '连接成功  ·  当前界面 entrance' }) }, 1200)
  },
  async stop() {
    clearInterval(timer)
    saved = true
    state({ running: true, stopping: true, status: '正在停止' })
    setTimeout(() => state({ status: '已停止' }), 900)
  },
  async checkUpdate(token, beta) {
    if (beta) return { latest: 'v0.6.0b1', url: '#', staged: true, restart: true }
    // A patch version is a hot update. ?full shows a version that needs the whole package.
    if (windows && !query.has('full')) return { latest: 'v0.5.1', url: '#', staged: true, restart: true }
    return { latest: 'v0.6.0', url: '#', download: '#', package: windows ? 'windows-x64-full' : 'macos-arm64' }
  },
  async open() {},
  async restart() {},
}
