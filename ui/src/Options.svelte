<script>
  import Icon from './Icon.svelte'

  // choices: [{ name, unavailable? }]. Unavailable ones stay visible, so both systems share one layout.
  let { title, choices, value = $bindable(), tiles = false, disabled = false, onchange = () => {} } = $props()
</script>

<h3>{title}</h3>
<div class="group" class:tiles role="radiogroup" aria-label={title}>
  {#each choices as c}
    <button role="radio" aria-checked={value === c.name} class:on={value === c.name} disabled={disabled || !!c.unavailable}
      title={c.unavailable ?? ''} onclick={() => { if (value !== c.name) { value = c.name; onchange() } }}>
      {#if tiles}<Icon name={c.name === 'MCP' ? 'MCP' : 'model'} size={25} />{:else if value === c.name}<Icon name="check" />{/if}{c.name}
    </button>
  {/each}
</div>

<style>
  .group { display: flex; gap: 7px; height: 46px; margin: 7px 0 14px; }
  .group.tiles { height: 74px; }
  button {
    flex: 1; display: flex; align-items: center; justify-content: center; gap: 4px; padding: 0 4px;
    background: var(--field); color: var(--muted); border: 1px solid var(--line);
  }
  .tiles button { flex-direction: column; }
  button:hover:enabled { background: #334451; color: var(--ink); }
  button.on { background: #1a403e; color: var(--jade); border-color: var(--outline); font-weight: 700; }
  button:disabled:not(.on) { color: #56636f; }
</style>
