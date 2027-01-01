<script>
  import { bridge } from '../bridge.js'

  let { release, defer, disabled = false } = $props()
  let error = $state('')
  const mac = $derived(release.package === 'macos-arm64')
  const label = $derived(mac ? 'macOS 版' : release.package === 'windows-x64-full' ? 'Windows 完整版' : 'Windows 便携版')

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

<section class={{ banner: !!defer }} aria-label="版本更新">
  <strong>{release.staged ? '已下载' : '发现新版本'} {release.latest}</strong>
  <p class="note">
    {#if release.staged}
      下次打开启动器时自动更新，保留设置和存档。
    {:else if release.source}
      当前使用源码运行，请查看发布说明后更新源码和依赖。
    {:else if !release.download}
      未找到匹配的安装包，请到发布页查看可用版本。
    {:else if mac}
      请下载 Apple 芯片版，解压到新目录，保留旧版和存档。
    {:else}
      本次需下载完整安装包。请解压到新目录并保留旧版。
    {/if}
  </p>
  <div>
    {#if release.staged && release.restart}
      <button class="solid primary" {disabled} onclick={() => open('restart')}>更新并重启</button>
    {:else if release.download}
      <button class="solid primary" onclick={() => open('download')}>下载 {label}</button>
    {/if}
    <button class="link" onclick={() => open('release')}>查看发布说明</button>
    {#if defer}<button class="link later" onclick={defer}>下次启动再提醒</button>{/if}
  </div>
  {#if error}<p role="alert">{error}</p>{/if}
</section>

<style>
  section { background: var(--field); border-left: 3px solid var(--jade); padding: 12px 14px; }
  .banner { position: absolute; inset: auto var(--pad) 16px; max-height: calc(100% - 32px); overflow: auto; }
  strong { font-size: 15px; }
  .note { margin: 4px 0 10px; }
  div { display: flex; align-items: center; gap: 10px 14px; flex-wrap: wrap; }
  .solid { height: 32px; padding: 0 12px; }
  .later { margin-left: auto; color: var(--muted); }
  [role="alert"] { color: var(--danger); overflow-wrap: anywhere; }
</style>
