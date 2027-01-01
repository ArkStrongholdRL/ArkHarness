// Keep the revision bound to the visible frame. Never retry an ambiguous submission.
export async function connectHarness(token, port = 18761) {
  const socket = new WebSocket(`ws://127.0.0.1:${port}/ws`)
  let pending
  socket.onclose = () => pending?.reject(new Error('连接已断开，请重新连接并读取局面'))
  socket.onmessage = ({data}) => {
    const current = pending
    pending = null
    const reply = JSON.parse(data)
    if (reply.error && reply.status !== 'ended') current.reject(new Error(reply.error))
    else current.resolve(reply)
  }
  function exchange(data) {
    if (pending || socket.readyState !== WebSocket.OPEN) throw new Error('连接不可用或上一步尚未结束')
    return new Promise((resolve, reject) => {
      pending = {resolve, reject}
      socket.send(data)
    })
  }
  await new Promise((resolve, reject) => {
    socket.onopen = resolve
    socket.onerror = () => reject(new Error('无法连接本机 ArkHarness，请检查端口和来源'))
  })
  await exchange(token)
  return {
    close: () => socket.close(),
    async view() {
      const frame = await exchange(JSON.stringify({op: 'view'}))
      if (!frame.revision) return frame
      const revision = frame.revision
      const act = action => exchange(JSON.stringify({op: 'act', revision, steps: [{action}]}))
      // The same (t, fields) convention used by Stronghold Protocol gameActions.
      const request = (t, fields = {}) => {
        if (!t.startsWith('g.')) throw new Error('仅支持局内动作')
        return act({...fields, type: t.slice(2)})
      }
      return {...frame, act, request}
    },
  }
}
