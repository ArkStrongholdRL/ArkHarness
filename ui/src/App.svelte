<script>
  import { onMount, untrack } from 'svelte'
  import { bridge } from './bridge.js'
  import hero from '../../docs/images/hero.webp'
  import Notice from './components/Notice.svelte'
  import ProblemReport from './components/ProblemReport.svelte'
  import Home from './screens/Home.svelte'
  import Progress from './components/Progress.svelte'
  import Match from './screens/Match.svelte'

  let report = $state(null)
  let notice = $state(null)
  let reading = $state(false)
  let info = $state(null)
  let failure = $state('')
  let pick = $state({ model: '', commander: '', bond: '' })
  let run = $state({ running: false, probing: false, stopping: false, status: '就绪', error: null })
  let watching = $state(false)
  let facts = $state({})
  let decision = $state(null)
  let forecast = $state(null)
  let latency = $state(null)
  let lines = $state.raw([])
  let saved = $state(false)
  let tab = $state('play')
  let devices = $state(null)
  let progress = $state(null)
  let busy = $state(false)
  let componentError = $state('')
  const update = $state({ release: null, checking: false, message: '', deferred: false, beta: false })

  async function checkUpdate(token = null, beta = null) {
    if (update.checking) return
    if (beta !== null) {
      update.beta = beta
      update.release = null
    }
    update.checking = true
    update.message = ''
    try {
      update.release = await bridge.checkUpdate(token, beta)
      update.deferred = false
      if (!update.release) update.message = '已经是最新版本'
    } catch (error) {
      update.message = '检查失败：' + error
    } finally {
      update.checking = false
    }
  }

  const playing = $derived(run.running && !run.probing)

  const on = {
    progress(event) { progress = event },
    state({ kind, ...next }) {
      run = next
      if (!next.running) {
        refresh().catch(() => {})
        refreshHints()
      }
    },
    report(event) {
      if (event.name) report = event
      on.line({ time: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
        tag: event.name ? 'accent' : 'error',
        text: event.name ? '已生成问题包 logs/reports/' + event.name : '问题包生成失败：' + event.error })
    },
    facts({ kind, ...next }) {
      if (next.round !== undefined && next.round !== facts.round) forecast = null
      facts = { ...facts, ...next }
    },
    line({ kind, ...next }) { lines = [...lines, next].slice(-450) },
    decision(next) { decision = next },
    forecast(next) { forecast = next },
    latency(next) { latency = next },
  }

  // Only the answer to the latest question counts: the model may change while one is on its way.
  function savedModel(data) {
    const routes = data.profiles.find((p) => p.name === pick.model)?.routes
    return routes?.find((r) => r.key === pick.bond)?.model ?? pick.model
  }

  let asked = 0
  async function refresh() {
    const id = ++asked
    const answer = await bridge.saved(savedModel(info), !!pick.multi)
    if (id === asked) saved = answer
    return answer
  }

  $effect(() => {
    if (!info || !pick.model) return
    pick.multi
    pick.bond
    untrack(() => {
      saved = false
      refresh().catch(() => {})
    })
  })

  async function search() {
    devices = null
    devices = await bridge.devices().catch((error) => {
      run = { ...run, status: '搜索设备失败', error: String(error) }
      return []
    })
    use()
  }

  // Take a device that was found. Without one, take the only candidate of this connection, or keep the last address.
  function use(device) {
    const found = devices?.filter((d) => d.via.includes(pick.via)) ?? []
    device ??= found.find((d) => d.key === (pick.via === 'win32' ? pick.window : pick.address)) ?? (found.length === 1 ? found[0] : null)
    if (device) Object.assign(pick, device.settings)
    else if (pick.via === 'win32') pick.window = ''
  }

  function required(name) {
    return (info.components ?? []).filter((item) => item.name === name ||
      (name === '自动路由' && pick.route.includes(item.key)))
  }

  // What fits the current choices. A condition this version does not know never fits.
  function hints(at) {
    const choices = { ...pick, multi: !!pick.multi, system: info.system }
    return info.hints.filter((h) => h.at === at && Object.entries(h.when).every(([key, values]) => values.includes(choices[key])))
  }

  async function refreshHints() {
    if (!info || run.running) return
    const newest = await bridge.hints().catch(() => null)
    if (!newest || !info) return
    info.hints = newest.hints
    notice = newest.notice
    reading = !!notice && (reading || !notice.seen)
  }

  function closeNotice() {
    reading = false
    bridge.see(notice.id).catch(() => {})
  }

  async function manage(action, key = '') {
    if (busy || run.running) return
    busy = true
    progress = { message: action === 'refresh' ? '正在检查模型更新…' : action === 'remove' ? '正在删除模型…' : '正在准备下载…' }
    componentError = ''
    try {
      info.components = await bridge.components(action, key)
      if (action === 'refresh') {
        const pending = info.components.filter((item) => item.update)
        run = { ...run, status: pending.length ? '有可更新的模型' : '已安装的模型均为最新版本', error: null }
      }
      return true
    } catch (error) {
      componentError = String(error)
      return false
    } finally {
      busy = false
      progress = null
    }
  }

  async function ensureModel(name) {
    for (const item of required(name)) {
      if (!item.ready && !await manage('install', item.key)) return false
    }
    return true
  }

  async function start(flag) {
    if (busy) return
    if (!['--probe', '--observe'].includes(flag)) {
      // The page stays editable during a download. Never start with something other than what was asked for.
      const asked = JSON.stringify(pick)
      if (!await ensureModel(pick.model)) return
      if (JSON.stringify(pick) !== asked) return (run = { ...run, status: '下载完成，选项已改，请重新开始', error: null })
    }
    if (pick.via !== 'macos') {
      const missing = pick.via === 'win32' ? !pick.window && '请先选择游戏窗口。没有找到时，打开游戏后点「搜索」。'
        : !pick.address.trim() && '请先选择设备，或手动填写设备地址。'
      if (missing) {
        tab = 'device'
        return (run = { ...run, status: '还不能开始', error: missing })
      }
      try {
        if (pick.via === 'win32' && !info.admin) return await bridge.elevate(flag, { ...pick })
      } catch (error) {
        return (run = { ...run, status: '无法启动', error: String(error) })
      }
    }
    if (flag !== '--probe') [facts, decision, forecast, latency, lines] = [{}, null, null, null, []]
    const selection = { ...pick }
    watching = flag === '--observe'
    if (flag !== '--probe') pick.alliance = ''
    if (flag === '--attach') pick.stage = ''
    return bridge.start(flag, selection).catch((error) => (run = { ...run, status: '无法启动', error: String(error) }))
  }

  // Tells the shell whether this version works. An error makes it close and undo a new version,
  // so Home confirms only once it is on screen.
  let confirmed = false
  function ready(error) {
    if (confirmed && !error) return
    bridge.ready(error)
    confirmed = !error
  }

  function broken(error) {
    console.error(error)
    info = null
    failure = '页面出错：' + (error?.message ?? error)
    if (!run.running) ready(failure) // Never end a match for it.
  }

  async function initialize() {
    failure = ''
    progress = null
    try {
      const loaded = await bridge.init()
      pick = loaded.selected
      saved = await bridge.saved(savedModel(loaded), !!pick.multi)
      progress = null
      info = loaded
      update.beta = loaded.beta
      if (loaded.rolledBack) run = { ...run, status: `v${loaded.rolledBack} 打不开，已退回` }
      search().then(() => {
        // Nothing was saved yet: start on a connection that has something to play on.
        if (pick.address || ['win32', 'macos'].includes(pick.via) || !devices.length || devices.some((d) => d.via.includes(pick.via))) return
        pick.via = devices[0].via.at(-1)
        use()
      })
      refreshHints()
      await checkUpdate()
    } catch (error) {
      failure = String(error)
      ready(failure)
    }
  }

  onMount(() => {
    const timer = setInterval(refreshHints, 30 * 60 * 1000) // The program can stay open for days.
    return () => clearInterval(timer)
  })

  onMount(async () => {
    try {
      await bridge.listen((event) => on[event.kind]?.(event))
      await initialize()
    } catch (error) {
      failure = String(error)
      ready(failure)
    }
  })
