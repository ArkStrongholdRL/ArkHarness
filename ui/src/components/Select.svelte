<script>
  // A single choice is shown as plain text: there is nothing to pick.
  let { label, choices, value = $bindable(), onchange = () => {} } = $props()
</script>

<label>
  <span>{label}</span>
  {#if choices.length > 1}
    <select bind:value {onchange}>
      {#each choices as c}<option value={c.key}>{c.name}</option>{/each}
    </select>
  {:else}
    <b>{choices[0]?.name ?? '—'}</b>
  {/if}
</label>

<style>
  label { display: block; min-width: 0; }
  span { display: block; margin-bottom: 5px; color: var(--muted); }
  select, b { display: block; width: 100%; height: 42px; font-size: 15px; font-weight: 600; }
  b { line-height: 42px; }
  select {
    padding: 0 34px 0 12px; appearance: none; border: 1px solid var(--line);
    background: var(--field) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='8' fill='none' stroke='%23a3b2bf' stroke-width='1.8'%3E%3Cpath d='m1 1 5 5 5-5'/%3E%3C/svg%3E") no-repeat right 12px center;
  }
  select:hover { border-color: var(--faint); }
</style>
