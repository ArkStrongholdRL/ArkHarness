import { invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'

export default {
  init: () => invoke('init'),
  listen: (f) => listen('match', (event) => f(event.payload)),
  ready: (error = null) => invoke('ready', { error }),
  devices: () => invoke('devices'),
  elevate: () => invoke('elevate'),
  saved: (model) => invoke('saved', { model }),
  start: (flag, selection) => invoke('start', { flag, selection }),
  stop: () => invoke('stop'),
  checkUpdate: (token = null) => invoke('check_update', { token }),
  open: (what) => invoke('open', { what }),
}
