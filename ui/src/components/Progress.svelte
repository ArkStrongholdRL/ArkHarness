<script>
  import { onMount } from 'svelte'
  import reed from '../../../docs/images/reed-broom.webp'

  let { progress } = $props()
  const known = $derived(progress.percent != null)
  let canvas, width = $state(0)

  // Reed on her broom: 48 frames side by side, two seconds of her tail burning.
  const W = 80, H = 70, FRAMES = 48
  const TOP = 8, BAR = TOP + 56, HEIGHT = TOP + H + 4

  // Everything moves in one loop, so that the fire stays tied to the broom.
  onMount(() => {
    const ctx = canvas.getContext('2d')
    const calm = matchMedia('(prefers-reduced-motion: reduce)')
    const image = new Image()
    image.src = reed
    // She darts in, so that even a short start shows her.
    let x = -W, speed = known ? 0 : 1100, last = 0, due = 0, sparks = [], frame

    function fly(dt) {
      if (!known) {
        // Without a percentage she flies past again and again.
        speed += (190 - speed) * Math.min(1, dt * 1.2)
        x += speed * dt
        if (x > width + 220) x = -W
        return
      }
      const goal = progress.percent / 100 * (width - W)
      // The next download starts over: she comes in from the left again.
      if (goal < x - width / 3) { x = -W; speed = 0 }
      speed += ((goal - x) * 30 - speed * 11) * dt
      x += speed * dt
    }

    // A ribbon of fire: straight along the bar, loose and flickering near the broom.
    function ribbon(t, tail, y, thick, fill) {
      const top = [], bottom = []
      for (let d = 0; d <= tail + 4; d += 4) {
        const near = Math.exp(-d / 80), loose = near * Math.min(1, d / 24)
        const middle = BAR + y * near + Math.sin(d / 15 - t * 9) * 4 * loose
        const lick = Math.max(0, Math.sin(d / 9 - t * 13) + Math.sin(d / 23 - t * 7)) * 5 * loose
        const half = thick * (1 + .15 * Math.sin(d / 30 - t * 5))
        top.push([tail - d, middle - half - lick * thick / 3])
        bottom.unshift([tail - d, middle + half])
      }
      ctx.beginPath()
      for (const point of [...top, ...bottom]) ctx.lineTo(...point)
      ctx.fillStyle = fill
      ctx.fill()
    }

    function paint(t) {
      const ratio = devicePixelRatio, w = Math.round(width * ratio), h = Math.round(HEIGHT * ratio)
      if (canvas.width !== w || canvas.height !== h) Object.assign(canvas, { width: w, height: h })
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0)
      ctx.clearRect(0, 0, width, HEIGHT)
      const still = calm.matches
      const bob = still ? 0 : Math.sin(t * 2.1) * 2.5 + Math.sin(t * 3.7)
      // Nose up when she speeds up, and a slow sway all the time.
      const tilt = still ? 0 : Math.cos(t * 2.1) * .025 - Math.max(-.16, Math.min(.16, speed / 1600))
      const tail = x + 10, y = bob - tilt * 30
      if (tail > 0) {
        const fire = (stops) => {
          const g = ctx.createLinearGradient(tail, 0, tail - (known ? 480 : 200), 0)
          stops.forEach((color, i) => g.addColorStop(i / (stops.length - 1), color))
          return g
        }
        const end = known ? '#8a3a17' : '#8a3a1700'
        ctx.shadowColor = '#ff8a3480'; ctx.shadowBlur = 10 * ratio
        ribbon(still ? 0 : t, tail, y, 3, fire(['#ff9d45', '#ff8a34', '#c95a20', end]))
        ctx.shadowBlur = 0
        ribbon(still ? 0 : t, tail, y, 1.3, fire(['#fff0c0', '#ffd27a', '#ff8a3400', '#ff8a3400']))
      }
      for (const s of sparks) {
        ctx.globalAlpha = Math.min(1, s.left * 2.5)
        ctx.fillStyle = s.left > .45 ? '#ffd27a' : '#ff8a34'
        ctx.beginPath(); ctx.arc(s.x, s.y, s.size * Math.min(1, s.left * 2), 0, 7); ctx.fill()
      }
      ctx.globalAlpha = 1
      if (!image.complete || !image.naturalWidth) return
      ctx.save()
      ctx.translate(x + W / 2, BAR + bob)
      ctx.rotate(tilt)
      const size = image.naturalWidth / FRAMES
      ctx.drawImage(image, (still ? 0 : Math.floor(t * 24) % FRAMES) * size, 0, size, image.naturalHeight, -W / 2, -56, W, H)
      ctx.restore()
    }

    function burn(dt) {
      for (due += dt * (12 + Math.abs(speed) / 12); due > 1; due--) {
        sparks.push({ x: x + 8, y: BAR + Math.random() * 6 - 3, vx: -25 - Math.random() * 60, vy: 8 - Math.random() * 30, size: .7 + Math.random() * 1.1, left: .5 + Math.random() * .7 })
      }
      for (const s of sparks) { s.x += s.vx * dt; s.y += s.vy * dt; s.vy -= 22 * dt; s.left -= dt }
      sparks = sparks.filter((s) => s.left > 0)
    }

    function loop(now) {
      frame = requestAnimationFrame(loop)
      // A window that was hidden comes back without a jump.
      const dt = Math.min(.04, (now - last) / 1000)
      last = now
      if (!width) return
      if (calm.matches) { x = known ? progress.percent / 100 * (width - W) : (width - W) / 2; sparks = [] }
      else { fly(dt); burn(dt) }
      paint(now / 1000)
    }
    frame = requestAnimationFrame(loop)
    return () => cancelAnimationFrame(frame)
  })
</script>

<div class="progress">
  <p role="status">{progress.message}</p>
  {#if known}<b class="num">{progress.percent}%</b>{/if}
  <div class="track" style:height="{HEIGHT}px" style:--bar="{BAR - 3}px" bind:clientWidth={width}>
    <!-- For screen readers; the picture below is what is seen. -->
    <progress aria-label={progress.message} max="100" value={progress.percent ?? undefined}></progress>
    <canvas bind:this={canvas} aria-hidden="true"></canvas>
  </div>
</div>

<style>
  .progress { display: grid; grid-template-columns: 1fr auto; column-gap: 12px; }
  b { color: var(--accent); }
  .track { position: relative; grid-column: 1 / -1; margin-top: -4px; overflow: hidden; }
  .track::before { content: ''; position: absolute; top: var(--bar); width: 100%; height: 6px; background: linear-gradient(-45deg, transparent 4px, var(--line) 4.5px); }
  progress, canvas { position: absolute; inset: 0; width: 100%; height: 100%; }
  progress { opacity: 0; }
</style>
