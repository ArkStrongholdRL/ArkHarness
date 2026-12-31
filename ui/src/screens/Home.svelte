<script>
  import { Tabs } from 'bits-ui'
  import hero from '../../../docs/images/hero.webp'
  import { bridge } from '../bridge.js'
  import Icon from '../components/Icon.svelte'
  import Timeline from '../components/Timeline.svelte'
  import Devices from './Devices.svelte'
  import Play from './Play.svelte'
  import Update from '../components/Update.svelte'
  import Settings from './Settings.svelte'

  let { info, pick = $bindable(), tab = $bindable(), run, saved, lines, update, checkUpdate, defer, devices, search, use, start, migrate, importing } = $props()

  let folder = $state('')
  let problem = $state('')

  async function submit(event) {
    event.preventDefault()
    if (importing) return
    problem = ''
    try {
      await migrate(folder.trim().replace(/^"|"$/g, ''))
    } catch (error) {
      problem = String(error)
    }
  }

  const windows = $derived(info.system === 'windows')
  const pages = $derived([['play', '对局', 'play'], ['device', '设备', 'link'], ['settings', '设置', 'settings']])
  const place = $derived(info.connections.find((c) => c.key === pick.via).name + (['win32', 'macos'].includes(pick.via) ? '' : `  ·  ${pick.address || '未填写地址'}`))
  const guide = $derived(!pick.multi ? '打开《明日方舟》，停在「卫戍协议 → 个人模拟」入口。'
    : pick.room === 'manual' ? '请先进入联合模拟房间。' : '请停在卫戍协议入口。')
</script>

<div class="home">
  <section class="stage">
    <div class="art">
      <img src={hero} alt="ArkHarness" draggable="false" />
      {#if update.release && !update.deferred && tab !== 'settings' && !run.running}
        <Update release={update.release} {defer} />
      {/if}
    </div>
    <div class="log">
      <h2>运行日志
        {#if run.error}<b class="bad">{run.status}</b>{:else}<b>{run.status}</b>{/if}
      </h2>
      {#if run.error}
        <p class="notice" role="alert">{run.error}<button class="link" onclick={() => bridge.open('logs')}>打开日志</button></p>
      {/if}
      {#if lines.length}<div class="lines"><Timeline {lines} /></div>{:else if !run.error}<p class="note">{guide}</p>{/if}
      {#if info.canImport && !run.running}
        <details>
          <summary>从旧版导入设置和存档</summary>
          <form onsubmit={submit}>
            <label class="text">
              <span class="caption">关闭旧版，粘贴你信任的旧版 ArkHarness.exe 所在目录</span>
              <input bind:value={folder} placeholder="例如 D:&#92;ArkHarness" disabled={importing} />
            </label>
            <p class="note">每个模型目录只检查最近一局，复制未结束的存档。旧文件保留。</p>
            <button class="solid" disabled={importing || !folder.trim()}>{importing ? '正在导入…' : '导入设置和存档'}</button>
            {#if problem}<p role="alert">{problem}</p>{/if}
          </form>
        </details>
      {/if}
    </div>
  </section>

  <aside inert={importing}>
    <Tabs.Root class="tabs" bind:value={tab}>
      <Tabs.List class="tab-list">
        {#each pages as [key, name, icon]}<Tabs.Trigger class="tab" value={key}><Icon name={icon} size={15} />{name}</Tabs.Trigger>{/each}
      </Tabs.List>
      <Tabs.Content class="tab-page" value="play"><Play {info} bind:pick {start} /></Tabs.Content>
      <Tabs.Content class="tab-page" value="device"><Devices {info} bind:pick {devices} {search} {use} /></Tabs.Content>
      <Tabs.Content class="tab-page" value="settings"><Settings {info} bind:pick {update} {checkUpdate} /></Tabs.Content>
    </Tabs.Root>

    <footer>
      <div class="target">
        <button class="place" title="更换设备" onclick={() => (tab = 'device')}>{place}</button>
        {#if windows}<button class="link" disabled={run.running} title="只截图识别，不操作游戏" onclick={() => start('--observe')}>观战</button>{/if}
        <button class="link" onclick={() => (run.probing ? bridge.stop() : start('--probe'))}>{run.probing ? '取消检查' : '检查连接'}</button>
      </div>
      <div class="actions">
        <button class={['solid', { primary: !saved }]} disabled={run.running} onclick={() => start('--new')}><Icon name="play" size={15} />开始新局</button>
        {#if saved}<button class="solid primary" disabled={run.running} onclick={() => start('--resume')}><Icon name="resume" size={16} />继续对局</button>{/if}
      </div>
    </footer>
  </aside>
</div>

<style>
  .home { height: 100%; display: grid; grid-template-columns: minmax(0, 1fr) 380px; }
  .stage { min-height: 0; display: flex; flex-direction: column; }
  .art { position: relative; height: 50%; flex: none; }
  img { display: block; width: 100%; height: 100%; object-fit: cover; }
  summary { cursor: pointer; color: var(--jade); }
  form { display: grid; gap: 8px; margin-top: 8px; }
  form .solid { justify-self: start; height: 32px; }
  form [role="alert"] { color: var(--danger); overflow-wrap: anywhere; }
  .log { overflow-y: auto; flex: 1; min-height: 0; display: flex; flex-direction: column; gap: 10px; padding: 18px var(--pad); }
  h2 { display: flex; align-items: center; gap: 12px; }
  h2 b { padding: 1px 8px; font-size: 12px; font-weight: 400; color: var(--jade); background: var(--jade-dim); }
  h2 .bad { color: var(--danger); background: var(--danger-dim); }
  .lines { flex: 1; min-height: 0; }
  .notice { display: flex; justify-content: space-between; gap: 16px; padding: 9px 12px; overflow-wrap: anywhere; user-select: text; background: var(--danger-dim); }
  .notice .link { flex: none; }
  aside { min-height: 0; display: flex; flex-direction: column; background: var(--panel); border-left: 1px solid var(--line); }
  aside :global(.tabs) { flex: 1; min-height: 0; display: flex; flex-direction: column; }
  aside :global(.tab-list) { flex: none; display: flex; }
  aside :global(.tab) { flex: 1; height: 46px; font-size: 14px; font-weight: 600; color: var(--muted); border-bottom: 2px solid var(--line); }
  aside :global(.tab[data-state='active']) { color: var(--jade); border-color: var(--jade); }
  aside :global(.tab-page) { flex: 1; min-height: 0; overflow-y: auto; padding: 18px 22px; display: flex; flex-direction: column; gap: 14px; }
  aside :global(.tab-page > *) { flex-shrink: 0; }
  aside :global(.tab-page[hidden]) { display: none; }
  footer { flex: none; padding: 14px 22px 20px; border-top: 1px solid var(--line); }
  .target { display: flex; gap: 14px; margin-bottom: 12px; }
  .place { flex: 1; min-width: 0; display: block; padding: 0; overflow: hidden; text-align: left; text-overflow: ellipsis; white-space: nowrap; color: var(--muted); }
  .place:hover { color: var(--ink); }
  .actions { display: flex; gap: 8px; }
  .actions button { flex: 1; }
</style>
