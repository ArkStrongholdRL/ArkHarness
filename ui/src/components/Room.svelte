<script>
  import { bridge } from '../bridge.js'
  import Icon from './Icon.svelte'

  // The player decides on the web page: what to type there, then whether it is still connected.
  let { room } = $props()
  let copied = $state('')

  async function copy(text) {
    copied = await navigator.clipboard.writeText(text).then(() => text, () => '')
  }
</script>

<div class={['room', room.status]}>
  {#if room.status === 'open'}
    <p>在网页卫点「真机房间」，填入后开始。</p>
    {#each [['房号', room.code], ['配对码', room.key]] as [name, text]}
      <button class="code" title="复制{name}" onclick={() => copy(text)}>
        <small>{name}</small><b>{text}</b><Icon name={copied === text ? 'check' : 'copy'} size={15} />
      </button>
    {/each}
    <button class="solid wide" onclick={() => bridge.open('web')}><Icon name="external" size={15} />打开网页卫</button>
  {:else}
    <p role="status">{{ opening: '正在连接网页卫…', paired: '网页卫已连接，请在网页上操作。', closed: '网页卫已断开，正在换新的配对码…' }[room.status]}</p>
  {/if}
</div>

<style>
  .room { display: grid; gap: 8px; margin-bottom: 20px; padding: 12px 14px; background: var(--field); border-left: 3px solid var(--accent); }
  .room.paired { border-color: var(--ok); }
  .room.closed { border-color: var(--danger); }
  .code { display: grid; grid-template-columns: 48px 1fr auto; text-align: left; height: 34px; padding: 0 10px; background: var(--raised); }
  .code:hover { background: #3d3228; }
  small { color: var(--muted); font-size: 12px; }
  b { overflow: hidden; text-overflow: ellipsis; font: 600 13px/1 ui-monospace, Consolas, monospace; }
</style>
