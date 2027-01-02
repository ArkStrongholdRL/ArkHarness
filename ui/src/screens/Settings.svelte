<script>
  import { untrack } from 'svelte'
  import { bridge } from '../bridge.js'
  import Icon from '../components/Icon.svelte'
  import Update from '../components/Update.svelte'
  import Toggle from '../components/Toggle.svelte'

  let { info, pick = $bindable(), update, checkUpdate, manage, disabled, notice, readNotice } = $props()
  let removing = $state('')
  let token = $state(untrack(() => info.token))
</script>

{#if info.components}
  <div class="row"><h2>决策模型</h2><button class="link" {disabled} onclick={() => manage('refresh')}>检查更新</button></div>
  {#each info.components as item (item.key)}
    <div class="row">
      <div title="版本 {item.version}">{item.name}<p class={["note", { ready: item.ready }]}>{(item.size / 1048576).toFixed(0)} MB{item.ready ? ' · 已安装' : ''}</p></div>
      {#if removing === item.key}
        <button class="link" onclick={() => removing = ''}>取消</button>
        <button class="link" {disabled} onclick={() => { removing = ''; manage('remove', item.key) }}>确认删除</button>
      {:else}
        {#if item.installed}<button class="link" {disabled} onclick={() => removing = item.key}>删除</button>{/if}
        {#if !item.ready || item.update}<button class="solid" {disabled} onclick={() => manage('install', item.key)}>{item.installed ? '更新' : '下载'}</button>{/if}
      {/if}
    </div>
  {/each}
  <hr />
{/if}
<div class="row"><div><h2>程序更新</h2><p class="note">当前版本 {info.version}</p></div><button class="solid" disabled={update.checking} onclick={() => checkUpdate(token)}><Icon name="refresh" size={15} />检查更新</button></div>
<Toggle label="接收测试版" disabled={disabled || update.checking} bind:checked={() => update.beta, (on) => checkUpdate(null, on)} />
{#if update.checking || update.message}
  <p class="note" role="status">{update.checking ? '正在检查更新…' : update.message}</p>
{/if}
{#if update.release}<Update release={update.release} disabled={disabled || update.checking} />{/if}
<details>
<summary>GitHub Token</summary>
<label class="text"><span class="caption">可选，避免 GitHub 限流</span>
  <input type="password" autocomplete="off" spellcheck="false" bind:value={token} /></label>
<button class="link" onclick={() => bridge.open('token')}>去 GitHub 生成</button>
</details>
<hr />
{#if info.system === 'windows'}
  <Toggle label="识别叠层" hint="标出识别结果" bind:checked={pick.overlay} />
  <Toggle label="观战采集" hint="保存回放和样本" bind:checked={pick.record} />
  <hr />
{:else if pick.via === 'macos'}
  <p class="note">允许屏幕录制和辅助功能权限后，请重新打开本程序。</p>
  <hr />
{/if}
{#if notice}<div class="row"><span>公告</span><button class="solid" onclick={readNotice}>查看</button></div>{/if}
<div class="row"><span>运行日志</span><button class="solid" onclick={() => bridge.open('logs')}><Icon name="folder" size={15} />打开目录</button></div>

<style>
  .row { display: flex; justify-content: space-between; align-items: center; gap: 14px; }
  .row > div { flex: 1; min-width: 0; }
  .ready { color: var(--ok); }
  details .link { margin-top: 8px; }
  .row .solid { min-width: 64px; height: 36px; padding: 0 14px; }
  .link { align-self: flex-start; }
</style>
