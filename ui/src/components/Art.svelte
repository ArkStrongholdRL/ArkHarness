<script>
  import hero from '../../../docs/images/hero.webp'
</script>

<div><img src={hero} alt="ArkHarness" draggable="false" /></div>

<style>
  div { position: absolute; inset: 0 0 auto; }
  img { display: block; width: 100%; max-height: calc(100vh - 170px); object-fit: cover; object-position: 50% 30%; }
  div::after { content: ''; position: absolute; inset: 60% 0 0; background: linear-gradient(transparent, var(--bg)); }
</style>
