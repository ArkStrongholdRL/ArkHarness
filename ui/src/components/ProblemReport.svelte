<script>
  import { onMount } from 'svelte'
  import { bridge } from '../bridge.js'

  let { report, dismiss } = $props()
  let dialog
  let message = $state('')

  onMount(() => dialog.showModal())

  async function action(target) {
    message = ''
    try {
      if (target === 'copy') {
        await navigator.clipboard.writeText(report.group)
        message = '群号已复制'
      } else {
        await bridge.open(target)
      }
    } catch (error) {
      message = String(error)
    }
  }
</script>

<dialog bind:this={dialog} onclose={dismiss} aria-labelledby="report-title">
  <h2 id="report-title">问题包已生成</h2>
  <p>对局意外停止，问题包已保存在本机的 logs/reports 目录。</p>
  <p class="file">{report.name}</p>
  <p class="warning">日志和截图可能含有游戏昵称或 UID。请检查后再分享到 QQ 群或 GitHub Issues。</p>
  <div class="links">
    <button class="link" onclick={() => action('copy')}>复制群号 {report.group}</button>
    <button class="link" onclick={() => action('qq')}>加入 QQ 群</button>
    <button class="link" onclick={() => action('issues')}>打开 Issues</button>
  </div>
  {#if message}<p class="note" role="status">{message}</p>{/if}
  <form method="dialog">
    <button class="solid" type="submit">关闭</button>
    <button class="solid primary" type="button" onclick={() => action('report')}>打开问题包位置</button>
  </form>
</dialog>

<style>
  dialog { width: min(440px, 90vw); padding: 24px; color: var(--ink); background: var(--panel); border: 1px solid var(--line); }
  dialog::backdrop { background: #03080cb8; }
  h2 { font-size: 18px; }
  p { margin-top: 12px; user-select: text; overflow-wrap: anywhere; }
  .file { padding: 10px; background: var(--field); font-variant-numeric: tabular-nums; }
  .warning { color: var(--amber); }
  .links, form { display: flex; gap: 12px; flex-wrap: wrap; margin-top: 18px; }
  form { justify-content: flex-end; }
</style>
