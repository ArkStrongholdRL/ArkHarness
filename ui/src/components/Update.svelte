<script>
  import { bridge } from '../bridge.js'

  let { release, defer, disabled = false } = $props()
  let error = $state('')

  async function open(target) {
    error = ''
    try {
      if (target === 'restart') await bridge.restart()
      else await bridge.open(target)
    } catch (problem) {
      error = String(problem)
    }
  }
</script>

<section aria-label="版本更新">
  <div>
    <strong>{release.latest}{release.staged ? ' 已就绪' : ' 可下载'}</strong>
    {#if release.staged && release.restart}
      <button class="solid" {disabled} onclick={() => open('restart')}>重启更新</button>
    {:else if release.download}
      <button class="solid" onclick={() => open('download')}>下载</button>
    {/if}
    <button class="link" onclick={() => open('release')}>更新内容</button>
    {#if defer}<button class="link later" onclick={defer}>稍后</button>{/if}
  </div>
  {#if !defer && !release.staged}
    <p class="note">{release.source ? '源码运行，请自行更新。' : release.download ? '请解压到新目录，旧版先保留。' : '没有匹配的安装包。'}</p>
  {/if}
  {#if error}<p role="alert">{error}</p>{/if}
</section>

<style>
  section { background: var(--field); border-left: 3px solid var(--accent); padding: 8px 14px; }
  .note { margin-top: 6px; }
  div { display: flex; align-items: center; gap: 10px 14px; flex-wrap: wrap; }
  .solid { height: 32px; padding: 0 12px; }
  .later { margin-left: auto; color: var(--muted); }
  [role="alert"] { color: var(--danger); overflow-wrap: anywhere; }
</style>
