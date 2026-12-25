<script>
  import Icon from '../components/Icon.svelte'
  import Select from '../components/Select.svelte'

  let { info, pick = $bindable(), run, saved, start, open } = $props()
  let confirming = $state(false)

  const profile = $derived(info.profiles.find((p) => p.name === pick.model))
  const bonds = $derived(profile.commanders.find((c) => c.key === pick.commander)?.bonds ?? [])

  function fresh() {
    if (saved && !confirming) return (confirming = true)
    confirming = false
    start('--new')
  }
</script>

<section>
  {#if run.error}
    <div class="notice" role="alert">
      <p><b>{run.status}</b>{run.error}</p>
      <button class="link" onclick={() => open('logs')}><Icon name="folder" size={15} />打开日志</button>
    </div>
  {:else if confirming}
    <div class="notice" role="alert">
      <p><b>还有一局没打完</b>开始新局后，就不能再继续它了。</p>
      <button class="link" onclick={() => (confirming = false)}>取消</button>
    </div>
  {:else}
    <p class="hint">打开《明日方舟》，停在「卫戍协议 → 个人模拟」入口。</p>
  {/if}

  <div class="dock">
    <Select label="决策" choices={info.profiles.map((p) => ({ key: p.name, name: p.name }))} bind:value={pick.model}
      onchange={() => (pick.commander = pick.bond = '')} />
    <Select label="指挥官" choices={profile.commanders} bind:value={pick.commander} onchange={() => (pick.bond = '')} />
    <Select label="主盟约" choices={[{ key: '', name: '自动' }, ...bonds]} bind:value={pick.bond} />
    <div class="actions">
      {#if saved && !confirming}
        <button class="solid" onclick={fresh}>开始新局</button>
        <button class="solid primary" onclick={() => start('--resume')}><Icon name="resume" />继续对局</button>
      {:else}
        <button class="solid primary" onclick={fresh}><Icon name="play" />{confirming ? '仍要开始新局' : '开始新局'}</button>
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
  .actions { display: flex; gap: 8px; margin-left: 16px; }
  .actions .primary { min-width: 160px; }
</style>
