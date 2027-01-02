<script>
  import { tick } from 'svelte'
  import { flip } from 'svelte/animate'
  import Icon from './Icon.svelte'

  // Pointer events, because the Windows web view keeps native drag and drop for files.
  let { routes, order = $bindable() } = $props()
  let list
  let dragged = $state('')
  let said = $state('')
  const rows = $derived(order.map((key) => routes.find((r) => r.key === key)))

  function move(key, to) {
    const from = order.indexOf(key)
    to = Math.max(0, Math.min(order.length - 1, to))
    if (to === from) return false
    order = order.toSpliced(from, 1).toSpliced(to, 0, key)
    return true
  }

  function grab(event, key) {
    if (event.button) return
    event.preventDefault()
    event.currentTarget.querySelector('button').focus()
    dragged = key
  }

  function drag(event) {
    if (!dragged) return
    const box = list.getBoundingClientRect()
    move(dragged, Math.floor((event.clientY - box.top) / (box.height / order.length)))
  }

  async function press(event, key) {
    const step = { ArrowUp: -1, ArrowDown: 1 }[event.key]
    if (!step) return
    event.preventDefault()
    const button = event.currentTarget
    if (!move(key, order.indexOf(key) + step)) return
    said = `${routes.find((r) => r.key === key).name}，第 ${order.indexOf(key) + 1} 位`
    await tick()
    button.focus()
  }
</script>

<svelte:window onpointermove={drag} onpointerup={() => (dragged = '')} onpointercancel={() => (dragged = '')} onblur={() => (dragged = '')} />

<ol bind:this={list} aria-label="模型优先级">
  {#each rows as row, i (row.key)}
    <li class={{ dragged: dragged === row.key }} animate:flip={{ duration: 140 }} onpointerdown={(event) => grab(event, row.key)}>
      <b class="num">{i + 1}</b>
      <span>{row.name}</span>
      <small>{row.limit}</small>
      {#if row.note}<i title={row.note}><Icon name="download" size={14} /></i>{/if}
      <button aria-label="{row.name}，第 {i + 1} 位，按上下方向键调整" onkeydown={(event) => press(event, row.key)}><Icon name="grip" size={16} /></button>
    </li>
  {/each}
</ol>
<p class="said" aria-live="polite">{said}</p>

<style>
  ol { list-style: none; border: 1px solid var(--line); background: var(--field); }
  li { position: relative; display: flex; align-items: center; gap: 12px; height: 38px; padding: 0 6px 0 14px; cursor: grab; touch-action: none; }
  li + li { border-top: 1px solid var(--line); }
  li:hover { background: var(--panel); }
  li.dragged { z-index: 1; cursor: grabbing; background: var(--raised); box-shadow: 0 6px 18px #0008; }
  b { width: 10px; color: var(--accent); }
  span { flex: 1; min-width: 0; font-weight: 600; }
  small { color: var(--muted); font-size: 12px; font-weight: 400; }
  i { display: flex; color: var(--accent); }
  button { flex: none; width: 30px; height: 30px; color: var(--faint); cursor: inherit; }
  li:hover button, .dragged button { color: var(--ink); }
  .said { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
</style>
