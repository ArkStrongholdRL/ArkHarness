<script>
  import reed from '../../../docs/images/reed-broom.webp'

  let { progress } = $props()
  const known = $derived(progress.percent != null)
</script>

<div class="progress">
  <p role="status">{progress.message}</p>
  {#if known}<b class="num">{progress.percent}%</b>{/if}
  <div class={['track', { known }]} style:--done={known ? progress.percent / 100 : null}>
    <progress aria-label={progress.message} max="100" value={progress.percent ?? undefined}></progress>
    <!-- Reed flies along the bar on a broom, and the fire trails behind it. -->
    <div class="flight"><i class="fire"></i><i class="reed" style:background-image="url({reed})"></i></div>
  </div>
</div>

<style>
  .progress { display: grid; grid-template-columns: 1fr auto; gap: 2px 12px; }
  b { color: var(--accent); }
  .track { --reed: 80px; position: relative; grid-column: 1 / -1; height: 70px; overflow-x: clip; }
  /* Only for screen readers: the fire below is what is seen. */
  progress { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; }
  /* The bar runs at the height of the broom. */
  .track::before, .fire { content: ''; position: absolute; top: 54px; height: 6px; }
  .track::before { width: 100%; background: linear-gradient(-45deg, transparent 4px, var(--line) 4.5px); }
  .flight { position: absolute; top: 0; left: calc(var(--done) * (100% - var(--reed))); width: var(--reed); transition: left .3s; }
  /* Longer than any window; the track cuts it off at the start. */
  .fire { right: calc(100% - 14px); width: 200vw; background: linear-gradient(-90deg, var(--gold), var(--accent) 120px, #8a3a17 480px); box-shadow: 0 0 10px #ff8a3459; }
  /* 24 frames side by side, two seconds of her tail burning. */
  .reed { display: block; height: 70px; background-size: 2400% 100%; animation: burn 2s steps(24) infinite, hover 1.6s ease-in-out infinite alternate; }
  /* Without a percentage she flies past again and again. */
  .track:not(.known) .flight { left: calc(50% - var(--reed) / 2); animation: pass 3.2s linear infinite; }
  .track:not(.known) .fire { width: 160px; background: linear-gradient(-90deg, var(--gold), var(--accent) 40%, transparent); box-shadow: none; }
  @keyframes burn { to { background-position-x: calc(-24 * var(--reed)); } }
  @keyframes hover { from { transform: translateY(-1px); } to { transform: translateY(1px); } }
  @keyframes pass { from { left: calc(-1 * var(--reed)); } to { left: calc(100% + 160px); } }
</style>
