<script>
  import Icon from '../components/Icon.svelte'
  import Select from '../components/Select.svelte'

  let { info, pick = $bindable(), run, saved, refresh, devices, search, start, open } = $props()
  let confirming = $state(false)
  let checking = $state(false)

  $effect(() => {
    pick.model
    confirming = false
  })

  const profile = $derived(info.profiles.find((p) => p.name === pick.model))
  const bonds = $derived(profile.commanders.find((c) => c.key === pick.commander)?.bonds ?? [])

  const windows = $derived(info.system === 'windows')
  const client = $derived(devices?.find((d) => d.key === pick.device)?.window)
  const places = $derived(
    devices === null ? [{ key: '', name: '正在搜索…' }]
    : devices.length ? devices : [{ key: '', name: '没有找到' }])

  // Look again right before starting: a new match gives up the saved one.
  async function fresh(event) {
    if (event.detail > 1) return // The second half of a double click must not answer the question it raised.
    if (!confirming) {
      const model = pick.model
      checking = true
      try {
        const unfinished = await refresh()
        if (model !== pick.model) return
        if (unfinished) return (confirming = true)
      } catch {
        return (confirming = true)
      } finally {
        checking = false
      }
    }
    confirming = false
    start('--new')
  }
</script>

<section>
  {#if confirming}
    <div class="notice" role="alert">
      <p><b>{saved ? '还有一局没打完' : '没能确认有没有存档'}</b>开始新局后，就不能再继续{saved ? '它' : '之前的对局'}了。</p>
      <button class="link" onclick={() => (confirming = false)}>取消</button>
    </div>
  {:else if run.error}
    <div class="notice" role="alert">
      <p><b>{run.status}</b>{run.error}</p>
      <button class="link" onclick={() => open('logs')}><Icon name="folder" size={15} />打开日志</button>
    </div>
  {:else}
    <p class="hint">
      打开《明日方舟》，停在「卫戍协议 → 个人模拟」入口。
      {#if client && !info.admin}开始时会请求管理员权限，并重新打开本程序。{/if}
      {#if client && info.admin && pick.input === 'seize'}运行时会接管鼠标，按 F12 可强制停止。{/if}
      {#if windows && devices}<button class="link" onclick={search}>重新搜索设备</button>{/if}
    </p>
  {/if}

  <div class="dock" class:windows>
    <Select label="决策" choices={info.profiles.map((p) => ({ key: p.name, name: p.name }))} bind:value={pick.model}
      onchange={() => (pick.commander = pick.bond = '')} />
    {#if windows}<Select label="设备" choices={places} bind:value={pick.device} />{/if}
    <Select label="指挥官" choices={profile.commanders} bind:value={pick.commander} onchange={() => (pick.bond = '')} />
    <Select label="主盟约" choices={[{ key: '', name: '自动' }, ...bonds]} bind:value={pick.bond} />
    <div class="actions">
      {#if saved}
        <button class="solid" onclick={fresh} disabled={checking}>{confirming ? '仍要开始新局' : '开始新局'}</button>
        <button class="solid primary" onclick={() => start('--resume')}><Icon name="resume" />继续对局</button>
      {:else}
        <button class="solid primary" onclick={fresh} disabled={checking}><Icon name="play" />{confirming ? '仍要开始新局' : '开始新局'}</button>
      {/if}
    </div>
  </div>
</section>

<style>
  section { position: absolute; inset: auto 0 0; padding: 0 var(--pad) var(--pad); }
  .hint { margin-bottom: 18px; color: var(--muted); }
  .notice { display: flex; justify-content: space-between; gap: 20px; margin-bottom: 18px; padding: 10px 14px; background: var(--danger-dim); }
  .notice b { margin-right: 12px; color: var(--danger); }
  .notice p { min-width: 0; overflow-wrap: anywhere; user-select: text; }
  .notice button { flex: none; }
  .dock { display: grid; grid-template-columns: 130px 1fr 1fr auto; gap: 16px; align-items: end; }
  .dock.windows { grid-template-columns: 90px 1.5fr 1fr 1fr auto; }
  .actions { display: flex; gap: 8px; margin-left: 16px; }
  .actions .primary { min-width: 160px; }
</style>
