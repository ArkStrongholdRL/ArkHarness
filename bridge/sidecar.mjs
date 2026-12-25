// Independent check of solo trades only. Core handles policy, layout and previews.
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';
import { readFileSync } from 'node:fs';
import { createInterface } from 'node:readline';

const soloLoadout = JSON.parse(readFileSync(new URL('./player_loadout_v3_1_2.json', import.meta.url)));

async function loadEngine(root) {
  const imp = (p) => import(pathToFileURL(resolve(root, p)).href);
  await imp('tools/versions/runtime.mjs');
  const [{ Match }, { VirtualScheduler }, { getData }, { defineBotStrategy }, { computeBonds }, pool] = await Promise.all([
    imp('server/match/Match.js'), imp('server/match/scheduler.js'), imp('server/data.js'),
    imp('server/match/botStrategyContract.js'), imp('server/match/bondsMeta.js'), imp('server/match/pool.js')]);
  const data = getData({ log: { warn() {}, error() {}, info() {} } });
  if (data.config.version?.id !== 'act3autochess@V3_1_2') throw new Error('Unsupported trade engine version');
  return { Match, VirtualScheduler, data, defineBotStrategy, computeBonds, pool };
}

function baseMatch(E) {
  const modeId = 'mode_single_20';
  const mode = E.data.config.modes[modeId];
  const sched = new E.VirtualScheduler();
  const idle = E.defineBotStrategy({ id: 'shadow', *prepBegin() { return null; }, *prepEnd() {} });
  const m = new E.Match({ roomCode: 'SHDW', mode: 'solo', difficulty: mode.difficulty, modeId,
    seats: [{ seat: 0, playerId: 'ai_0', name: 'shadow', isBot: true, connected: true }], seed: 1, data: E.data, scheduler: sched,
    botRehearsal: 0, botStrategy: idle, log: { info() {}, debug() {}, warn() {}, error() {} }, send: () => true, broadcast: () => {}, onEnd: () => {} });
  m.start();
  for (let g = 0; g < 1e5 && !(m.phase === 'PREP' && m.round >= 1); g++) if (!sched.runNext()) break;
  if (m.phase !== 'PREP') throw new Error(`shadow match did not reach a prep (${m.phase})`);
  return m;
}

