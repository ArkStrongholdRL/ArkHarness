<script>
  import Choice from '../components/Choice.svelte'
  import Icon from '../components/Icon.svelte'
  import Select from '../components/Select.svelte'
  import Toggle from '../components/Toggle.svelte'

  let { info, pick = $bindable(), start, ensureModel } = $props()
  let copied = $state('')

  const MODES = [{ key: 'solo', name: '个人模拟' }, { key: 'multi', name: '联合模拟' }]
  const ROOMS = [{ key: 'manual', name: '手动进房' }, { key: 'create', name: '创建同盟' }, { key: 'join', name: '加入同盟' }]
  const HINTS = {
    '自动路由': '优先 V23 和铃兰。叙拉古被禁时切换至 AlphaArk。请先清空自选编队。',
    'AlphaArk 多指挥官': '自动选择时优先复奏，不可选时尝试其他指挥官。',
    'Siracusa V23': '铃兰 · 叙拉古。自动施放「御守之力」。请先清空自选编队。',
    Solo20: '按主盟约切换权重。自选编队会带赤刃明霄陈和莫菲丝，请先清空。',
    MCP: '由外部 Agent 决策，接入前不会操作游戏'
  }

  const windows = $derived(info.system === 'windows')
  const profile = $derived(info.profiles.find((p) => p.name === pick.model))
  const bonds = $derived(profile.commanders.find((c) => c.key === pick.commander)?.bonds ?? [])
  const models = $derived(info.profiles.map(({ name }) => {
    const component = info.components?.find((item) => item.name === name)
    return { key: name, name: component && !component.ready ? name + ' · 待下载' : name }
  }))
  const allLevels = $derived(!!profile.routes || pick.model === 'MCP')
  const levels = Array.from({ length: 20 }, (_, i) => ({ key: String(i + 1), name: `规程等级 ${i + 1}` }))
  const regulations = $derived([{ key: '', name: '沿用游戏选择' }, { key: 'highest', name: '当前最高难度' }, ...(allLevels ? levels : levels.slice(-1))])
  const commanders = $derived(profile.commanders.filter((c) => c.bonds.some((b) => b.key === pick.bond)))

  function selectModel(name) {
    ensureModel(name)
    if (!allLevels && !['20', 'highest'].includes(pick.regulation)) pick.regulation = ''
    pick.commander = ''
    pick.bond = info.profiles.find((p) => p.name === name)?.routes?.[0]?.key ?? ''
  }

  async function copyPrompt() {
    copied = await navigator.clipboard.writeText(info.prompt).then(() => '已复制，发给 Agent 后开始对局', () => '请手动复制')
  }
</script>

<div class="model">
  <Select label="决策模型" choices={models} bind:value={pick.model} onchange={selectModel} />
  {#if info.components?.some((item) => item.name === pick.model && !item.ready)}
    <button class="link" onclick={() => ensureModel(pick.model)}>下载所选模型</button>
  {/if}
  {#if HINTS[pick.model]}<p class="note">{HINTS[pick.model]}</p>{/if}
</div>
{#if pick.model === 'MCP'}
  <button class="solid wide" onclick={copyPrompt}><Icon name="MCP" size={16} />复制 Agent 提示词</button>
  {#if copied}<p class="note" role="status">{copied}</p>{/if}
  {#if copied === '请手动复制'}<textarea readonly value={info.prompt} aria-label="Agent 提示词"></textarea>{/if}
{/if}

{#if windows}
  <Choice label="模拟模式" choices={MODES} bind:value={() => (pick.multi ? 'multi' : 'solo'), (mode) => (pick.multi = mode === 'multi')} />
  {#if pick.multi}
    <Choice label="进入房间" choices={ROOMS} bind:value={pick.room} />
    {#if pick.room === 'join'}
      <label class="text"><span class="caption">同盟密钥（不会保存）</span>
        <input type="password" autocomplete="off" bind:value={pick.alliance} /></label>
    {:else}
      <Toggle label="搜寻队友" bind:checked={pick.search} />
    {/if}
  {/if}
{/if}

{#if !pick.multi}
  <div class="model">
    <Select label="新局难度" choices={regulations} bind:value={pick.regulation} />
    <p class="note">{allLevels ? '仅可选择游戏内已解锁的规程。' : '当前模型仅支持规程 20。其他等级可用 Solo20 或 MCP。'}</p>
  </div>
{/if}

{#if profile.routes}
  <div class="pair">
    <Select label="主盟约" choices={profile.routes} bind:value={pick.bond} onchange={() => (pick.commander = '')} />
    <Select label="指挥官" choices={commanders} bind:value={pick.commander} />
  </div>
{:else if pick.model === '自动路由'}
  <Select label="AlphaArk 备选指挥官" choices={profile.commanders} bind:value={pick.commander} />
{:else}
  <div class="pair">
    <Select label="指挥官" choices={profile.commanders} bind:value={pick.commander} onchange={() => (pick.bond = '')} />
    <Select label="主盟约" choices={[{ key: '', name: '自动' }, ...bonds.filter((b) => b.key)]} bind:value={pick.bond} />
  </div>
{/if}

{#if windows}
  <Toggle label="连续开局" hint="打完自动开始下一局" bind:checked={pick.loop} />
  <div class="attach">
    <Select label="接管已经开始的对局" choices={[{ key: '', name: '自动识别地图' }, ...info.maps.map((m) => ({ key: m, name: `地图 ${m}` }))]} bind:value={pick.stage} />
    <button class="solid" onclick={() => start('--attach')}>接管</button>
  </div>
{/if}

<style>
  .model { display: grid; gap: 6px; }
  .pair { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .attach { display: grid; grid-template-columns: 1fr auto; gap: 8px; align-items: end; }
  .attach .solid { height: 40px; }
  textarea { width: 100%; height: 70px; resize: none; user-select: text; color: var(--ink); background: var(--field); border: 1px solid var(--line); }
</style>
