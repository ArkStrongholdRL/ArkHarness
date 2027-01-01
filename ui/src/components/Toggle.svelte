<script>
  import { Switch } from 'bits-ui'

  let { label, hint = '', disabled = false, checked = $bindable() } = $props()
  const id = $props.id()
</script>

<div>
  <label for={id}>{label}{#if hint}<small>{hint}</small>{/if}</label>
  <Switch.Root {id} class="switch" {disabled} bind:checked><Switch.Thumb class="thumb" /></Switch.Root>
</div>

<style>
  div { display: flex; justify-content: space-between; align-items: center; gap: 16px; }
  small { display: block; font-size: 12px; color: var(--faint); }
  div :global(.switch) { flex: none; justify-content: flex-start; width: 38px; height: 22px; padding: 2px; border-radius: 11px; background: var(--line); transition: background .15s; }
  div :global(.switch[data-state='checked']) { background: var(--accent); }
  div :global(.thumb) { width: 18px; height: 18px; border-radius: 9px; background: var(--ink); transition: transform .15s; }
  div :global(.thumb[data-state='checked']) { transform: translateX(16px); background: #1f1005; }
</style>
