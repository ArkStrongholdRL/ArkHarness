<script>
  import { bridge } from '../bridge.js'
  import Icon from '../components/Icon.svelte'
  import Select from '../components/Select.svelte'

  const INPUTS = [{ key: 'seize', name: '前台（推荐）' }, { key: 'anchored_touch', name: '后台触控' }, { key: 'window_pos', name: '后台（实验）' }]
  const HINTS = {
    seize: '会接管鼠标，运行时请勿移动，按 F12 可强制停止。',
    anchored_touch: '不移动鼠标和窗口，被遮挡时可能短暂置顶。',
    window_pos: '不占用鼠标，点击时游戏窗口会短暂移动。',
  }
  let { info, pick = $bindable(), close, open } = $props()
  let token = $state(info.token)
  let result = $state('')
  let release = $state(null)

  async function check() {
    result = '正在检查…'
    release = null
    try {
      release = await bridge.checkUpdate(token)
      result = release ? `有新版本 ${release.latest}` : '已经是最新版本'
    } catch (error) {
      result = `检查失败：${error}`
    }
  }
</script>

<svelte:window onkeydown={(e) => e.key === 'Escape' && close()} />
<button class="shade" aria-label="关闭设置" onclick={close}></button>
<aside role="dialog" aria-modal="true" aria-label="设置">
  <header><h2>设置</h2><button aria-label="关闭" onclick={close}><Icon name="close" /></button></header>

  <section>
    <h3>更新</h3>
    <p>当前版本 {info.version}</p>
    <button class="solid" onclick={check}><Icon name="refresh" size={16} />检查更新</button>
    {#if result}
      <p class="result" role="status">{result}
        {#if release}<button class="link" onclick={() => open('release')}>打开下载页</button>{/if}
      </p>
    {/if}
    <label for="token">GitHub Token（可选，CNB 连不上时避免限流）</label>
    <input id="token" type="password" autocomplete="off" spellcheck="false" bind:value={token} />
    <button class="link" onclick={() => open('token')}>去 GitHub 生成</button>
  </section>

  {#if info.system === 'macos'}
    <section>
      <h3>权限</h3>
      <p>需要「屏幕录制」和「辅助功能」。缺少时会自动打开系统设置，允许 ArkHarness 后请重新打开本程序。</p>
      <p>游戏请用 16:9 窗口，运行时不要最小化、切换桌面或改变大小。</p>
    </section>
  {/if}

  {#if info.system === 'windows'}
    <section>
      <label><input type="checkbox" bind:checked={pick.overlay} /> 显示识别叠层</label>
      <label><input type="checkbox" bind:checked={pick.record} /> 观战采集（保存回放和标注样本）</label>
      <h3>PC 客户端</h3>
      <Select label="输入方式" choices={INPUTS} bind:value={pick.input} />
      <p class="result">{HINTS[pick.input]}</p>
      <p>游戏请用 16:9 窗口，运行时不要最小化或改变大小。</p>
    </section>
  {/if}

  <section>
    <h3>日志</h3>
    <button class="solid" onclick={() => open('logs')}><Icon name="folder" size={16} />打开日志目录</button>
  </section>
</aside>

<style>
  .shade { position: absolute; inset: 0; z-index: 2; background: #05090dbf; }
  aside { position: absolute; inset: 0 0 0 auto; z-index: 3; width: 380px; padding: var(--pad); overflow-y: auto; background: var(--panel); }
  header { display: flex; justify-content: space-between; align-items: center; }
  header button { width: 32px; height: 32px; color: var(--muted); }
  section { padding: 20px 0; border-bottom: 1px solid var(--line); }
  section:last-child { border: 0; }
  h3 { margin-bottom: 8px; font-size: 14px; }
  p { margin-bottom: 10px; color: var(--muted); }
  .result { margin-top: 10px; color: var(--ink); }
  .result button { margin-left: 8px; }
  label { display: block; margin: 16px 0 6px; color: var(--muted); }
  input { width: 100%; height: 36px; margin-bottom: 8px; padding: 0 10px; background: var(--field); border: 1px solid var(--line); }
</style>
