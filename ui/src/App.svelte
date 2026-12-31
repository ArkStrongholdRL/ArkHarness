<script>
  import { onMount, untrack } from 'svelte'
  import { bridge } from './bridge.js'
  import hero from '../../docs/images/hero.webp'
  import Home from './screens/Home.svelte'
  import Match from './screens/Match.svelte'

  let info = $state(null)
  let failure = $state('')
  let pick = $state({ model: '', commander: '', bond: '' })
  let run = $state({ running: false, probing: false, stopping: false, status: '就绪', error: null })
  let watching = $state(false)
  let facts = $state({})
  let decision = $state(null)
  let forecast = $state(null)
  let lines = $state.raw([])
  let saved = $state(false)
  let tab = $state('play')
  let devices = $state(null)
  let importing = $state(false)
  const update = $state({ release: null, checking: false, message: '', deferred: false })

  async function checkUpdate(token = null) {
    if (update.checking) return
    update.checking = true
    update.message = ''
    try {
      update.release = await bridge.checkUpdate(token)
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
    state({ kind, ...next }) {
      run = next
      if (next.running && info) info.canImport = false
      if (!next.running) refresh().catch(() => {})
    },
    facts({ kind, ...next }) {
      if (next.round !== undefined && next.round !== facts.round) forecast = null
      facts = { ...facts, ...next }
    },
    line({ kind, ...next }) { lines = [...lines, next].slice(-450) },
    decision(next) { decision = next },
    forecast(next) { forecast = next },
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

  async function migrate(folder) {
    importing = true
    try {
      const { count, skipped } = await bridge.migrate(folder)
      info.canImport = false
      const loaded = await bridge.init()
      pick = loaded.selected
      info = loaded
      run = { ...run, status: '已导入设置和 ' + count + ' 份存档', error: null }
      if (skipped) run.status += '，跳过 ' + skipped + ' 份不匹配的存档'
      await search()
    } catch (error) {
      if (info.canImport) throw error
      run = { ...run, status: '已导入，请重启启动器', error: String(error) }
    } finally {
      importing = false
    }
  }

  async function start(flag) {
    if (importing) return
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
    if (flag !== '--probe') [facts, decision, forecast, lines] = [{}, null, null, []]
    const selection = { ...pick }
    watching = flag === '--observe'
    if (flag !== '--probe') pick.alliance = ''
    if (flag === '--attach') pick.stage = ''
    return bridge.start(flag, selection).catch((error) => (run = { ...run, status: '无法启动', error: String(error) }))
  }

  onMount(async () => {
    try {
      // Listen first, and show the buttons last: a match started earlier would run without a way to stop it.
      await bridge.listen((event) => on[event.kind]?.(event))
      const loaded = await bridge.init()
      pick = loaded.selected
      saved = await bridge.saved(savedModel(loaded), !!pick.multi)
      info = loaded
      bridge.ready()
      search().then(() => {
        // Nothing was saved yet: start on a connection that has something to play on.
        if (pick.address || ['win32', 'macos'].includes(pick.via) || !devices.length || devices.some((d) => d.via.includes(pick.via))) return
        pick.via = devices[0].via.at(-1)
        use()
      })
      await checkUpdate()
    } catch (error) {
      failure = String(error)
      bridge.ready(failure)
    }
  })
</script>

{#if failure || !info}
  <img src={hero} alt="ArkHarness" draggable="false" />
  {#if failure}
    <p class="opening" role="alert"><b>启动失败</b>{failure}</p>
  {:else}
    <p class="opening" role="status">正在准备。第一次打开时，系统要检查程序文件，需要多等一会儿。</p>
  {/if}
{:else}
  <main>
    {#if playing}
      <Match {watching} {run} {facts} {decision} {forecast} {lines} stop={() => bridge.stop()} />
    {:else}
      <Home {info} bind:pick bind:tab {run} {saved} {lines} {update} {checkUpdate}
        defer={() => (update.deferred = true)} {devices} {search} {use} {start} {migrate} {importing} />
    {/if}
  </main>
{/if}

<style>
  main { height: 100%; display: flex; flex-direction: column; }
  main > :global(.home) { flex: 1; min-height: 0; }
  img { display: block; width: 100%; height: calc(100% - 90px); object-fit: cover; object-position: 50% 30%; }
  .opening { position: absolute; inset: auto var(--pad) var(--pad); color: var(--muted); user-select: text; white-space: pre-wrap; }
  .opening b { display: block; margin-bottom: 6px; font-size: 17px; color: var(--danger); }
</style>