</script>

{#if failure || !info}
  <div class="splash">
    <img src={hero} alt="ArkHarness" draggable="false" />
    {#if failure}
      <p class="opening" role="alert"><b>启动失败</b>{failure} <button class="link" onclick={initialize}>重试</button></p>
    {:else if progress}
      <div class="opening"><Progress {progress} /></div>
    {:else}
      <p class="opening" role="status">正在准备（第一次会久一点）</p>
    {/if}
  </div>
{:else}
  <svelte:boundary onerror={broken}>
  <main>
    {#if playing}
      <Match {watching} {run} {facts} {decision} {forecast} {latency} {lines} stop={() => bridge.stop()} />
    {:else}
      <Home {ready} {info} bind:pick bind:tab {run} {saved} {lines} {update} {checkUpdate}
        defer={() => (update.deferred = true)} {devices} {search} {use} {start} {manage} {required} {hints} {notice} readNotice={() => (reading = true)} {busy} {progress} {componentError} />
    {/if}
  </main>
  </svelte:boundary>
  {#if report && !run.running}<ProblemReport {report} dismiss={() => (report = null)} />
  {:else if reading && !run.running}<Notice {notice} dismiss={closeNotice} />{/if}
{/if}

<style>
  main { height: 100%; display: flex; flex-direction: column; }
  main > :global(.home) { flex: 1; min-height: 0; }
  /* Whole, so that its title is not cut. */
  img { display: block; width: 100%; min-height: 0; object-fit: contain; mask-image: linear-gradient(transparent, #000 12%, #000 82%, transparent); }
  .splash { position: relative; height: 100%; display: flex; flex-direction: column; justify-content: center; }
  .opening { flex: none; margin: 14px 5.5% 0; color: var(--muted); user-select: text; white-space: pre-wrap; }
  .opening b { display: block; margin-bottom: 6px; font-size: 17px; color: var(--danger); }
</style>
