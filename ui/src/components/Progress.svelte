<script>
  import reed from '../../../docs/images/reed-progress.webp'

  let { progress } = $props()
  const known = $derived(progress.percent != null)
</script>

<div class="progress">
  <p role="status">{progress.message}</p>
  {#if known}<b class="num">{progress.percent}%</b>{/if}
  <div class={['track', { known }]} style:--done={known ? progress.percent / 100 : null}>
    <progress aria-label={progress.message} max="100" value={progress.percent ?? undefined}></progress>
    <i class="fire"></i>
    <!-- Reed walks along the bar, and the fire follows her. -->
    <span class="walk"><img src={reed} alt="" draggable="false" /></span>
  </div>
</div>

<style>
  .progress { display: grid; grid-template-columns: 1fr auto; gap: 4px 12px; }
  b { color: var(--accent); }
  .track { --reed: 40px; --at: calc(var(--done) * (100% - var(--reed))); position: relative; grid-column: 1 / -1; height: 42px; }
  /* Only for screen readers: the fire below is what is seen. */
  progress { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; }
  .track::before, .fire { content: ''; position: absolute; bottom: 4px; left: 0; height: 6px; }
  .track::before { width: 100%; background: linear-gradient(-45deg, transparent 4px, var(--line) 4.5px); }
  .fire { width: calc(var(--at) + var(--reed) / 2); background: linear-gradient(90deg, #8a3a17, var(--accent) 60%, var(--gold)); box-shadow: 0 0 10px #ff8a3459; transition: width .3s; }
  .walk { position: absolute; bottom: 0; left: var(--at); width: var(--reed); transition: left .3s; }
  img { display: block; width: 100%; animation: step .9s ease-in-out infinite; transform-origin: 50% 100%; }
  /* Without a percentage she paces up and down. */
  .track:not(.known) { --at: calc(50% - var(--reed) / 2); }
  .track:not(.known) .walk { animation: pace 5s ease-in-out infinite alternate; }
  .track:not(.known) .fire { left: 0; width: 100%; background: linear-gradient(90deg, transparent, var(--accent) 40%, var(--gold) 50%, var(--accent) 60%, transparent) no-repeat 50% 0 / 120px 100%; box-shadow: none; animation: glow 5s ease-in-out infinite alternate; }
  @keyframes step { 0%, 100% { transform: rotate(-4deg); } 50% { transform: translateY(-2px) rotate(4deg); } }
  @keyframes pace { from { left: 0; } to { left: calc(100% - var(--reed)); } }
  /* Centred on her: the glow is 120px wide and she is 40px. */
  @keyframes glow { from { background-position: -40px 0; } to { background-position: calc(100% + 40px) 0; } }
</style>
