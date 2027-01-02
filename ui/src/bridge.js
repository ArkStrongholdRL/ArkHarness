import mock from './mock.js'
import tauri from './tauri.js'

// The only file that knows which shell runs the page. In a plain browser the page plays recorded data.
//
// Calls:  init, listen(f), ready(error), devices, elevate(flag, selection) (Windows), start(flag, selection), stop, saved(model, multi), hints(), see(id), checkUpdate(token, beta), components(action, key), restart(), open(what)
// Events: { kind: 'state', running, probing, stopping, status, error }
//         { kind: 'report', name, error }
//         { kind: 'progress', message, percent }                  percent is null when the length is unknown
//         { kind: 'facts', round, funds, band, bond, enemies }   only the fields that changed
//         { kind: 'line', time, text, tag }                       tag: '', 'accent', 'error', 'round'
//         { kind: 'decision', hp, level, bonds: [{ name, count, tier, layers }], winProb, options: [{ label, prob, chosen }] }
//                                                                 winProb is null when the model has none, prob likewise
//         { kind: 'forecast', round, loss, hp }
//         { kind: 'room', status, code, key }   the room on the web page: 'open' waits for the player to type both, 'paired', 'closed'
export const bridge = window.__TAURI_INTERNALS__ ? tauri : mock
