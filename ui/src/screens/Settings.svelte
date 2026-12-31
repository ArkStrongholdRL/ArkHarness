<script>
  import { untrack } from 'svelte'
  import { bridge } from '../bridge.js'
  import Icon from '../components/Icon.svelte'
  import Update from '../components/Update.svelte'
  import Toggle from '../components/Toggle.svelte'

  let { info, pick = $bindable(), update, checkUpdate } = $props()
  let token = $state(untrack(() => info.token))
</script>

{#if info.system === 'windows'}
  <Toggle label="识别叠层" hint="在游戏画面上标出识别结果" bind:checked={pick.overlay} />
  <Toggle label="观战采集" hint="观战时保存回放和标注样本" bind:checked={pick.record} />
  <hr />
{:else if pick.via === 'macos'}
  <p class="note">需要「屏幕录制」和「辅助功能」权限。缺少时会自动打开系统设置，允许后请重新打开本程序。</p>
  <hr />
{/if}
<div class="row"><span>当前版本 {info.version}</span><button class="solid" disabled={update.checking} onclick={() => checkUpdate(token)}><Icon name="refresh" size={15} />检查更新</button></div>
{#if update.checking || update.message}
  <p class="note" role="status">{update.checking ? '正在检查更新…' : update.message}</p>
{/if}
{#if update.release}<Update release={update.release} />{/if}
<label class="text"><span class="caption">GitHub Token（可选，CNB 连不上时避免限流）</span>
  <input type="password" autocomplete="off" spellcheck="false" bind:value={token} /></label>
<button class="link" onclick={() => bridge.open('token')}>去 GitHub 生成</button>
<hr />
<div class="row"><span>运行日志</span><button class="solid" onclick={() => bridge.open('logs')}><Icon name="folder" size={15} />打开目录</button></div>

<style>
  .row { display: flex; justify-content: space-between; align-items: center; }
  .row .solid { height: 36px; padding: 0 14px; }
  .link { align-self: flex-start; }
</style>
