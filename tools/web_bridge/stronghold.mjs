// Opt-in entry for a dedicated Stronghold Protocol 0.4.2 tab, before normal network boot.
import { connectHarness } from './client.mjs'

function project(frame) {
  const {config, match, self} = frame.state
  const playerId = self.playerId ?? 'ai_0'
  const phase = {bondGroup:'INFO_CHECK', commander:'BAND_DRAFT',
    card:'SP_DRAFT', prep:'PREP', reward:'PREP'}[frame.screen]
  if (!phase) return null
  const piece = p => p && ({...p, items:(p.items ?? []).map(id => typeof id === 'string' ? {id} : id)})
  const own = {...self, playerId, ready:false, hand:(self.hand ?? []).map(piece),
    board:(self.board ?? []).map(piece), temp:(self.temp ?? []).map(piece)}
  const pub = {...config, ...match, phase, round:frame.round,
    players:[{playerId, name:'ArkHarness', lp:self.lp, boardCount:own.board.length, ready:false}],
    fields:[], setupRevision:0}
  if (phase === 'SP_DRAFT') pub.sp = {...match.sp, turn:playerId, picks:{}}
  if (phase === 'BAND_DRAFT') pub.draft = {turn:playerId, order:[playerId], picks:{}}
  return {
    session:{entered:true}, me:{playerId, name:'ArkHarness'},
    room:{inMatch:true, mode:config.modeId?.includes('_multi_') ? 'coop' : 'solo'},
    match:{public:pub, private:own, field:null, battle:null, result:null, peek:null},
  }
}

export async function attachHarness({net, store, token, port, onFrame, onError}) {
  if (net.status !== 'idle' || store.get().session.entered)
    throw new Error('请在未连接网页服的独立页面中启动')
  const client = await connectHarness(token, port)
  if (net.status !== 'idle' || store.get().session.entered) {
    client.close()
    throw new Error('连接期间网页服已启动')
  }
  let closed = false, current, reading = false, sending = false
  function close() {
    closed = true
    current = null
    client.close()
    // Keep requests blocked until reload. Never send a late intent to the web server.
  }
  async function read() {
    if (closed || reading || sending) return
    reading = true
    current = null
    try {
      while (!closed) {
        const frame = await client.view()
        if (closed) return
        if (frame.revision) {
          const snapshot = project(frame)
          current = frame
          if (snapshot) store.set(snapshot)
          else store.patch('match', {public:null, private:null})
          onFrame(frame)
          return
        }
        onFrame(frame)
        if (frame.status === 'ended') return close()
        if (!['starting','waiting'].includes(frame.status)) return
      }
    } catch (error) {
      if (!closed) onError(error)
    } finally {
      reading = false
    }
  }
  async function act(send) {
    if (!current || closed || sending || reading) throw new Error('请等待可操作局面')
    const frame = current
    current = null
    sending = true
    try {
      const result = await send(frame)
      if (!result.accepted) throw new Error('决策未接收，请重新读取')
    } catch (error) {
      sending = false
      onError(error)
      throw error
    }
    sending = false
    void read()
    return {accepted:true}
  }
  net.request = (type, fields) => act(frame => frame.request(type, fields))
  return {read, close, choose: (frame, item) => {
    if (current !== frame) throw new Error('局面已过期，请重新获取')
    return act(f => f.act(item.action))
  }}
}
