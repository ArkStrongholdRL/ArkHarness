import { mount } from 'svelte'
import App from './App.svelte'
import './app.css'

const start = () => mount(App, { target: document.getElementById('app') })
if (window.pywebview?.api) start()
else window.addEventListener('pywebviewready', start, { once: true })