function buildShadow(E, m, s, counters) {
  const M = s.match, S = s.self;
  const ps = m.players.get('ai_0');
  const gd = m.gd;
  m.round = M.round;
  m.stageId = M.stageId; m.stage = gd.stage(M.stageId);
  m.bossId = M.bossId ?? m.bossId; if (M.hiddenBossId) m.hiddenBossId = M.hiddenBossId;
  const inactive = new Set(gd.modeInactiveBonds ?? []);
  const disabled = Object.hasOwn(M, 'drawnDisabledBonds') ? M.drawnDisabledBonds : M.disabledBonds;
  m.disabledBonds = [...new Set((disabled ?? []).filter(id => !inactive.has(id)))].sort();
  // the match's pool follows its bans (Match.js: bannedChessForBonds over the drawn + static bonds)
  m.bannedChess = E.pool.bannedChessForBonds(gd, m.disabledBonds, m.staticInactiveBonds || []);
  m.pool = new E.pool.SharedPool(gd, { banned: m.bannedChess });
  if (Array.isArray(M.factions) && M.factions.length) m.factions = [...M.factions]; // 本局敌人 (match info panel)
  m.bondChoice = gd.isSolo && M.bondChoice
    ? { groups: M.bondChoice.groups.map((g) => [...g]), picked: M.bondChoice.picked }
    : null;
  m.sp = null;
  const boss = M.round === gd.bossRound || M.round === gd.hiddenRound;
  // No battle is simulated. Only the side of the boss field affects placement.
  m.wave = null;
  const players = S.deployField === 'bossRight' ? [null, ps.playerId] : [ps.playerId];
  m.bossWaves = boss ? [{ players, wave: null }] : null;
  if (S.diy && Object.keys(S.diy).length) ps.setDiy(S.diy, { allowBot: true });
  const bot = ps.isBot;
  ps.isBot = false;
  try {
    if (!ps.setLoadout(S.loadout ?? soloLoadout, S.ops ?? {})) throw new Error('Invalid solo 20 skill preset');
  } finally { ps.isBot = bot; }
  ps.lp = S.lp ?? ps.lp;
  ps.funds = S.funds ?? 0;
  // Simulate generic trade rules only. Observe command/commander rewards on screen.
  ps.bandId = null;
  ps.command = null;
  ps.commandMarks = [];
  ps.shop.level = S.shop?.level ?? ps.shop.level;
  if (Array.isArray(S.shop?.slots)) ps.shop.slots = S.shop.slots.map((sl) => (sl ? { kind: sl.kind, id: sl.id, basePrice: sl.price, frozen: !!sl.frozen, sold: !!sl.sold } : null));
  if (S.shop) { ps.shop.frozen = !!S.shop.frozen; ps.shop.freeRefreshes = S.shop.freeRefreshes || 0; }
  ps.deployCapBonus = (S.deployCap ?? gd.deployCap) - gd.deployCap; ps.deployCapMin = 0;
  ps.layers = Object.fromEntries((S.bonds || []).filter((b) => b.layers).map((b) => [b.bondId, b.layers]));
  ps.bounties = (S.bounties || []).map((b, i) => ({ id: `bounty:s${i}`, card: { ...b.card }, roundsLeft: b.roundsLeft ?? 1, chooser: ps.playerId }));
  let maxUid = 0;
  const itemPiece = (id) => ({ uid: ++maxUid + 1e6, kind: 'item', id, poolCopies: 0, boughtRound: m.round, meta: {} });
  const piece = (p) => {
    if (!p) return null;
    maxUid = Math.max(maxUid, p.uid);
    // boughtRound (track: the round we got it; unknown = an earlier round, never "fresh")
    const q = { uid: p.uid, kind: p.kind, id: p.id, poolCopies: 0, boughtRound: Number.isInteger(p.boughtRound) ? p.boughtRound : 0, meta: {} };
    if (p.kind === 'chess') {
      q.items = [];
      // The reconstructed piece bypasses onGain. Restore an unconditional, fixed resale price from the catalog.
      for (const id of ps.gd.chess(p.id)?.garrisonIds || []) {
        const trait = ps.gd.garrison(id);
        if (trait?.eventType === 'SERVER_GAIN' && trait.effectKey === 'SERVER_SELF_SELL_PRICE_FIXED'
            && !trait.bbStr?.conditionkey && Number.isFinite(trait.bb?.price)) {
          q.meta.sellPrice = trait.bb.price;
          q.meta.sellFixed = true;
        }
      }
    }
    if (p.kind === 'token') { q.count = p.count ?? 1; q.ownerUid = p.ownerUid; }
    if (p.dir) q.dir = p.dir;
    q._items = p.items || [];
    return q;
  };
  ps.hand = Array.from({ length: ps.hand.length }, (_, i) => piece(S.hand?.[i] || null));
  const tempLen = Math.max(ps.temp.length, (S.temp || []).length);
  ps.temp = Array.from({ length: tempLen }, (_, i) => piece(S.temp?.[i] || null));
  ps.board = new Map();
  for (const p of S.board || []) if (p) ps.board.set(`${p.row},${p.col}`, piece(p));
  for (const q of [...ps.hand, ...ps.temp, ...ps.board.values()]) if (q) { if (q.kind === 'chess') q.items = q._items.map(itemPiece); delete q._items; }
  m.uidSeq = Math.max(m.uidSeq, maxUid + 1e6 + 1000);
  ps._deployMap = null; ps._deployField = undefined;
  // solo pool: copies left = the initial stock − the copies we hold (an elite holds its merge count); shop cards take none
  for (const q of [...ps.hand, ...ps.temp, ...ps.board.values()]) {
    if (!q || q.kind !== 'chess') continue;
    const base = gd.baseIdOf(q.id);
    m.pool.take(base, gd.isGolden(q.id) ? gd.mergeCount(base) || 3 : 1, { overdraw: true });
  }
  // count bonuses written by effects: the screen's member count above what the pieces themselves count
  ps.bondCountBonus = {};
  if (counters) ps.counters = { ...counters };
  const own = E.computeBonds(ps.gd, ps);
  for (const b of S.bonds || []) { const d = (b.count || 0) - (own[b.bondId]?.count || 0); if (d > 0) ps.bondCountBonus[b.bondId] = d; }
  // The snapshot already holds these bonds. Report only subsequent changes.
  ps.bonds = E.computeBonds(ps.gd, ps);
  ps.recompute();
  return { m, ps };
}

