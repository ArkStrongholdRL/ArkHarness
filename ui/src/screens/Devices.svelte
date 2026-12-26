<script>
  import Choice from '../components/Choice.svelte'
  import Icon from '../components/Icon.svelte'
  import Select from '../components/Select.svelte'

  let { info, pick = $bindable(), devices, search, use } = $props()

  const INPUTS = [{ key: 'seize', name: '前台（推荐）' }, { key: 'anchored_touch', name: '后台触控' }, { key: 'window_pos', name: '后台（实验）' }]
  const HINTS = {
    win32: '直接控制《明日方舟》PC 客户端，需要管理员权限。请用 16:9 窗口，运行时不要最小化。',
    macos: '直接控制 Mac 上的《明日方舟》，需要「屏幕录制」和「辅助功能」权限。请用 16:9 窗口，运行时不要最小化或切换桌面。',
    avd: 'Google 安卓模拟器，通过共享内存截图，用 MaaTouch 点击。请用横屏 1280 × 720。',
    mumu: 'MuMu 模拟器，用它自带的方式截图。请用 16:9 横屏。',
    adb: '其他模拟器或手机，通过 ADB 连接。请用 16:9 横屏。',
    modavd: 'ModAVD 模拟器，用它自带的方式截图和点击。请用 16:9 横屏。',
    seize: '会接管鼠标，运行时请勿移动，按 F12 可强制停止。',
    anchored_touch: '不移动鼠标和窗口，被遮挡时可能短暂置顶。',
    window_pos: '不占用鼠标，点击时游戏窗口会短暂移动。',
  }

  const found = $derived(devices?.filter((d) => d.via.includes(pick.via)) ?? [])
  const current = $derived(found.find((d) => d.key === (pick.via === 'win32' ? pick.window : pick.address))?.key ?? '')
  let opened = $state(false)
  // An address that no search result has was typed in, so it stays in view.
  const typed = $derived(devices !== null && !current && (!found.length || !!pick.address))

  // Each connection keeps its own address while the page is open.
  const addresses = {}
  let last = pick.via
  function change(via) {
    addresses[last] = pick.address
    last = via
    pick.address = addresses[via] ?? ''
    opened = false
    use()
  }
</script>

<Select label="连接方式" choices={info.connections} bind:value={pick.via} onchange={change} />
<p class="note">{HINTS[pick.via]}</p>

{#if pick.via !== 'macos'}
<div class="found">
  <Select label={pick.via === 'win32' ? '游戏窗口' : '设备'} choices={found}
    placeholder={devices === null ? '正在搜索…' : found.length ? '请选择' : pick.via === 'win32' ? '没有找到，请先打开游戏' : '没有找到，请在下面填写'}
    bind:value={() => current, (key) => use(found.find((d) => d.key === key))} />
  <button class="solid" disabled={devices === null} onclick={() => search()}><Icon name="refresh" size={15} />搜索</button>
</div>
{/if}

{#if pick.via === 'win32'}
  <Choice label="输入方式" choices={INPUTS} bind:value={pick.input} />
  <p class="note">{HINTS[pick.input]}</p>
{:else if pick.via !== 'macos'}
  {#if !typed}<button class="link" onclick={() => (opened = !opened)}>{opened ? '收起' : '手动填写'}</button>{/if}
  {#if typed && pick.address}<p class="note" role="status">没有搜到 {pick.address}，它可能还没启动。地址已保留，要换设备请重新选择。</p>{/if}
  {#if opened || typed}
    <label class="text"><span class="caption">设备地址或序列号</span><input spellcheck="false" placeholder="127.0.0.1:16384" bind:value={pick.address} oninput={() => (opened = true)} /></label>
    <label class="text"><span class="caption">ADB 程序的位置</span><input spellcheck="false" bind:value={pick.adb} /></label>
    {#if pick.via === 'mumu'}
      <label class="text"><span class="caption">MuMu 安装目录</span><input spellcheck="false" bind:value={pick.mumu} /></label>
    {:else if pick.via === 'modavd'}
      <label class="text"><span class="caption">ModAVD 目录（里面有 extras 文件夹）</span><input spellcheck="false" bind:value={pick.modavd} /></label>
    {/if}
  {/if}
{/if}

<style>
  .found { display: grid; grid-template-columns: 1fr auto; gap: 8px; align-items: end; }
  .found .solid { height: 40px; padding: 0 14px; }
  .link { align-self: flex-start; }
</style>
