import { invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'

export default {
  init: () => invoke('init'),
  listen: (f) => listen('match', (event) => f(event.payload)),
  ready: (error = null) => invoke('ready', { error }),
  devices: () => invoke('devices'),
  elevate: (flag, selection) => invoke('elevate', { flag, selection }),
  saved: (model, multi) => invoke('saved', { model, multi }),
  hints: () => invoke('hints'),
  see: (id) => invoke('see', { id }),
  start: (flag, selection) => invoke('start', { flag, selection }),
  stop: () => invoke('stop'),
  restart: () => invoke('restart'),
  components: (action, key) => invoke('components', { action, key }),
  checkUpdate: (token = null, beta = null) => invoke('check_update', { token, beta }),
  open: (what) => invoke('open', { what }),
}
