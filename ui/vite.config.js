import { svelte } from '@sveltejs/vite-plugin-svelte'
import { defineConfig } from 'vite'

// Built into assets/, so it ships as ui/ next to resource/ and stays hot-patchable.
export default defineConfig({
  base: './',
  plugins: [svelte()],
  build: { outDir: '../assets/ui', emptyOutDir: true },
})
