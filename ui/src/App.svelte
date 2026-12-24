<script>
  import { onMount, tick } from 'svelte'
  import heroCompact from '../../assets/public/hero-compact.png'
  import hero from '../../docs/images/hero.webp'
  import Icon from './Icon.svelte'
  import Options from './Options.svelte'

  const api = window.pywebview.api
  const FACTS = [['round', '回合'], ['funds', '资金'], ['band', '指挥官'], ['bond', '主盟约']]
  const TABS = [['game', '对局', 'play'], ['device', '设备', 'link'], ['prefs', '设置', 'settings']]
  const LATER = 'Mac 暂不支持'

  let info = $state(null)
  let page = $state('game')
  let model = $state('')
  let commander = $state('')
  let bond = $state('')
  let token = $state('')
  let mode = $state('个人模拟')
  let loop = $state('仅一局')
  let transport = $state('Mac 客户端')
  let run = $state({ running: false, probing: false, stopping: false, status: '就绪', failed: false, saved: false, facts: {} })
  let lines = $state([])
  let ask = $state(false)
  let consoleBox = $state()
  let seen = 0

  const profile = $derived(info?.profiles.find((p) => p.name === model))
  const bonds = $derived(profile?.commanders.find((c) => c.key === commander)?.bonds ?? [])
  const compact = $derived(run.running && !run.probing)

  async function poll() {
    try {
      const next = await api.poll(seen, model)
      seen = next.seq
      run = next
      if (next.lines.length) {
        const follow = consoleBox.scrollHeight - consoleBox.scrollTop - consoleBox.clientHeight < 40
        lines = [...lines, ...next.lines].slice(-450)
        await tick()
        if (follow) consoleBox.scrollTop = consoleBox.scrollHeight
      }
    } finally {
      setTimeout(poll, 200)
    }
  }

  async function start(flag, confirmed = false) {
    ask = false
    ask = (await api.start(flag, { model, commander, bond }, confirmed)) === 'confirm'
  }

  onMount(async () => {
    info = await api.init()
    ;({ model, commander, bond } = info.selected)
    token = info.token
    await tick()
    poll()
    api.ready()
  })
</script>