function seatResult(ps) {
  const pc = (p) => (p ? { uid: p.uid, kind: p.kind, id: p.id, items: (p.items || []).map((x) => x.id),
    ...(p.kind === 'token' ? { ownerUid: p.ownerUid, count: p.count } : {}) } : null);
  return {
    board: [...ps.board.entries()].map(([k, p]) => { const [row, col] = k.split(',').map(Number); return { ...pc(p), row, col, dir: p.dir ?? 'RIGHT' }; }),
    hand: ps.hand.map(pc), temp: ps.temp.map(pc),
  };
}

// Project only common rules. Observe additional offers on the next
// preparation screen instead of guessing command progression.
function projectTrade({ m, ps }, { trade }) {
  ps.prepsEnded = m.round - 1;
  if (trade.mergeTile) {
    // Constrain the simulator's assumed merge order on this disposable seat.
    // The engine must still accept the chosen tile and perform the placement.
    const goldenId = ps.gd.goldenIdOf(ps.gd.baseIdOf(trade.id));
    const legal = ps._legal.bind(ps);
    ps._legal = (piece, r, c, owner) =>
      (piece.id !== goldenId || `${r},${c}` === trade.mergeTile) && legal(piece, r, c, owner);
  }
  const prices = () => ps.shop.slots.map(s => s && !s.sold ? ps.priceOf(s) : null);
  const before = prices();
  const freeBefore = ps.shop.freeRefreshes;
  const startingLayers = { ...ps.layers };
  let result;
  if (trade.name === 'sell') {
    result = ps.sell(trade.uid);
  } else if (trade.name === 'buy') {
    const card = ps.shop.slots[trade.slot];
    if (!card || card.id !== trade.id) throw new Error('Missing paid offer');
    // ScreenState carries the final price, including onPrice effects.
    const priceOf = ps.priceOf;
    ps.priceOf = function (s) { return s === card ? trade.price : priceOf.call(this, s); };
    try { result = ps.buy(trade.slot); } finally { ps.priceOf = priceOf; }
  } else if (trade.name === 'reward') {
    ps.offers = [{ slots: [{ kind: 'chess', id: trade.id, price: 0 }] }];
    result = ps.pickReward(0);
  } else throw new Error('Unsupported trade');
  if (!result?.ok || result.error) return { accepted: false };
  const shopChanged = prices().some((p, i) => p !== null && p !== before[i])
    || Object.entries(ps.layers).some(([id, n]) => n !== (startingLayers[id] ?? 0));
  const refreshCounters = Object.fromEntries(Object.entries(ps.counters)
    .filter(([k]) => k.endsWith(':SERVER_GAIN_FREE_REFRESH_UPGRADE_COUNT')));
  return { accepted: true, holdings: seatResult(ps), funds: ps.funds,
    freeGranted: ps.shop.freeRefreshes - freeBefore, refreshCounters,
    offers: ps.offers.length, shopChanged };
}

const engine = await loadEngine(process.argv[2]);
const out = (o) => process.stdout.write(JSON.stringify(o) + '\n');
for await (const line of createInterface({ input: process.stdin })) {
  let req;
  try {
    req = JSON.parse(line);
    if (req.op !== 'projectTrade' || req.state.config?.modeId !== 'mode_single_20') {
      throw new Error('Expected a solo trade');
    }
    const m = baseMatch(engine);
    let result;
    try {
      const seat = buildShadow(engine, m, req.state, req.refreshCounters);
      result = projectTrade(seat, req);
    } finally {
      m.dispose();
    }
    out({ id: req.id, ok: true, ...result });
  } catch (error) {
    out({ id: req?.id ?? null, ok: false, error: String(error.message).slice(0, 500) });
  }
}
