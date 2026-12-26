<script>
  import { RadioGroup } from 'bits-ui'

  let { label, choices, value = $bindable(), onchange = () => {} } = $props()
</script>

<div>
  <span class="caption">{label}</span>
  <RadioGroup.Root class="choices" aria-label={label} style="grid-template-columns: repeat({choices.length}, minmax(0, 1fr))"
    bind:value={() => value, (next) => { value = next; onchange(next) }}>
    {#each choices as c (c.key)}
      <RadioGroup.Item class="choice" value={c.key}>{c.name}</RadioGroup.Item>
    {/each}
  </RadioGroup.Root>
</div>

<style>
  div :global(.choices) { display: grid; gap: 6px; }
  div :global(.choice) { min-height: 38px; padding: 6px 8px; color: var(--muted); line-height: 1.3; background: var(--field); border: 1px solid var(--line); }
  div :global(.choice:hover) { color: var(--ink); border-color: var(--faint); }
  div :global(.choice[data-state='checked']) { color: var(--jade); font-weight: 600; background: var(--jade-dim); border-color: var(--jade); }
</style>
