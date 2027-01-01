<script>
  let { progress } = $props()
</script>

<div>
  <p role="status">{progress.message}</p>
  {#if progress.percent != null}<b class="num">{progress.percent}%</b>{/if}
  <progress aria-label={progress.message} max="100" value={progress.percent ?? undefined}></progress>
</div>

<style>
  div { display: grid; grid-template-columns: 1fr auto; gap: 8px 12px; }
  b { color: var(--accent); }
  progress { appearance: none; grid-column: 1 / -1; width: 100%; height: 4px; border: 0; background: var(--line); }
  progress::-webkit-progress-bar { background: var(--line); }
  progress::-webkit-progress-value { background: var(--accent); transition: inline-size .2s; }
  progress:indeterminate { background: linear-gradient(90deg, var(--line) 30%, var(--accent) 50%, var(--line) 70%) 0 / 300% 100%; animation: sweep 1.4s linear infinite; }
  progress:indeterminate::-webkit-progress-bar { background: none; }
  @keyframes sweep { from { background-position: 100% 0; } to { background-position: -50% 0; } }
</style>
