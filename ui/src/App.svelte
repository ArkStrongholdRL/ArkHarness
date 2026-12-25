<script>
  import { onMount, untrack } from 'svelte'
  import { bridge } from './bridge.js'
  import Art from './components/Art.svelte'
  import Icon from './components/Icon.svelte'
  import Match from './screens/Match.svelte'
  import Prepare from './screens/Prepare.svelte'
  import Settings from './screens/Settings.svelte'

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
  let settings = $state(false)
  let update = $state(null)
  let devices = $state(null)

  const playing = $derived(run.running && !run.probing)

  const on = {
    state({ kind, ...next }) {
      run = next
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
  let asked = 0
  async function refresh() {
    const id = ++asked
    const answer = await bridge.saved(pick.model)
    if (id === asked) saved = answer
    return answer
  }

  $effect(() => {
    if (!info || !pick.model) return
    untrack(() => {
      saved = false
      refresh().catch(() => {})
    })
  })

  async function search() {
    devices = null
    const { found, selected } = await bridge.devices().catch((error) => {
      run = { ...run, status: '搜索设备失败', error: String(error) }
      return { found: [], selected: '' }
    })
    devices = found
    if (!found.some((d) => d.key === pick.device)) pick.device = selected
  }

  async function start(flag) {
    const device = devices?.find((d) => d.key === pick.device) ?? null
    try {
      if (device?.window && !info.admin) return await bridge.elevate()
    } catch (error) {
      return (run = { ...run, status: '无法启动', error: String(error) })
    }
    if (flag !== '--probe') [facts, decision, forecast, lines] = [{}, null, null, []]
    const selection = { ...pick, device }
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
      saved = await bridge.saved(pick.model)
      info = loaded
      bridge.ready()
      if (info.system === 'windows') search()
      update = await bridge.checkUpdate().catch(() => null)
    } catch (error) {
      failure = String(error)
      bridge.ready(failure)
    }
  })
</script>

{#if failure}
  <Art />
  <p class="opening" role="alert"><b>启动失败</b>{failure}</p>
{:else if !info}
  <Art />
  <p class="opening" role="status">正在准备。第一次打开时，系统要检查程序文件，需要多等一会儿。</p>
{:else}
  <main>
    {#if playing}
      <Match {watching} {run} {facts} {decision} {forecast} {lines} stop={() => bridge.stop()} />
    {:else}
      <Art />
      <Prepare {info} bind:pick {run} {saved} {refresh} {devices} {search} {start} open={bridge.open} />
      <div class="corner">
        {#if info.system === 'windows'}
          <button disabled={run.probing} title="只截图识别，不操作游戏" onclick={() => start('--observe')}>观战</button>
        {/if}
        <button onclick={() => (run.probing ? bridge.stop() : start('--probe'))}>
          <Icon name="signal" size={16} />{run.probing ? '取消检查' : '检查连接'}
        </button>
        {#if run.status !== '就绪' && !run.error}<span role="status">{run.status}</span>{/if}
        {#if update}<button class="update" onclick={() => bridge.open('release')}>{update.staged ? '重启后更新至' : '新版本'} {update.latest}</button>{/if}
        <button aria-label="设置" title="设置" onclick={() => (settings = true)}><Icon name="settings" /></button>
      </div>
    {/if}
    {#if settings}<Settings {info} bind:pick close={() => (settings = false)} open={bridge.open} />{/if}
  </main>
{/if}

<style>
  main { position: relative; height: 100%; display: flex; flex-direction: column; }
  .corner { position: absolute; top: 16px; right: 16px; display: flex; align-items: center; background: #0b1118d9; }
  .corner button { height: 38px; padding: 0 13px; }
  .corner button:hover { background: var(--raised); }
  .corner .update { color: var(--jade); }
  .corner span { padding-right: 13px; color: var(--jade); }
  .opening { position: absolute; inset: auto var(--pad) var(--pad); color: var(--muted); user-select: text; white-space: pre-wrap; }
  .opening b { display: block; margin-bottom: 6px; font-size: 17px; color: var(--danger); }
</style>
