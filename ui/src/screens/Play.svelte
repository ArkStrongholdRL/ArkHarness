<script module>
  // Outlives the page, which is replaced while a match runs.
  const remembered = {}
</script>

<script>
  import { bridge } from '../bridge.js'
  import Choice from '../components/Choice.svelte'
  import Icon from '../components/Icon.svelte'
  import RouteOrder from '../components/RouteOrder.svelte'
  import Select from '../components/Select.svelte'
  import Toggle from '../components/Toggle.svelte'

  let { info, pick = $bindable(), start, busy, required } = $props()
  let copied = $state('')

  const AUTO = '自动路由'
  const MCP = 'MCP'
  const WEB = '网页卫'
  const MODES = [{ key: 'solo', name: '个人模拟' }, { key: 'multi', name: '联合模拟' }]
  const ROOMS = [{ key: 'manual', name: '手动进房' }, { key: 'create', name: '创建同盟' }, { key: 'join', name: '加入同盟' }]

  const windows = $derived(info.system === 'windows')
  const profile = $derived(info.profiles.find((p) => p.name === pick.model))
  const automatic = $derived(pick.model === AUTO)
  const way = $derived(automatic ? 'auto' : pick.model === MCP ? 'mcp' : pick.model === WEB ? 'web' : 'manual')
  const models = $derived(info.profiles.filter((p) => ![AUTO, MCP, WEB].includes(p.name)).map(({ name }) => {
    const pending = required(name).filter((item) => !item.ready)
    return { key: name, name: name + (pending.length ? ` · ${status(pending[0])}` : '') }
  }))
  const has = (name) => info.profiles.some((p) => p.name === name)
  const ways = $derived([has(AUTO) && { key: 'auto', name: AUTO }, models.length && { key: 'manual', name: '手动选择' },
    has(MCP) && { key: 'mcp', name: MCP }, has(WEB) && { key: 'web', name: WEB }].filter(Boolean))
  const routes = $derived(pick.route.map((key) => {
    const item = info.components?.find((c) => c.key === key)
    const { name, limit, levels: [low, high] } = info.routes.find((r) => r.key === key)
    return { key, name, limit: pick.multi ? limit : `${limit} · 规程 ${low < high ? `${low}–` : ''}${high}`, note: item && !item.ready ? status(item) : '' }
  }))
  // Bond first, then the commanders that can play it.
  const unique = (rows) => [...new Map(rows.map((row) => [row.key, row])).values()]
  const bonds = $derived(profile.routes ?? [{ key: '', name: '自动' }, ...unique(profile.commanders.flatMap((c) => c.bonds)).filter((b) => b.key)])
  const commanders = $derived(profile.commanders.filter((c) => !pick.bond || c.bonds.some((b) => b.key === pick.bond)))
  const only = (rows) => { const named = rows.filter((row) => row.key); return named.length === 1 ? named[0].name : '' }

  // The lowest regulation that can be played. All of them reach the last one.
  const lowest = $derived(automatic ? Math.min(...info.routes.map((r) => r.levels[0])) : profile.levels[0])
  const levels = Array.from({ length: 20 }, (_, i) => ({ key: String(i + 1), name: `规程 ${i + 1}` }))
  // Match after match at the highest level unlocked so far climbs them one by one.
  const regulations = $derived([{ key: '', name: '沿用游戏选择' }, { key: 'highest', name: pick.loop ? '逐级解锁' : '当前最高' }, ...levels])
  // Every level stays on the list. A model that plays only the last one says so instead.
  const limited = $derived(!pick.multi && lowest > 1 && (pick.regulation === 'highest' || (pick.regulation && +pick.regulation < lowest)))

  const status = (item) => (item.installed ? '需更新' : '待下载')

  // Each way keeps its own choices, so looking at another one loses nothing.
  function selectWay(next) {
    if (next === way) return
    const { model, commander, bond } = pick
    remembered[way] = { model, commander, bond }
    if (remembered[next]) Object.assign(pick, remembered[next])
    else {
      pick.model = { auto: AUTO, mcp: MCP, web: WEB }[next] ?? models[0].key
      selectModel(pick.model)
    }
  }

  function selectModel(name) {
    pick.commander = ''
    pick.bond = info.profiles.find((p) => p.name === name)?.routes?.[0]?.key ?? ''
  }

  function selectBond() {
    if (!commanders.some((c) => c.key === pick.commander)) pick.commander = commanders[0]?.key ?? ''
  }

  async function copyPrompt() {
    copied = await navigator.clipboard.writeText(info.prompt).then(() => '已复制，发给 Agent 后开始对局', () => '请手动复制')
  }