{#if info}
  <div class="app">
    <main>
      <div class="banner" class:compact><img src={compact ? heroCompact : hero} alt="ArkHarness" draggable="false" /></div>
      <div class="body">
        <header>
          <i><Icon name="log" /></i>
          <h2>运行日志</h2>
          <span class="status" class:failed={run.failed}>{run.status}</span>
        </header>
        <section class="board">
          {#each FACTS as [key, title]}
            <div><span>{title}</span><b class:empty={run.facts[key] == null}>{run.facts[key] ?? '—'}</b></div>
          {/each}
          <p><span>敌情</span><em class:empty={run.facts.enemies == null}>{run.facts.enemies ?? '—'}</em></p>
        </section>
        <hr />
        <div class="console" bind:this={consoleBox}>
          {#each lines as line}
            {#if line.tag === 'round'}
              <p class="round">── {line.text} ──</p>
            {:else}
              <p class={line.tag}><time>{line.time}</time><span>{line.text}</span></p>
            {/if}
          {/each}
        </div>
      </div>
    </main>

    <aside>
      <nav>
        {#each TABS as [key, title, symbol]}
          <button class:on={page === key} onclick={() => (page = key)}><Icon name={symbol} />{title}</button>
        {/each}
      </nav>

      <div class="page">
        {#if page === 'game'}
          <Options title={info.profiles.some((p) => p.name === 'AlphaArk') ? '决策方式（推荐 AlphaArk）' : '决策方式'} tiles
            choices={[...info.profiles, { name: 'MCP', unavailable: LATER }]} bind:value={model} disabled={run.running}
            onchange={() => (commander = bond = '')} />
          <Options title="模拟模式" choices={[{ name: '个人模拟' }, { name: '联合模拟', unavailable: LATER }]}
            bind:value={mode} disabled={run.running} />
          <div class="opening">
            <label><h3>指挥官</h3>
              <select bind:value={commander} onchange={() => (bond = '')} disabled={run.running}>
                {#each profile?.commanders ?? [] as c}<option value={c.key}>{c.name}</option>{/each}
              </select>
            </label>
            <label><h3>主盟约</h3>
              <select bind:value={bond} disabled={run.running}>
                <option value="">自动</option>
                {#each bonds as b}<option value={b.key}>{b.name}</option>{/each}
              </select>
            </label>
          </div>
          <Options title="运行次数" choices={[{ name: '仅一局' }, { name: '连续开局', unavailable: LATER }]}
            bind:value={loop} disabled={run.running} />
        {:else if page === 'device'}
          <Options title="连接方式" choices={[{ name: 'Mac 客户端' }]} bind:value={transport} disabled={run.running} />
          <p class="hint">打开《明日方舟》，停在「卫戍协议 → 个人模拟」入口。</p>
          <p class="note">使用 16:9 窗口，运行时请勿最小化、切换桌面或调整大小。</p>
          <p class="note">首次使用需要「屏幕录制」和「辅助功能」权限。缺少时会自动打开系统设置，允许 ArkHarness 后退出并重新打开启动器。</p>
        {:else}
          <div class="heading"><h3>更新</h3><small>当前 {info.version}</small></div>
          <div class="field">
            <span>GitHub Token（可选，CNB 不可用时避免限流）</span>
            <button class="text" onclick={() => api.open_token_page()}><Icon name="external" />生成 Token</button>
          </div>
          <input type="text" spellcheck="false" bind:value={token} />
          <button class="outline" onclick={() => api.check_update(true, token)}><Icon name="refresh" />检查更新</button>
          <div class="heading"><h3>日志</h3><small>logs/</small></div>
          <button class="outline" onclick={() => api.open_logs()}><Icon name="folder" />打开日志目录</button>
        {/if}
      </div>

      <div class="connection">
        <div><b>{model}  /  {transport}</b><span>明日方舟</span></div>
        <button class="text" disabled={run.running} onclick={() => start('--probe')}><Icon name="signal" />检查连接</button>
      </div>
      <div class="actions">
        {#if run.running}
          <button class="stop" onclick={() => api.stop()}>
            <Icon name="stop" />{run.probing ? '取消检查' : run.stopping ? '强制停止' : '停止'}
          </button>
        {:else}
          <button class:primary={!run.saved} onclick={() => start('--new')}><Icon name="play" />开始新局</button>
          {#if run.saved}
            <button class="primary wide" onclick={() => start('--resume')}><Icon name="resume" />继续对局</button>
          {/if}
        {/if}
      </div>
    </aside>
  </div>

  {#if ask}
    <div class="mask">
      <div class="dialog" role="alertdialog" aria-modal="true">
        <p>当前模型有未结束的对局存档，确定要开始新局吗？</p>
        <div class="actions">
          <button onclick={() => (ask = false)}>取消</button>
          <button class="primary" onclick={() => start('--new', true)}>开始新局</button>
        </div>
      </div>
    </div>
  {/if}
{/if}

<style>
  .app { height: 100%; display: flex; }
  main { flex: 1; min-width: 0; display: flex; flex-direction: column; }
  .banner { flex: none; max-height: 40vh; overflow: hidden; }
  .banner img { display: block; width: 100%; max-height: 40vh; object-fit: cover; object-position: 50% 49%; }
  .body { flex: 1; min-height: 0; display: flex; flex-direction: column; padding: 22px 26px; }
  header { display: flex; align-items: center; }
  header i { display: flex; margin-right: 8px; color: var(--jade); }
  .status { margin-left: 12px; padding: 2px 8px; font-size: 12px; color: var(--jade); background: #16342f; }
  .status.failed { color: var(--danger); background: #482d2e; }
  .board { display: grid; grid-template-columns: repeat(4, 1fr); margin-top: 14px; padding: 10px 14px; background: var(--card); }
  .board span { display: block; font-size: 12px; color: var(--muted); }
  .board b { font-size: 15px; }
  .board p { grid-column: 1 / -1; display: flex; gap: 10px; margin: 8px 0 0; }
  .board p span { flex: none; line-height: 19px; }
  .board em { font-style: normal; }
  .empty { color: var(--faint); }
  hr { width: 100%; margin: 14px 0; border: 0; border-top: 1px solid var(--line); }
  .console { flex: 1; min-height: 0; overflow-y: auto; user-select: text; cursor: text; }
  .console p { display: flex; margin: 0; padding: 5px 0; }
  .console span { flex: 1; min-width: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
  .console .round { padding-top: 14px; font-weight: 700; color: var(--jade); }
  time { flex: 0 0 84px; color: #8798a6; font-family: ui-monospace, Menlo, Consolas, monospace; }
  .accent { color: var(--jade); }
  .error { color: var(--danger); }

  aside { flex: 0 0 426px; display: flex; flex-direction: column; padding: 24px 26px; background: var(--card); border-left: 1px solid var(--line); }
  nav { display: flex; }
  nav button {
    flex: 1; display: flex; align-items: center; justify-content: center; gap: 5px; padding: 9px 0;
    font-size: 15px; font-weight: 700; color: var(--muted); background: none; border-bottom: 2px solid var(--line);
  }
  nav button:hover { background: #334451; }
  nav button.on { color: var(--jade); border-color: var(--jade); }
  .page { flex: 1; min-height: 0; overflow-y: auto; margin-top: 24px; }
  .opening { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-bottom: 14px; }
  select {
    display: block; width: 100%; margin-top: 6px; padding: 7px 28px 7px 11px; appearance: none;
    background: var(--field) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='8' fill='none' stroke='%23a8b7c6' stroke-width='1.8'%3E%3Cpath d='m1 1 5 5 5-5'/%3E%3C/svg%3E") no-repeat right 11px center;
    border: 1px solid var(--line); border-radius: 7px;
  }
  select:hover:enabled, select:focus-visible, input:focus { border-color: var(--outline); outline: none; }
  select:disabled { color: #788894; background-color: var(--card); }
  input { width: 100%; padding: 7px 10px; background: var(--field); border: 1px solid var(--line); user-select: text; }
  .hint { margin: 0 0 8px; color: var(--jade); }
  .note { margin: 0 0 8px; color: var(--muted); }
  .heading, .field { display: flex; justify-content: space-between; align-items: center; }
  .heading small { font-size: 12px; color: var(--faint); }
  .field { margin: 6px 0 4px; color: var(--muted); }
  .text { display: flex; align-items: center; gap: 4px; padding: 0 2px; color: var(--jade); background: none; }
  .text:hover:enabled { color: var(--jade-hover); }
  .text:disabled { color: #788894; }
  .outline {
    width: 100%; display: flex; align-items: center; justify-content: center; gap: 6px; margin: 10px 0 20px; padding: 8px;
    font-size: 14px; background: none; border: 1px solid var(--line);
  }
  .outline:hover { background: var(--field); border-color: var(--outline); }
  .connection { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 18px; padding-top: 14px; border-top: 1px solid var(--line); }
  .connection b { display: block; font-size: 14px; white-space: pre; }
  .connection span { color: var(--muted); }
  .actions { display: flex; gap: 9px; }
  .actions button {
    flex: 2; display: flex; align-items: center; justify-content: center; gap: 6px; padding: 10px 8px;
    font-size: 15px; font-weight: 700; background: var(--raised);
  }
  .actions button:hover { background: #334451; }
  .actions .wide { flex: 3; }
  .actions .primary { color: var(--bg); background: var(--jade); }
  .actions .primary:hover { background: var(--jade-hover); }
  .actions .stop { color: var(--danger); background: #482d2e; }
  .mask { position: fixed; inset: 0; display: grid; place-items: center; background: #000a; }
  .dialog { width: 360px; padding: 20px; background: var(--card); border: 1px solid var(--line); }
  .dialog p { margin: 0 0 16px; font-size: 14px; }
</style>
