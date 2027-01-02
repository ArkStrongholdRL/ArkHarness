<script>
  const SHAPES = {
    play: '<path class="fill" d="M6.5 3 20.5 12 6.5 21z"/>',
    stop: '<path class="fill" d="M5 5h14v14H5z"/>',
    folder: '<path d="M2 19V5h7l3 3h10v11z"/>',
    resume: '<path d="M3 4v6h6"/><path d="M4.2 9.4A8.6 8.6 0 1 1 4.6 16M12 7v5l4 2"/>',
    link: '<path d="M3 4h18v13H3zM12 17v4M7 21h10"/>',
    log: '<path d="m3 5 7 7-7 7M12 19h9"/>',
    settings: '<path d="M2 5h20M2 12h20M2 19h20"/><circle class="fill" cx="8" cy="5" r="2.5"/><circle class="fill" cx="16" cy="12" r="2.5"/><circle class="fill" cx="10" cy="19" r="2.5"/>',
    download: '<path d="M12 3v12M6 10l6 6 6-6M4 21h16"/>',
    grip: '<path d="M5 8h14M5 12h14M5 16h14"/>',
    check: '<path d="m4 12 6 6L21 6"/>',
    refresh: '<path d="M18.5 6A8.8 8.8 0 1 0 20.8 12.8M19 1v6h-6"/>',
    signal: '<path d="M4 20v-4M9 20v-8M14 20V8M19 20V4"/>',
    copy: '<path d="M8 8h13v13H8zM16 8V3H3v13h5"/>',
    close: '<path d="m5 5 14 14M19 5 5 19"/>',
    chevron: '<path d="m5 9 7 7 7-7"/>',
    external: '<path d="M14 4h6v6M20 4l-9 9M17 14v6H4V7h6"/>',
    MCP: '<path d="M12 5 5 18h14z"/><circle class="fill" cx="12" cy="5" r="2.75"/><circle class="fill" cx="5" cy="18" r="2.75"/><circle class="fill" cx="19" cy="18" r="2.75"/>',
  }
  let { name, size = 18 } = $props()
</script>

<svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">{@html SHAPES[name]}</svg>

<style>
  svg { flex: none; fill: none; stroke: currentColor; stroke-width: 1.75; stroke-linejoin: round; stroke-linecap: round; }
  svg :global(.fill) { fill: currentColor; stroke: none; }
</style>