</script>

{#snippet choice(label, choices, value, change)}
  {#if only(choices)}
    <div class="field"><span class="caption">{label}</span><span class="fixed">{only(choices)}</span></div>
  {:else}
    <Select {label} {choices} bind:value={() => value, change} />
  {/if}
{/snippet}

{#if windows}
  <Choice label="模拟模式" choices={MODES} bind:value={() => (pick.multi ? 'multi' : 'solo'), (mode) => (pick.multi = mode === 'multi')} />
  {#if pick.multi}
    <Choice label="进入房间" choices={ROOMS} bind:value={pick.room} />
    {#if pick.room === 'join'}
      <label class="field"><span class="caption">同盟密钥</span>
        <input type="password" autocomplete="off" placeholder="不会保存" bind:value={pick.alliance} /></label>
    {:else}
      <Toggle label="搜寻队友" bind:checked={pick.search} />
    {/if}
  {/if}
{/if}
{#if ways.length > 1}
  <Choice label="决策方式" choices={ways} bind:value={() => way, selectWay} />
{/if}

{#if automatic}
  <RouteOrder {routes} bind:order={pick.route} />
{:else}
  {#if way === 'manual'}
    <Select label="决策模型" choices={models} bind:value={pick.model} onchange={selectModel} />
  {:else if way === 'web'}
    <button class="solid wide" onclick={() => bridge.open('web')}><Icon name="external" size={16} />打开网页卫</button>
  {:else}
    <button class="solid wide" onclick={copyPrompt}><Icon name="MCP" size={16} />复制 Agent 提示词</button>
    {#if copied}<p class="note" role="status">{copied}</p>{/if}
    {#if copied === '请手动复制'}<textarea readonly value={info.prompt} aria-label="Agent 提示词"></textarea>{/if}
  {/if}
  {@render choice('主盟约', bonds, pick.bond, (key) => { pick.bond = key; selectBond() })}
  {@render choice('指挥官', commanders, pick.commander, (key) => (pick.commander = key))}
{/if}

{#if windows || !pick.multi}
  <div class="next">
    {#if !pick.multi}<Select label="新局难度" choices={regulations} bind:value={pick.regulation} />{/if}
    {#if windows}<Toggle label="连续开局" bind:checked={pick.loop} />{/if}
  </div>
  {#if limited}
    <p class="note">{automatic ? '已装的模型' : '这个模型'}只打规程 {lowest}{#if lowest < 20}–20{/if}{#if has(AUTO) && !automatic}<button class="link" onclick={() => selectWay('auto')}>改用自动路由</button>{/if}</p>
  {/if}
{/if}

{#if windows}
  <details>
    <summary>接管进行中的对局</summary>
    <div class="attach">
      <Select label="地图" choices={[{ key: '', name: '自动识别' }, ...info.maps.map((m) => ({ key: m, name: m }))]} bind:value={pick.stage} />
      <button class="solid" disabled={busy} onclick={() => start('--attach')}>接管</button>
    </div>
  </details>
{/if}

<style>
  .next { display: flex; align-items: center; gap: 16px; }
  .next > :global(.field) { flex: 1; }
  .note .link { margin-left: 10px; }
  .fixed { padding-left: 13px; height: 38px; line-height: 38px; font-weight: 600; }
  input { width: 100%; height: 38px; padding: 0 12px; background: var(--field); border: 1px solid var(--line); }
  .attach { display: grid; grid-template-columns: 1fr auto; gap: 8px; align-items: end; }
  .attach .solid { height: 38px; }
  textarea { width: 100%; height: 70px; resize: none; user-select: text; color: var(--ink); background: var(--field); border: 1px solid var(--line); }
</style>
