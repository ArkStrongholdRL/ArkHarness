// Node sidecar of the live harness (GOAL-live C): legacy layout and equipment on a shadow engine match built from a
// ScreenState, until our own layout / equipment models replace the `layout` and `equip` requests.
//
// stdio, one JSON object per line; every response echoes `id`; errors are {"id", "ok": false, "error"}.
//   {"id", "op": "layout", "state", "final"?: bool}   bot.js arrangeSteps (its selfPlan inside; final: the last arrangement)
//   {"id", "op": "equip",  "state"}                   bot.js equipItems only (not the botUseCommand it wraps in production)
//   {"id", "op": "end",    "state", "command"?}       the P7 END flow (env.mjs LAYOUT_ONLY → botPrep.js): arrange, equip,
//                                                    the battle-mark command Python decided (B4: {effectId, target}),
//                                                    final arrange. resolveTemp and Ready stay with Python (they run after it).
//   {"id", "op": "selfPlan", "state"}                 bot.js selfPlan at the START of a prep (env.mjs startOfPrepOnce): legacy's
//                                                    own focus bond → {"ok", "botSelf": {round, focus} | null}; the harness keeps
//                                                    it and sends it back as `self.botSelf` with the END requests of that prep
//   {"id", "op": "tail", "state", "ops"}             after Python's resolveTemp (`ops`, applied on the shadow): legacy's
//                                                    prepEnd step `if no free hand slot: freeHandSlot` (bot.js; sells the weakest)
//   {"id", "op": "preview", "round", "bossId", "kinds", "bounties"?, "factions"?}
//                                                    bridge/preview.mjs previewFromKinds (match 'set'): the round's full preview
//                                                    {"ok", "preview": [{enemyKey, count, gate, fly, elite, boss, t, source}], "approx"}
//   {"id", "op": "killChance", "state", "card"}       bridge/bounty.mjs
// layout / equip / end answer {"ok": true, "ops": [...], "board": [...], "hand": [...], "temp": [...]}:
//   ops in the order made, the executor's operations: {op:'move', uid, from, to:[row,col], dir} | {op:'bench', uid, idx}
//   | {op:'equip', item, target} | {op:'sell', uid} | {op:'destroy', uid} | {op:'command', effectId, target};
//   board = the final board in the engine's Map order [{uid, kind, id, row, col, dir, items}].
//
// The state is a ScreenState (bridge/screen.mjs fromEngine) plus the self-tracked `self.bounties` ([{card:{enemyKey,
// count}}]) and `self.commandMarks`, and the account's 自选编队 picks `self.diy` (config); summons carry `ownerUid`. The wave is rebuilt from the preview's enemy kinds
// (bridge/preview.mjs). P7's training conditions: solo mode_single_20, botRehearsal 0, natPlan 'order' advisor plan.
//
//   node bridge/sidecar.mjs [engine-root]
import { fileURLToPath, pathToFileURL } from 'node:url';
import { isAbsolute, resolve } from 'node:path';
import { existsSync, readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { createInterface } from 'node:readline';
import { previewForScreen } from './preview.mjs';
import { killChance } from './bounty.mjs';
import { chooseNormalLayout } from './normal_layout.mjs';
import { chooseLiveLeaderLayout, LIVE_BOSS10_BUDGET } from './leader_rule_layout.mjs';
import { chooseNormalRuleLayout, hardSafeProjectedBoard, normalRuleBot, NORMAL_RULE_VERSION } from './normal_rule_layout.mjs';
import { chooseFixedNormalLayout } from './fixed_roster_layout.mjs';
import * as rules from './normal_rule_generator.mjs';
import * as egirRules from './normal_rule_egir.mjs';
import { applyLiveNormalEnemyScale, applyRegulation20EnemyScale } from './live_normal_enemy_scale.mjs';
import { applyLiveBossHp } from './live_boss_hp.mjs';
import { retreatPlans } from './retreat_layout.mjs';
import { cannonBlastTiles, cannonCoverPlan } from './salt_cannon_layout.mjs';
import { loadDynamicUpper } from './dynamic_upper.mjs';
import { fromEngine, matchBondSets } from './screen.mjs';
import { trainedLoadout, trainedSquad } from './alpha_loadout.mjs';

const soloLoadout = JSON.parse(readFileSync(new URL('./player_loadout_v3_1_1.json', import.meta.url)));
const soloTiles = JSON.parse(readFileSync(new URL('./normal-calibrations.json', import.meta.url)));
const solo20 = gd => gd.modeId === 'mode_single_20' && gd.raw.config.version?.id === 'act3autochess@V3_1_1';

const NAT_ORDER = ['ursusShip', 'lethaniaShip'];
const DIRECT_VERSION = 'act3autochess@V3_1_1';
const TRAINING_REHEARSAL = ['rehearse', 'xRehearseForTraining', 'rehearseCandidatesForTraining'];
const DIRECT_MODEL_HASHES = new Set([
  '2c913022bc519e7e26646395d1bcec0eda0daf741bdcadcb5af66d31dc508018',
  '20bdb1eb5651bceaab7396aa31e04b7146300808e4652e1c2d700ef4c1c1d8b6',
]);

const sha256 = (path) => createHash('sha256').update(readFileSync(path)).digest('hex');

async function loadDirect(data, bot) {
  const modelPath = process.env.ARK_DIRECT_ROLLOUT_MODEL;
  if (!modelPath) {
    if (process.env.ARK_ASSERT_ZERO_REHEARSAL === '1') throw new Error('Zero-rehearsal assertion requires a direct rollout model');
    return null;
  }
  if (!isAbsolute(modelPath)) throw new Error('ARK_DIRECT_ROLLOUT_MODEL must be an absolute path');
  const hash = sha256(modelPath);
  if (!DIRECT_MODEL_HASHES.has(hash)) throw new Error(`Unrecognized direct rollout model SHA-256: ${hash}`);
  if (data.config.version?.id !== DIRECT_VERSION || typeof bot.normalTrainingPlacement !== 'function'
    || typeof bot.xPlaceProblemForTraining !== 'function') {
    throw new Error(`Direct rollout requires ${DIRECT_VERSION} with the training placement exports`);
  }
  process.env.ARK_HARNESS_ROOT ??= resolve(fileURLToPath(new URL('..', import.meta.url)));
  const modulePath = resolve(process.env.ARK_DIRECT_ROLLOUT_MODULE ??
    resolve(process.env.ARK_HARNESS_ROOT, 'integrations/spenv_act3/boss9_distill/direct/rollout.mjs'));
  const { chooseDirectNormal } = await import(pathToFileURL(modulePath).href);
  if (typeof chooseDirectNormal !== 'function') throw new Error('Direct rollout module lacks chooseDirectNormal');
  return { choose: chooseDirectNormal, model: { path: modelPath, sha256: hash, module: modulePath } };
}

function isUpperEquipment(item) {
  if (item?.itemType !== 'EQUIP') return false;
  const keys = (item.buffs || []).map((buff) => buff.key);
  return !!(item.kind?.startsWith('consume_on_equip') || item.giveBondId != null || item.canGiveBond ||
    keys.some((key) => /^(equip_round_start_upgrade_char|use_equip_upgrade_char|char_chess_transformation_equip|equip_use_change_bond)$/.test(key) ||
      /another|merge|combination/.test(key)));
}

/** Load the engine modules the shadow needs (act3 data version first). */
export async function loadEngine(root = 'E:/ArkHarness-engine/sp-label') {
  const imp = (p) => import(pathToFileURL(`${resolve(root)}/${p}`).href);
  if (!process.argv.includes('--version')) {
    process.argv.push('--version', process.env.ARK_ENGINE_VERSION || 'act3autochess@V3_1');
  }
  await imp('tools/versions/runtime.mjs');
  const [{ Match }, { VirtualScheduler }, { getData, versionDataDir }, { defineBotStrategy }, bot, waves, { computeBonds, pieceBonds }, pool] = await Promise.all([
    imp('server/match/Match.js'), imp('server/match/scheduler.js'), imp('server/data.js'), imp('server/match/botStrategyContract.js'),
    imp('server/match/bot.js'), imp('server/match/waves.js'), imp('server/match/bondsMeta.js'), imp('server/match/pool.js')]);
  const data = getData({ log: { warn() {}, error() {}, info() {} } });
  const { createRng, deriveSeed } = await imp('server/sim/rng.js');
  const { BLOCK_RADIUS_SQ, COLS: simCols } = await imp('server/sim/constants.js');
  const { bodyKeys, normHitArea } = await imp('server/sim/body.js');
  const { GameData } = await imp('server/match/gamedata.js');
  const board = await imp('server/match/board.js');
  // A checkout keeps it under assets/; a release package keeps it at the root.
  const nested = new URL('../assets/data/wave_tables.json', import.meta.url);
  const tables = JSON.parse(readFileSync(existsSync(nested) ? nested : new URL('../data/wave_tables.json', import.meta.url)));
  const { resolveProfile } = await imp('server/sim/professions.js');
  const { layerGainRoom } = await imp('shared/constants.js');
  const ruleBot = normalRuleBot(bot, board, deriveSeed, resolveProfile, pieceBonds, layerGainRoom);
  const direct = await loadDirect(data, ruleBot);
  const enginePath = resolve(root);
  const dataPack = versionDataDir?.(data.config.version?.id) ?? null;
  return { Match, VirtualScheduler, data, defineBotStrategy, bot, ruleBot, direct, enginePath, dataPack, board, waves, tables, computeBonds, pool, createRng, deriveSeed, GameData, BLOCK_RADIUS_SQ, bodyKeys, normHitArea, simCols };
}

function liveMode(E, id = 'mode_single_20') {
  const mode = E.data.config.modes[id];
  if (!mode || !['SINGLE', 'MULTI'].includes(mode.type)) throw new Error(`unknown live mode ${id}`);
  return mode;
}

/** The natPlan advisor plan P7 trained with (env.mjs ~822): P = first of NAT_ORDER the picked group makes playable. */
export function installPlan(m, policyPlan = null) {
  m.externalAI = { close() {}, observe() {}, receive() {}, journalConfig() { return {}; }, teamFor() { return null; }, battleFor() { return null; },
    inflight: new Set(), waitForIdle: async () => {},
    planFor: () => {
      if ((m.bondChoice && m.bondChoice.picked === null) || (m.round || 0) < 1) return null;
      const gd = m.gd, pl = gd.bondIds.filter((b) => gd.bond(b)?.isCore && (!gd.regulationBondDraw || m.bondPlayable(b)));
      const P = policyPlan ? policyPlan.P : NAT_ORDER.find((b) => pl.includes(b));
      if (Array.isArray(policyPlan?.S)) {
        const priority = m.round <= 6 ? 2 : 5;
        return P && pl.includes(P) ? { bonds: [{ id: P, priority },
          ...policyPlan.S.map((id) => ({ id, priority: Math.max(1, priority - 2) }))] } : null;
      }
      return P ? { bonds: [{ id: P, priority: 5 },
        ...(policyPlan?.S ? [{ id: policyPlan.S, priority: 1 }] : [])] } : null;
    } };
}

/** A fresh solo match at its first prep, with a seat whose prep hooks do nothing (the shadow writes everything itself). */
function baseMatch(E, seed, modeId) {
  const sched = new E.VirtualScheduler();
  const idle = E.defineBotStrategy({ id: 'shadow', *prepBegin() { return null; }, *prepEnd() {} });
  const mode = liveMode(E, modeId);
  const m = new E.Match({ roomCode: 'SHDW', mode: mode.type === 'MULTI' ? 'coop' : 'solo', difficulty: mode.difficulty, modeId: mode.modeId,
    seats: [{ seat: 0, playerId: 'ai_0', name: 'shadow', isBot: true, connected: true }], seed, data: E.data, scheduler: sched,
    botRehearsal: 0, botStrategy: idle, log: { info() {}, debug() {}, warn() {}, error() {} }, send: () => true, broadcast: () => {}, onEnd: () => {} });
  m.start();
  for (let g = 0; g < 1e5 && !(m.phase === 'PREP' && m.round >= 1); g++) if (!sched.runNext()) break;
  if (m.phase !== 'PREP') throw new Error(`shadow match did not reach a prep (${m.phase})`);
  return m;
}

/**
 * Shadow match + seat for ScreenState `s`. opts.wave / opts.bossWave: the wave object to use (parity: the real one);
 * default: rebuilt from the preview kinds. opts.rng: an rngBots stream to use (parity: a clone of the real one).
 */
export function buildShadow(E, s, opts = {}) {
  const M = s.match, S = s.self;
  const m = baseMatch(E, opts.seed ?? 1, s.config?.modeId ?? undefined);
  const ps = m.players.get('ai_0');
  const gd = m.gd;
  m.round = M.round;
  m.stageId = M.stageId; m.stage = gd.stage(M.stageId);
  m.bossId = M.bossId ?? m.bossId; if (M.hiddenBossId) m.hiddenBossId = M.hiddenBossId;
  const bossCalibration = applyLiveBossHp(gd, M.round);
  m.disabledBonds = matchBondSets(M, gd).drawnDisabledBonds ?? [];
  // the match's pool follows its bans (Match.js: bannedChessForBonds over the drawn + static bonds)
  m.bannedChess = E.pool.bannedChessForBonds(gd, m.disabledBonds, m.staticInactiveBonds || []);
  m.pool = new E.pool.SharedPool(gd, { banned: m.bannedChess });
  if (Array.isArray(M.factions) && M.factions.length) m.factions = [...M.factions]; // 本局敌人 (match info panel)
  m.bondChoice = gd.isSolo && M.bondChoice
    ? { groups: M.bondChoice.groups.map((g) => [...g]), picked: M.bondChoice.picked }
    : null;
  m.sp = null;
  const boss = M.round === gd.bossRound || M.round === gd.hiddenRound;
  const enemyCalibration = applyRegulation20EnemyScale(gd, M.round) ?? opts.applyEnemyScale?.(gd, M.round);
  let wave = opts.wave ?? null;
  if (!wave && !(opts.encodingOnly && !S.nextEnemies?.length)) {
    const input = { round: M.round, bossId: M.round === gd.hiddenRound ? (M.hiddenBossId || m.hiddenBossId) : M.bossId,
      kinds: (S.nextEnemies || []).map((e) => e.enemyKey), factions: M.factions || null,
      bounties: S.bounties || null, match: 'set' };
    wave = previewForScreen(E.waves, gd, input).wave;
    if (!wave && !opts.encodingOnly) throw new Error(`wave not rebuilt for round ${M.round} (${(S.nextEnemies || []).map((e) => e.enemyKey).join(',')})`);
  }
  if (boss) {
    const players = S.deployField === 'bossRight' ? [null, ps.playerId] : [ps.playerId];
    m.wave = null;
    m.bossWaves = [{ players, wave }];
  } else { m.wave = wave; m.bossWaves = null; }
  // seat; 自选编队 first (setDiy makes ps.gd the seat's own data view): the account's picks, config (GOAL-live §6 item 2)
  if (S.diy && Object.keys(S.diy).length) ps.setDiy(S.diy, { allowBot: true });
  if (solo20(gd)) {
    const bot = ps.isBot;
    ps.isBot = false;
    try {
      if (!ps.setLoadout(S.loadout ?? opts.loadout ?? soloLoadout, S.ops ?? {})) throw new Error('Invalid solo 20 skill preset');
    } finally { ps.isBot = bot; }
  }
  ps.lp = S.lp ?? ps.lp; ps.funds = S.funds ?? 0; ps.bandId = S.bandId ?? ps.bandId;
  ps.shop.level = S.shop?.level ?? ps.shop.level;
  if (Array.isArray(S.shop?.slots)) ps.shop.slots = S.shop.slots.map((sl) => (sl ? { kind: sl.kind, id: sl.id, basePrice: sl.price, frozen: !!sl.frozen, sold: !!sl.sold } : null));
  if (S.shop) { ps.shop.frozen = !!S.shop.frozen; ps.shop.freeRefreshes = S.shop.freeRefreshes || 0; }
  ps.deployCapBonus = (S.deployCap ?? gd.deployCap) - gd.deployCap; ps.deployCapMin = 0;
  ps.layers = Object.fromEntries((S.bonds || []).filter((b) => b.layers).map((b) => [b.bondId, b.layers]));
  ps.bounties = (S.bounties || []).map((b, i) => ({ id: `bounty:s${i}`, card: { ...b.card }, roundsLeft: b.roundsLeft ?? 1, chooser: ps.playerId }));
  if (S.command !== undefined) ps.command = S.command ? structuredClone(S.command) : null;
  if (S.commandMarks) ps.commandMarks = structuredClone(S.commandMarks);
  if (opts.genericTrade) {
    ps.bandId = null;
    ps.command = null;
    ps.commandMarks = [];
  }
  if (S.pagerSeat !== undefined && S.pagerSeat !== null) ps._botPager = S.pagerSeat;
  if (S.botSelf && S.botSelf.focus) ps._botSelf = { round: S.botSelf.round, plan: Object.freeze({ bonds: Object.freeze([Object.freeze({ id: S.botSelf.focus, priority: 5 })]) }) };
  if (Array.isArray(S.seenUids)) ps._botSeenUids = new Set(S.seenUids); // track: the pieces held when our last END ran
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
  if (Number.isInteger(opts.uidSeq)) m.uidSeq = opts.uidSeq; // parity: new pieces get the uids the real match gives
  ps._deployMap = null; ps._deployField = undefined;
  // solo pool: copies left = the initial stock − the copies we hold (an elite holds its merge count); shop cards take none
  for (const q of [...ps.hand, ...ps.temp, ...ps.board.values()]) {
    if (!q || q.kind !== 'chess') continue;
    const base = gd.baseIdOf(q.id);
    m.pool.take(base, gd.isGolden(q.id) ? gd.mergeCount(base) || 3 : 1, { overdraw: true });
  }
  // count bonuses written by effects: the screen's member count above what the pieces themselves count
  ps.bondCountBonus = {};
  if (opts.counters) ps.counters = { ...opts.counters };
  const own = E.computeBonds(ps.gd, ps);
  for (const b of S.bonds || []) { const d = (b.count || 0) - (own[b.bondId]?.count || 0); if (d > 0) ps.bondCountBonus[b.bondId] = d; }
  installPlan(m, S.policyPlan ?? (s.config?.dynamicUpperPolicy ? { P: null, S: [] } : null));
  if (opts.rng) m.rngBots = opts.rng;
  // The snapshot already holds these bonds. Report only subsequent changes.
  ps.bonds = E.computeBonds(ps.gd, ps);
  ps.recompute();
  return { m, ps, enemyCalibration, bossCalibration };
}

/** Record the seat's successful mutations (the executor's operations) while `fn` runs. */
function recording(ps, fn) {
  const ops = [];
  const where = (uid) => { const l = ps.find(uid); return l ? (l.area === 'board' ? { area: 'board', key: l.key } : { area: l.area, idx: l.idx }) : null; };
  const wrap = (name, make) => { const f = ps[name]; ps[name] = function (...a) { const before = make.pre?.(...a); const r = f.apply(this, a); if (r && r.ok !== false && !r.error) { const op = make.op(before, ...a); if (op) ops.push(op); } return r; }; return f; };
  const orig = {
    move: wrap('move', { pre: (uid) => where(uid), op: (from, uid, to, dir) => (to?.area === 'board'
      ? { op: 'move', uid, from, to: [to.row, to.col], dir: ps.find(uid)?.piece?.dir ?? dir ?? null }
      : { op: 'bench', uid, from, idx: to?.idx ?? null }) }),
    equip: wrap('equip', { pre: (item, target) => ({ itemFrom: where(item), targetFrom: where(target) }),
      op: (at, item, target, replace) => ({ op: 'equip', item, target, ...at, ...(replace != null ? { replace } : {}) }) }),
    sell: wrap('sell', { pre: (uid) => where(uid), op: (from, uid) => ({ op: 'sell', uid, from }) }),
    destroy: wrap('destroy', { pre: (uid) => where(uid), op: (from, uid) => ({ op: 'destroy', uid, from }) }),
    useCommand: wrap('useCommand', { op: (_, effectId, target) => ({ op: 'command', effectId, target }) }),
  };
  try { fn(); } finally { for (const [k, f] of Object.entries(orig)) ps[k] = f; }
  return ops;
}

export function seatResult(ps) {
  const pc = (p) => (p ? { uid: p.uid, kind: p.kind, id: p.id, items: (p.items || []).map((x) => x.id),
    ...(p.kind === 'token' ? { ownerUid: p.ownerUid, count: p.count } : {}) } : null);
  return {
    board: [...ps.board.entries()].map(([k, p]) => { const [row, col] = k.split(',').map(Number); return { ...pc(p), row, col, dir: p.dir ?? 'RIGHT' }; }),
    hand: ps.hand.map(pc), temp: ps.temp.map(pc),
  };
}

/** Python's own operations (resolveTemp) on the shadow, by uid; not recorded as ours. */
function applyOps(ps, ops) {
  for (const o of ops) {
    try {
      if (o.op === 'sell') ps.sell(o.uid); else if (o.op === 'destroy') ps.destroy(o.uid);
      else if (o.op === 'stow') ps.move(o.uid, { area: o.area, idx: o.idx });
    } catch { /* a refused op: the engine refuses it live too */ }
  }
}

/** Run one request's legacy steps on a built shadow. */
export function runOp(E, { m, ps, enemyCalibration, bossCalibration }, op, req = {}) {
  if (op === 'leaderLayout' || op === 'leaderBoss9') {
    const result = chooseLiveLeaderLayout(E, m, ps, req, op === 'leaderBoss9');
    return { ...result, ...(bossCalibration && { bossCalibration }), ...(enemyCalibration && { enemyCalibration }) };
  }
  const direct = op === 'end' && req.normalLayout && m.wave && E.direct;
  if (!direct) return runStepsForOp(E, m, ps, enemyCalibration, op, req);
  if (req.normalLayout.forceRightIds?.length) throw new Error('Direct normal layout does not support forceRightIds');
  const budget = m.botRehearsal;
  const guarded = new Map();
  let attempted;
  const reject = (method) => () => {
    attempted = method;
    throw new Error(`Zero-rehearsal violation: ${method}`);
  };
  m.botRehearsal = 0;
  try {
    for (const method of ['newBattle', 'delegateRehearsal', 'poolRehearsal']) {
      if (typeof m[method] !== 'function') continue;
      guarded.set(method, Object.getOwnPropertyDescriptor(m, method));
      m[method] = reject(method);
    }
    const ruleBot = { ...E.ruleBot };
    for (const method of TRAINING_REHEARSAL) {
      if (typeof ruleBot[method] === 'function') ruleBot[method] = reject(method);
    }
    const result = runStepsForOp({ ...E, ruleBot }, m, ps, enemyCalibration, op, req, direct);
    if (attempted) throw new Error(`Zero-rehearsal violation: ${attempted}`);
    if (result.normalLayout) result.normalLayout.rehearsalCalls = 0;
    return result;
  } finally {
    for (const [method, descriptor] of guarded) {
      if (descriptor) Object.defineProperty(m, method, descriptor);
      else delete m[method];
    }
    m.botRehearsal = budget;
  }
}

// Search the projected end-of-prep roster. Every rehearsal starts with the same
// inventory, counters and observed wave, even after the search changes ps.board.
function fixedRoster(E, m, ps, tiles = soloTiles[m.stageId]) {
  const started = performance.now();
  const state = fromEngine(m, ps);
  Object.assign(state.self, seatResult(ps), {
    bounties: ps.bounties, commandMarks: ps.commandMarks, diy: ps.privateView().diy,
    loadout: ps.loadout, ops: ps.ops, policyPlan: m.policyPlan,
    botSelf: { round: m.round, focus: ps._upperPrimary ?? ps._botSelf?.plan?.bonds?.[0]?.id },
  });
  const counters = { ...ps.counters };
  const fork = () => {
    const shadow = buildShadow(E, state, { wave: m.wave, counters });
    shadow.ps.prepsEnded = m.round - 1;
    shadow.ps.standIns = [...(ps.standIns ?? [])];
    shadow.ps._standInSet = new Set(shadow.ps.standIns);
    return shadow;
  };
  const allowed = new Set(tiles.map(tile => tile.join(',')));
  const calibrated = (soloTiles[m.stageId] ?? tiles).filter(tile => allowed.has(tile.join(',')));
  const previous = process.env.ARK_PLACE_CAP;
  process.env.ARK_PLACE_CAP = 'ps';
  try {
    const report = chooseFixedNormalLayout({ bot: E.ruleBot, m, ps, rules, egirRules, calibrated, fork,
      policy: { NORMAL_RULE_VERSION, chooseNormalRuleLayout }, createRng: E.createRng, deriveSeed: E.deriveSeed });
    report.fallbackAllowed ??= hardSafeProjectedBoard(E.ruleBot, m, ps, undefined, calibrated);
    return { ...report, ms: Math.round(performance.now() - started) };
  } finally {
    if (previous === undefined) delete process.env.ARK_PLACE_CAP;
    else process.env.ARK_PLACE_CAP = previous;
  }
}

function runStepsForOp(E, m, ps, enemyCalibration, op, req, direct) {
  if (op === 'validateSummon') {
    const { uid, ownerUid, to: [row, col], dir } = req;
    const loc = ps.find(uid);
    const owner = ps.find(ownerUid);
    const token = loc?.piece.kind === 'token' ? ps.gd.token(loc.piece.id) : null;
    if (loc?.area !== 'hand' || loc.piece.kind !== 'token' || loc.piece.ownerUid !== ownerUid
        || owner?.area !== 'board' || owner.piece.kind !== 'chess' || !token?.placeable
        || !token.owners?.includes(owner.piece.id) || ps.board.has(`${row},${col}`)) {
      return { ok: true, legal: false, reason: 'Summon, deployed owner or empty tile did not match' };
    }
    const result = ps.move(uid, { area: 'board', row, col }, dir);
    return { ok: true, legal: result?.ok === true, reason: result?.error ?? null };
  }
  const { bot } = E;
  const equip = () => {
    if (!req.state?.config?.upperEquipPolicy) return bot.equipItems(m, ps);
    const itemCards = ps.itemCards;
    const ownItemCards = Object.getOwnPropertyDescriptor(ps, 'itemCards');
    const upperEquipment = req.upperEquipment ?? isUpperEquipment;
    ps.itemCards = function () {
      return itemCards.call(this).filter((item) => !upperEquipment(ps.gd.item(item.id)));
    };
    try {
      bot.equipItems(m, ps);
    } finally {
      if (ownItemCards) Object.defineProperty(ps, 'itemCards', ownItemCards);
      else delete ps.itemCards;
    }
  };
  const liveBoard = req.normalLayout && new Map([...ps.board].map(([tile, piece]) =>
    [piece.uid, { tile, dir: piece.dir ?? 'RIGHT' }]));
  const engineRehearsal = !direct && op === 'end' && req.normalLayout && m.wave
    && typeof bot.xPlaceProblemForTraining !== 'function';
  const cannonTiles = engineRehearsal ? cannonBlastTiles(m, E.board) : new Set();
  const cannonField = cannonTiles.size > 0;
  let rehearsalReport;
  const arrangeFinal = () => {
    addRearBondTraits(bot, m, ps);
    if (!engineRehearsal) {
      bot.runSteps(bot.arrangeSteps(m, ps, { final: true }));
      return;
    }
    const start = performance.now();
    const budget = m.botRehearsal;
    const createBattle = m.newBattle;
    const candidates = [];
    let retreatProposals = 0;
    let cannonChoice;
    m.botRehearsal = 8;
    m.newBattle = function (...args) {
      const candidate = args[1]?.preview ? { leaks: null, deaths: null } : null;
      if (candidate) candidates.push(candidate);
      const battle = createBattle.apply(this, args);
      if (candidate) {
        const result = battle.result;
        battle.result = function (...resultArgs) {
          const outcome = result.apply(this, resultArgs);
          const seat = outcome?.perPlayer?.[ps.playerId];
          if (this.finished && seat && !outcome.synthetic && !outcome.errors) {
            candidate.leaks = (seat.leaked || []).filter((leak) => leak && leak.counted !== false).length;
            candidate.deaths = seat.deaths ?? null;
          }
          return outcome;
        };
        if (cannonField) {
          candidate.cannonDeaths = 0;
          candidate.cannonDamage = 0;
          const dealDamage = battle.dealDamage;
          battle.dealDamage = function (packet) {
            const target = packet.target;
            if (packet.source?.defId !== 'trap_196_cnnon' || target?.side !== 'ally' || !target.alive) {
              return dealDamage.call(this, packet);
            }
            const hp = target.hp;
            const result = dealDamage.call(this, packet);
            candidate.cannonDamage += Math.max(0, hp - target.hp);
            if (!target.alive) candidate.cannonDeaths++;
            return result;
          };
        }
      }
      return battle;
    };
    function* candidatePlans(match, player, chosen, plans) {
      const normal = yield* bot.contactCandidatePlansSteps(match, player, chosen, plans);
      // LayoutPlan defaults to RIGHT when its direction map is empty.
      const rightFacing = new bot.LayoutPlan(normal[0]);
      const retreat = retreatPlans(bot, E.board, match, player, chosen, normal[0]);
      retreatProposals = retreat.length;
      const protectedPlans = cannonField ? normal.slice(0, 3).map(
        (base) => cannonCoverPlan(bot, E.board, match, player, chosen, base, cannonTiles)).filter(Boolean) : [];
      return [rightFacing, ...normal.slice(0, 3), ...protectedPlans, ...retreat, ...normal.slice(3)];
    }
    try {
      const job = bot.runSteps(bot.arrangeSteps(m, ps, { final: true, defer: cannonField, candidatePlans }));
      if (cannonField && job) {
        job.run(2500);
        const field = new Set([...ps.board.values()].filter((piece) => piece.kind === 'chess').map((piece) => piece.uid));
        const engineChoice = job.plans.indexOf(job.best);
        const exposedRanged = (plan) => [...plan].filter(([uid, tile]) => cannonTiles.has(tile)
          && E.board.basePositionClass(ps.gd.chess(ps.find(uid)?.piece?.id)) === 'ranged').length;
        cannonChoice = candidates.map((score, index) => ({ ...score, index, plan: job.plans[index] }))
          .filter(({ leaks, deaths, plan }) => leaks != null && deaths != null && plan?.size === field.size
            && [...plan.keys()].every((uid) => field.has(uid)))
          .map((item) => ({ ...item, exposedRanged: exposedRanged(item.plan) }))
          .sort((a, b) => a.leaks - b.leaks || a.cannonDeaths - b.cannonDeaths || a.deaths - b.deaths
            || a.exposedRanged - b.exposedRanged || a.cannonDamage - b.cannonDamage
            || Number(b.index === engineChoice) - Number(a.index === engineChoice))[0];
      }
    } finally {
      m.botRehearsal = budget;
      m.newBattle = createBattle;
    }
    rehearsalReport = { source: 'engine-rehearsal', battles: candidates.length, retreatProposals,
      simulatedLeaks: candidates.map(({ leaks }) => leaks), simulatedDeaths: candidates.map(({ deaths }) => deaths),
      ms: Math.round(performance.now() - start),
      ...(enemyCalibration ? { enemyCalibration } : {}) };
    if (cannonChoice) {
      const { plan, index, leaks, deaths, cannonDeaths, cannonDamage, exposedRanged } = cannonChoice;
      rehearsalReport.selected = { index, leaks, deaths, cannonDeaths, exposedRanged, cannonDamage: Math.round(cannonDamage) };
      rehearsalReport.board = [...plan].map(([uid, tile]) => ({ uid, to: E.board.parseKey(tile), dir: plan.dirOf(uid) }));
    }
  };
  if (op === 'tail') applyOps(ps, req.ops || []); // Python's resolveTemp, before the recording: not ours to return
  const ops = recording(ps, () => {
    if (op === 'layout') {
      if (req.final) arrangeFinal();
      else bot.runSteps(bot.arrangeSteps(m, ps));
    }
    else if (op === 'equip') equip();
    else if (op === 'end') {
      bot.runSteps(bot.arrangeSteps(m, ps));
      equip();
      if (req.legacyCommand) { if (ps.command) bot.botUseCommand(m, ps, true); } // parity only: legacy decides the battle mark
      else if (req.command?.effectId) ps.useCommand(req.command.effectId, req.command.target);
      arrangeFinal();
    } else if (op === 'tail') {
      if (!ps.hand.some((p) => p == null)) bot.freeHandSlot(m, ps);
    } else throw new Error(`unknown op ${op}`);
  });
  const result = { ok: true, ops, ...seatResult(ps) };
  if (op === 'end' && [ps.gd.mode.bossRound, ps.gd.mode.hiddenRound].includes(m.round)) {
    result.bonds = Object.entries(E.computeBonds(ps.gd, ps))
      .map(([bondId, { count, tier, layers }]) => ({ bondId, count, tier, layers }));
  }
  if (op === 'end' && req.normalLayout && m.wave && !ops.some(({ op }) => op === 'sell' || op === 'destroy')) {
    if (req.normalLayout.forceRightIds?.length && rehearsalReport) {
      result.normalLayout = rehearsalReport;
    } else {
      try {
        result.normalLayout = req.normalLayout.forceRightIds?.length
          ? chooseNormalLayout(bot, m, ps, req.normalLayout.forceRightIds, E.BLOCK_RADIUS_SQ, liveBoard)
          : !direct && solo20(m.gd) && typeof E.bot.oracleSigForTraining === 'function'
            ? fixedRoster(E, m, ps, req.normalLayout.calibratedTiles)
            : chooseNormalRuleLayout(E.ruleBot, m, ps, req.normalLayout.calibratedTiles, direct);
      } catch (error) {
        result.normalLayout = { source: 'sidecar', version: NORMAL_RULE_VERSION, reason: error.message,
          fallbackAllowed: !direct && hardSafeProjectedBoard(E.ruleBot, m, ps, undefined, req.normalLayout.calibratedTiles) };
      }
      if (enemyCalibration) result.normalLayout.enemyCalibration = enemyCalibration;
    }
  }
  return result;
}

function addRearBondTraits(bot, m, ps) {
  for (const id of new Set(ps.allChess().map((piece) => piece.id))) {
    const chess = ps.gd.chess(id);
    const rear = (chess?.garrisonIds || []).map((gid) => ps.gd.garrison(gid)).find((trait) =>
      trait?.eventType === 'IN_BATTLE' && trait.bbStr?.bond_type === 'bond_allinrange'
      && trait.bbStr.bond_range_id === 'b-4');
    if (!rear) continue;
    const traits = bot.positionTraitsOf(m, ps, chess);
    if (traits.some((trait) => trait.kind === 'pos' && trait.off === -1 && trait.on === rear.eventType)) continue;
    // Estimate three triggers, with the catalog's amount and per-battle cap.
    const layers = Math.min(3 * rear.bb.bond_add_count, rear.bb.max_add_count_per_battle);
    if (layers > 0) traits.push({ kind: 'pos', off: -1, n: layers, on: rear.eventType });
  }
}

// One disposable match per alternative. Use the engine's quick formation, without
// the multi-seed placement search that runs when the player actually ends prep.
function evaluateLineup(E, shadow, req) {
  const { m, ps } = shadow;
  if (!m.wave || !req.state.self.nextEnemies?.length) throw new Error('需要普通回合的敌情预览');
  ps.prepsEnded = m.round - 1;
  for (const cmd of req.actions) {
    let result;
    if (cmd.name === 'buy') {
      const offer = req.state.self.shop.slots[cmd.slot];
      if (!offer || offer.sold || !Number.isInteger(offer.price)) throw new Error('商品不可用');
      // The observed price already includes discounts.
      const slot = ps.shop.slots[cmd.slot];
      const priceOf = ps.priceOf;
      ps.priceOf = function (s) { return s === slot ? offer.price : priceOf.call(this, s); };
      try { result = ps.buy(cmd.slot); } finally { ps.priceOf = priceOf; }
    } else if (cmd.name === 'sell') result = ps.sell(cmd.uid);
    else throw new Error('仅支持购买和出售');
    if (!result?.ok || result.error) throw new Error(result?.error || '无法执行假设动作');
  }
  const pendingRewards = ps.offers.length;
  const funds = ps.funds;
  const plan = runOp(E, shadow, 'end', req);
  if (plan.ops.some(o => ['sell', 'destroy'].includes(o.op))) throw new Error('需要先腾出空间');
  const lp = ps.lp;
  ps.ready = true;
  ps.resolveTemp();
  m.dispatch(ps, 'onPrepEnd', { round: m.round });
  ps.endPrep();
  const battle = m.newBattle(m._normalOpts(ps, { preview: true }), { preview: true });
  while (!battle.finished) battle.step();
  const result = battle.result();
  const outcome = result.perPlayer?.[ps.playerId];
  if (!outcome || result.synthetic || result.errors) throw new Error('没有有效战斗结果');
  const leaks = outcome.leaked.filter(leak => leak.counted !== false).length;
  const loss = Math.min(lp, m.gd.lpCapPerRound, leaks);
  if (!Number.isFinite(loss)) throw new Error('无法预测扣血');
  return { ok: true, loss, remainingLp: lp - loss, defeated: loss >= lp, leaks,
    funds, board: plan.board, ...(pendingRewards ? { warning: '未计入待选招募奖励' } : {}) };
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

async function main() {
  const E = await loadEngine(process.argv[2]);
  let dynamicUpper;
  const out = (o) => process.stdout.write(JSON.stringify(o) + '\n');
  for await (const line of createInterface({ input: process.stdin })) {
    if (!line.trim()) continue;
    let req;
    try { req = JSON.parse(line); } catch (e) { out({ id: null, ok: false, error: `bad JSON: ${e.message}` }); continue; }
    try {
      if (req.op === 'dynamicContract') {
        dynamicUpper ??= await loadDynamicUpper(E.enginePath);
        const gd = new E.GameData(E.data, 'mode_single_20');
        dynamicUpper.validate(gd, req.contract);
        out({ id: req.id, ok: true });
        continue;
      }
      if (req.op === 'squadCatalog') {
        const { diyRecord } = await import(pathToFileURL(resolve(E.enginePath, 'shared/diy.js')));
        const { data } = E;
        const operators = Object.entries(data.backups.diy.operators);
        const records = {};
        const picks = {};
        const trained = req.adapter === 'alpha-ark' ? trainedSquad() : {};
        for (const [index, name] of req.names.entries()) {
          const matches = operators.filter(([, op]) => op.name === name);
          if (matches.length !== 1) continue;
          // Fixed policy slots follow declaration order, independent of lobby position or bans.
          const slot = `chess_char_5_diy${index + 1}_a`;
          const [charId] = matches[0];
          // Without a trained preset, use the first available skill like the engine's ownedPick.
          const options = trained[charId] ? [trained[charId]]
            : [0, 1, 2].map((skillIndex) => ({ charId, skillIndex, uniEquipId: null }));
          for (const pick of options) {
            const normal = diyRecord(slot, pick, { data });
            const golden = diyRecord(slot, pick, { data, elite: true });
            if (!normal || !golden) continue;
            records[slot] = normal;
            records[golden.chessId] = golden;
            picks[slot] = pick;
            break;
          }
          if (trained[charId] && !picks[slot]) throw new Error(`AlphaArk preset for ${name} is not in the engine data`);
        }
        out({ id: req.id, ok: true, records, picks });
        continue;
      }
      if (req.op === 'capabilities') {
        const normalRehearsal = E.direct ? null
          : (typeof E.bot.xPlaceProblemForTraining === 'function' ? 'harness'
            : typeof E.bot.rehearse === 'function' ? 'engine' : null);
        out({ id: req.id, ok: true, version: E.data.config.version?.id ?? null, normalRehearsal,
          normalLayout: NORMAL_RULE_VERSION, leaderLayout: { giant: 'boss10', budget: LIVE_BOSS10_BUDGET, mobile: 'blue-gate' },
          enginePath: E.enginePath, dataPack: E.dataPack,
          botSha256: sha256(resolve(E.enginePath, 'server/match/bot.js')),
          ...(E.direct ? { directModel: E.direct.model } : {}) });
        continue;
      }
      if (req.op === 'preview') {
        const gd = new E.GameData(E.data, liveMode(E, req.state?.config?.modeId ?? undefined).modeId);
        const got = previewForScreen(E.waves, gd, { round: req.round, bossId: req.bossId ?? null, kinds: req.kinds || [], bounties: req.bounties || null, factions: req.factions || null, match: 'set', allowPartial: req.allowPartial === true });
        if (!got.preview) { out({ id: req.id, ok: false, error: `no template pick matches round ${req.round} kinds ${(req.kinds || []).join(',')}` }); continue; }
        out({ id: req.id, ok: true, preview: got.preview.map(({ tag, start, ...e }) => e), approx: !!got.approx,
          distinct: got.distinct, templateId: got.templateId, ...(got.partial ? { partial: true } : {}),
          ...(got.factionFallback ? { factionFallback: true } : {}) });
        continue;
      }
      if (req.op === 'killChance') {
        const gd = new E.GameData(E.data, liveMode(E, req.state?.config?.modeId ?? undefined).modeId);
        const p = killChance(E.bot.bountyKillChance, gd, E.tables, req.state, req.card);
        out({ id: req.id, ok: true, p });
        continue;
      }
      const t0 = performance.now();
      if (req.op === 'selfPlan') {
        const sh = buildShadow(E, req.state);
        const { m, ps } = sh;
        if (req.state.config?.dynamicUpperPolicy) {
          dynamicUpper ??= await loadDynamicUpper(E.enginePath);
          dynamicUpper.syncPlan(m, ps, req.state.self.policyPlan);
        }
        let focus = null;
        if (E.bot.selfPlan) {
          E.bot.selfPlan(m, ps);
          focus = ps._botSelf?.plan.bonds[0]?.id;
        } else if (ps.isBot && !ps.autoplay) {
          focus = E.bot.botIntent(m, ps, 'prep').focus;
        }
        out({ id: req.id, ok: true, botSelf: focus ? { round: m.round, focus } : null, ms: Math.round(performance.now() - t0) });
        try { sh.m.dispose(); } catch { /* */ }
        continue;
      }
      const rngState = req.rngState ?? req.state?.rngState;
      const opts = {};
      if (req.op === 'projectTrade') {
        opts.genericTrade = true;
        opts.counters = req.refreshCounters;
      }
      if (['strongFrame', 'alphaArk', 'projectTrade'].includes(req.op)) opts.encodingOnly = true;
      if (req.op === 'alphaArk' || req.op === 'alphaLayout') opts.loadout = trainedLoadout();
      if (req.op === 'dynamicEncode') opts.encodingOnly = req.context.kind !== 'prep';
      if (Number.isInteger(rngState)) {
        // createRng treats seed zero as a default seed. Advance from the
        // preceding mulberry32 state to restore internal state zero exactly.
        opts.rng = E.createRng(rngState === 0 ? (-0x6d2b79f5) >>> 0 : rngState);
        if (rngState === 0) opts.rng();
      }
      if (req.op === 'evaluateLineup' || (req.op === 'end' && req.normalLayout && !E.direct)) {
        opts.applyEnemyScale = (gd, round) => applyLiveNormalEnemyScale(gd, round, {
          ppo20: req.state?.config?.upperEquipPolicy === true,
          newsim: E.data.config.version?.id === 'act3autochess@V3_1_1',
        });
      }
      const sh = buildShadow(E, req.state, opts);
      try {
        if (req.op === 'projectTrade') {
          out({ id: req.id, ok: true, ...projectTrade(sh, req) });
          continue;
        }
        if (req.op === 'alphaLayout') {
          const { placementState } = await import('./alpha_ark.mjs');
          out({ id: req.id, ok: true, state: placementState(sh, req.state.self.deployTiles) });
          continue;
        }
        if (req.op === 'alphaArk') {
          const { predict } = await import('./alpha_ark.mjs');
          out({ id: req.id, ok: true, ...await predict(E, sh, req) });
          continue;
        }
        if (req.op === 'strongFrame') {
          const { m, ps } = sh;
          const { actionsFor } = await import(pathToFileURL(resolve(req.source, 'simulator/js/candidates.mjs')));
          const { syncCommand } = await import(pathToFileURL(resolve(E.enginePath, 'server/match/bandCommands.js')));
          const { self: own, match: pub } = req.state;
          if (Number.isFinite(own.shop?.upgradePrice)) ps.shop.upgradePrice = own.shop.upgradePrice;
          syncCommand(ps);
          const view = ps.privateView();
          // Offers come from the live shop. Pool bans affect simulated draws,
          // never whether an already displayed offer may be purchased.
          const liveMatch = Object.create(m, { chessExcluded: { value: () => false } });
          const actions = req.phase === 'SP_DRAFT' ? [] : actionsFor(liveMatch, ps, pub, own);
          const units = ps.board.size ? m._unitStatsOf(ps) : [];
          out({ id: req.id, ok: true, actions, holdings: { board: view.board, hand: view.hand, temp: view.temp },
            command: view.command, effects: view.effects, stashCount: view.stashCount,
            detail: { units: units.map(({ uid, maxHp, atk, def, res, interval, blockCnt, range }) =>
              ({ uid, maxHp, atk, def, res, interval, blockCnt, rangeLen: range?.length ?? 0 })) } });
          continue;
        }
        if (req.op === 'dynamicEncode') {
          dynamicUpper ??= await loadDynamicUpper(E.enginePath);
          out({ id: req.id, ok: true, ...dynamicUpper.encode(sh.m, sh.ps, req.state, req.context, req.contract) });
          continue;
        }
        if (req.state.config?.dynamicUpperPolicy) {
          dynamicUpper ??= await loadDynamicUpper(E.enginePath);
          dynamicUpper.syncPlan(sh.m, sh.ps, req.state.self.policyPlan);
          req.upperEquipment = dynamicUpper.isUpperEquipment;
        }
        const before = sh.m.rngBots.state();
        const r = req.op === 'evaluateLineup' ? evaluateLineup(E, sh, req) : runOp(E, sh, req.op, req);
        out({ id: req.id, ...r, rngState: before, rngStateAfter: sh.m.rngBots.state(), ms: Math.round(performance.now() - t0) });
      } finally {
        try { sh.m.dispose(); } catch { /* */ }
      }
    } catch (e) {
      out({ id: req.id ?? null, ok: false, error: String(e?.message || e).slice(0, 500) });
    }
  }
}

if (import.meta.url === pathToFileURL(process.argv[1] || '').href) main();
