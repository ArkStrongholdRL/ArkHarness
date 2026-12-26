<script>
  import { Select } from 'bits-ui'
  import Icon from './Icon.svelte'

  let { label, choices, value = $bindable(), onchange = () => {}, placeholder = '请选择' } = $props()
  // Bits UI reads an empty value as "nothing chosen", while the page uses '' for the automatic choice.
  const wrap = (key) => `:${key}`
  const name = $derived(choices.find((c) => c.key === value)?.name)
</script>

<div class="field">
  <span class="caption">{label}</span>
  <Select.Root type="single" allowDeselect={false} disabled={!choices.length}
    bind:value={() => wrap(value), (next) => { value = next.slice(1); onchange(value) }}>
    <Select.Trigger class="select" aria-label={label} title={name}>
      <span class={{ empty: !name }}>{name ?? placeholder}</span><Icon name="chevron" size={14} />
    </Select.Trigger>
    <Select.Portal>
      <Select.Content class="select-menu" sideOffset={4}>
        <Select.Viewport>
          {#each choices as c (c.key)}
            <Select.Item class="select-item" value={wrap(c.key)} label={c.name}>
              {#snippet children({ selected })}<span>{c.name}</span>{#if selected}<Icon name="check" size={14} />{/if}{/snippet}
            </Select.Item>
          {/each}
        </Select.Viewport>
      </Select.Content>
    </Select.Portal>
  </Select.Root>
</div>

<style>
  .field { min-width: 0; }
  .empty { color: var(--faint); font-weight: 400; }
  .field :global(.select) {
    display: flex; justify-content: space-between; width: 100%; height: 40px; padding: 0 12px;
    font-size: 14px; font-weight: 600; background: var(--field); border: 1px solid var(--line);
  }
  .field :global(.select:hover:enabled), .field :global(.select[data-state='open']) { border-color: var(--jade); }
  .field :global(.select > span) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  :global(.select-menu) {
    z-index: 10; min-width: var(--bits-select-anchor-width); max-width: 340px;
    max-height: min(280px, var(--bits-select-content-available-height)); overflow-y: auto;
    padding: 4px; background: var(--raised); border: 1px solid var(--line); box-shadow: 0 12px 32px #0009;
  }
  :global(.select-item) { display: flex; justify-content: space-between; align-items: center; gap: 14px; padding: 8px 10px; cursor: pointer; outline: none; }
  :global(.select-item[data-highlighted]) { background: var(--jade-dim); }
  :global(.select-item[data-selected]) { color: var(--jade); font-weight: 600; }
</style>
