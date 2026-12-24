import { mount } from 'svelte'
import App from './App.svelte'
import './app.css'

const start = () => mount(App, { target: document.getElementById('app') })
// pywebview injects an empty api object first and fills it in later.
if (window.pywebview?.api?.init) start()
else window.addEventListener('pywebviewready', start, { once: true })
