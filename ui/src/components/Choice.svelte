<script>
  import { RadioGroup } from 'bits-ui'

  let { label, choices, stacked = false, value = $bindable(), onchange = () => {} } = $props()
</script>

<div class={["field", { stacked }]}>
  <span class="caption">{label}</span>
  <RadioGroup.Root class="choices" aria-label={label} style="grid-template-columns: repeat({choices.length}, minmax(0, 1fr))"
    bind:value={() => value, (next) => { value = next; onchange(next) }}>
    {#each choices as c (c.key)}
      <RadioGroup.Item class="choice" value={c.key}>{c.name}</RadioGroup.Item>
    {/each}
  </RadioGroup.Root>
</div>

<style>
  div :global(.choices) { display: grid; gap: 2px; padding: 3px; background: var(--field); border: 1px solid var(--line); }
  div :global(.choice) { min-height: 30px; padding: 4px 6px; color: var(--muted); line-height: 1.3; }
  div :global(.choice:hover) { color: var(--ink); }
  div :global(.choice[data-state='checked']) { color: var(--accent); font-weight: 600; background: var(--accent-dim); }
</style>
