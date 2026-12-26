<script>
  // One of a few choices, all in view. `tiles` gives each an icon and more room.
  import { RadioGroup } from 'bits-ui'
  import Icon from './Icon.svelte'

  let { label, choices, value = $bindable(), onchange = () => {}, tiles = false, columns = choices.length } = $props()
</script>

<div>
  <span class="caption">{label}</span>
  <RadioGroup.Root class="choices" aria-label={label} style="grid-template-columns: repeat({columns}, minmax(0, 1fr))"
    bind:value={() => value, (next) => { value = next; onchange(next) }}>
    {#each choices as c (c.key)}
      <RadioGroup.Item class={['choice', { tile: tiles }]} value={c.key}>
        {#if tiles}<Icon name={c.icon} size={22} />{/if}<span>{c.name}</span>
      </RadioGroup.Item>
    {/each}
  </RadioGroup.Root>
</div>

<style>
  div :global(.choices) { display: grid; gap: 6px; }
  div :global(.choice) { min-height: 38px; padding: 6px 8px; color: var(--muted); line-height: 1.3; background: var(--field); border: 1px solid var(--line); }
  div :global(.choice:hover) { color: var(--ink); border-color: var(--faint); }
  div :global(.choice[data-state='checked']) { color: var(--jade); font-weight: 600; background: var(--jade-dim); border-color: var(--jade); }
  div :global(.tile) { flex-direction: column; min-height: 72px; font-size: 14px; }
</style>
