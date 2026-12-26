<script>
  import { bridge } from '../bridge.js'
  import Icon from '../components/Icon.svelte'
  import Toggle from '../components/Toggle.svelte'

  let { info, pick = $bindable() } = $props()
  let token = $state(info.token)
  let result = $state('')
  let release = $state(null)

  async function check() {
    result = '正在检查…'
    release = null
    try {
      release = await bridge.checkUpdate(token)
      result = !release ? '已经是最新版本' : release.staged ? `${release.latest} 已下载，重启后生效` : `有新版本 ${release.latest}`
    } catch (error) {
      result = `检查失败：${error}`
    }
  }
</script>

{#if info.system === 'windows'}
  <Toggle label="识别叠层" hint="在游戏画面上标出识别结果" bind:checked={pick.overlay} />
  <Toggle label="观战采集" hint="观战时保存回放和标注样本" bind:checked={pick.record} />
  <hr />
{:else}
  <p class="note">需要「屏幕录制」和「辅助功能」权限。缺少时会自动打开系统设置，允许后请重新打开本程序。游戏请用 16:9 窗口，运行时不要最小化或切换桌面。</p>
  <hr />
{/if}
<div class="row"><span>当前版本 {info.version}</span><button class="solid" onclick={check}><Icon name="refresh" size={15} />检查更新</button></div>
{#if result}
  <p class="note" role="status">{result}
    {#if release && !release.staged}<button class="link" onclick={() => bridge.open('release')}>打开下载页</button>{/if}</p>
{/if}
<label class="text"><span class="caption">GitHub Token（可选，CNB 连不上时避免限流）</span>
  <input type="password" autocomplete="off" spellcheck="false" bind:value={token} /></label>
<button class="link" onclick={() => bridge.open('token')}>去 GitHub 生成</button>
<hr />
<div class="row"><span>运行日志</span><button class="solid" onclick={() => bridge.open('logs')}><Icon name="folder" size={15} />打开目录</button></div>

<style>
  .row { display: flex; justify-content: space-between; align-items: center; }
  .row .solid { height: 36px; padding: 0 14px; }
  .link { align-self: flex-start; }
  .note .link { margin-left: 8px; }
</style>
