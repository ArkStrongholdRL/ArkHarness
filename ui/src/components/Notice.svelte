<script>
  import { onMount } from 'svelte'

  let { notice, dismiss } = $props()
  let dialog

  onMount(() => {
    dialog.showModal()
    dialog.focus()
  })
</script>

<dialog bind:this={dialog} tabindex="-1" onclose={dismiss} aria-labelledby="notice-title">
  <h2 id="notice-title">{notice.title}</h2>
  <p>{notice.text}</p>
  <form method="dialog"><button class="solid primary" type="submit">知道了</button></form>
</dialog>

<style>
  dialog { width: min(440px, 90vw); max-height: 80vh; padding: 24px; color: var(--ink); background: var(--panel); border: 1px solid var(--line); }
  dialog[open] { display: flex; flex-direction: column; }
  dialog:focus { outline: none; }
  dialog::backdrop { background: #080503c0; }
  h2 { font-size: 18px; }
  p { min-height: 0; margin-top: 12px; overflow-y: auto; user-select: text; overflow-wrap: anywhere; white-space: pre-wrap; }
  form { flex: none; display: flex; justify-content: flex-end; margin-top: 18px; }
</style>
