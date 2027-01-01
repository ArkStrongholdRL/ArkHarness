<script>
  import { onMount } from 'svelte'
  import { bridge } from '../bridge.js'

  let { report, dismiss } = $props()
  let dialog
  let message = $state('')

  onMount(() => {
    dialog.showModal()
    dialog.focus() // Otherwise the first link starts out framed.
  })

  async function open(target) {
    message = ''
    try {
      await bridge.open(target)
    } catch (error) {
      message = String(error)
    }
  }
</script>

<dialog bind:this={dialog} tabindex="-1" onclose={dismiss} aria-labelledby="report-title">
  <h2 id="report-title">问题包已生成</h2>
  <p class="file">{report.name}</p>
  {#if message}<p class="note" role="alert">{message}</p>{/if}
  <form method="dialog">
    <button class="link" type="button" onclick={() => open('qq')}>QQ 群</button>
    <button class="link" type="button" onclick={() => open('issues')}>Issues</button>
    <button class="solid" type="submit">关闭</button>
    <button class="solid primary" type="button" onclick={() => open('report')}>打开位置</button>
  </form>
</dialog>

<style>
  dialog { width: min(440px, 90vw); padding: 24px; color: var(--ink); background: var(--panel); border: 1px solid var(--line); }
  dialog:focus { outline: none; }
  dialog::backdrop { background: #080503c0; }
  h2 { font-size: 18px; }
  p { margin-top: 12px; user-select: text; overflow-wrap: anywhere; }
  .file { padding: 10px; background: var(--field); font-variant-numeric: tabular-nums; }
  form { display: flex; align-items: center; gap: 14px; margin-top: 18px; }
  form .link + .solid { margin-left: auto; }
</style>
