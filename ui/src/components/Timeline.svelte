<script>
  import { tick } from 'svelte'

  let { lines } = $props()
  let box

  // Follow new entries only while the reader is already at the end.
  $effect.pre(() => {
    lines.length
    if (box && box.scrollHeight - box.scrollTop - box.clientHeight < 40)
      tick().then(() => (box.scrollTop = box.scrollHeight))
  })
  $effect(() => { box.scrollTop = box.scrollHeight })
</script>

<div class="timeline" bind:this={box}>
  {#each lines as line}
    {#if line.tag === 'round'}
      <h3>{line.text}</h3>
    {:else}
      <p class={line.tag}><time class="num">{line.time}</time><span>{line.text}</span></p>
    {/if}
  {/each}
</div>

<style>
  .timeline { height: 100%; overflow-y: auto; user-select: text; cursor: text; }
  h3 { position: sticky; top: 0; padding: 10px 0 6px; font-size: 13px; color: var(--ink); background: var(--bg); }
  p { display: flex; gap: 14px; padding: 4px 0; }
  time { flex: none; color: var(--faint); }
  span { min-width: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
  .accent span { color: var(--accent); }
  .error span { color: var(--danger); }
</style>
