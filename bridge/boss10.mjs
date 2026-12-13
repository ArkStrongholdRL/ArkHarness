const DIRECTIONS = ['UP', 'RIGHT', 'DOWN', 'LEFT'];
const DEFAULT_SEEDS = [41501, 41502];
const CONFIRM_SEEDS = [41511, 41512, 41513, 41514];
const DEFAULT_BUDGET = 16;
const MAX_NODES = 24000;
const TACTICS = [
  { aim: 1, hold: 0.24, heal: 0.36, spread: 0 },
  { aim: 0.8, hold: 0.6, heal: 0.48, spread: 0.04 },
  { aim: 0.8, hold: 0.24, heal: 0.65, spread: 0.14 },
];

function distance(a, b) {
  return Math.max(Math.abs(a[0] - b[0]), Math.abs(a[1] - b[1]));
}

function makeBoard(bot, m, ps) {
  const model = bot.fieldModel(m, ps, true);
  const body = model.lead?.tiles;
  if (!body?.size) return null;
  const problem = bot.xPlaceProblemForTraining(m, ps);
  if (!problem?.pieces.length) return null;
  const placement = bot.normalTrainingPlacement(m, ps, problem.chosen, ps.deployCap);
  const routes = model.routes.filter(route => !route.fly && route.n > 0 && route.tiles.length);
  const flow = Math.max(1, ...routes.map(route => route.n));
  const guards = new Map();
  const pieces = problem.pieces.map(piece => {
    const attacker = !piece.heal && piece.dps > 0;
    const options = new Map();
    for (const tile of placement.legal.get(piece.uid)) {
      const position = tile.split(',').map(Number);
      if (!guards.has(tile)) {
        const paths = routes.flatMap(({ tiles }) => {
          const contact = tiles.findIndex(key => distance(key.split(',').map(Number), position) <= 1);
          return contact < 0 ? [] : [tiles.slice(0, contact + 1)];
        });
        guards.set(tile, paths);
      }
      for (const dir of DIRECTIONS) {
        const cover = new Set(bot.rangeTiles(piece.rec, ...position, dir));
        const hitTiles = [...cover].filter(key => body.has(key)).length;
        const hold = routes.reduce((sum, { tiles, n }) => sum + (tiles.includes(tile) ? n / flow : 0), 0);
        const waveCover = routes.reduce((sum, { tiles, n }) =>
          sum + n / flow * tiles.filter(key => cover.has(key)).length / tiles.length, 0);
        options.set(`${tile}:${dir}`, { tile, dir, position, cover, hits: hitTiles > 0, hitTiles, hold, waveCover,
          paths: attacker && piece.cls === 'ranged' ? guards.get(tile) : [] });
      }
    }
    return { ...piece, attacker, options };
  });
  return { chosen: problem.chosen, pieces, placement, hasHealer: pieces.some(piece => piece.heal) };
}

function violations(board, plan) {
  const incomplete = [], aim = [], healing = [], guarded = [];
  const occupied = new Set(), blockers = new Set(), healed = new Set(), attackers = [];
  for (const piece of board.pieces) {
    const tile = plan.get(piece.uid);
    const option = piece.options.get(`${tile}:${plan.dirs.get(piece.uid)}`);
    if (!option || occupied.has(tile)) {
      incomplete.push(piece.uid);
      continue;
    }
    occupied.add(tile);
    if (piece.block > 0) blockers.add(tile);
    if (piece.heal) for (const key of option.cover) healed.add(key);
    if (piece.attacker) attackers.push([piece, option]);
  }
  for (const [piece, option] of attackers) {
    if (!option.hits) aim.push(piece.uid);
    if (board.hasHealer && !healed.has(option.tile)) healing.push(piece.uid);
    if (option.paths.some(path => !path.some(key => blockers.has(key)))) guarded.push(piece.uid);
  }
  if (plan.size !== board.pieces.length || incomplete.length || aim.length || healing.length || guarded.length) {
    return { incomplete, aim, healing, guarded };
  }
  return null;
}

function planKey(plan) {
  return JSON.stringify([...plan].sort(([a], [b]) => a - b).map(([uid, tile]) => [uid, tile, plan.dirs.get(uid)]));
}

function construct(bot, board, limit, add) {
  // Joint backtracking resites healers or blockers when the remaining attackers have no valid contact.
  const order = board.pieces.slice().sort((a, b) => {
    const rank = piece => piece.heal ? 0 : piece.attacker ? 1 : piece.block > 0 ? 2 : 3;
    return rank(a) - rank(b) || a.options.size - b.options.size;
  });
  const domains = order.map(piece => [...piece.options.values()].filter(option => !piece.attacker || option.hits));
  if (domains.some(domain => domain.length === 0)) return false;

  const occupied = new Set(), assigned = [], healed = new Map();
  let nodes = 0;
  const visit = depth => {
    if (++nodes > MAX_NODES) return true;
    if (depth === order.length) {
      const plan = new bot.LayoutPlan();
      for (let i = 0; i < depth; i++) {
        plan.set(order[i].uid, assigned[i].tile);
        plan.dirs.set(order[i].uid, assigned[i].dir);
      }
      return add(plan) >= limit;
    }
    const piece = order[depth];
    for (const option of domains[depth]) {
      if (occupied.has(option.tile) || (piece.attacker && board.hasHealer && !healed.get(option.tile))) continue;
      occupied.add(option.tile);
      assigned.push(option);
      if (piece.heal) for (const tile of option.cover) healed.set(tile, (healed.get(tile) ?? 0) + 1);
      const blockers = new Set(order.slice(0, depth + 1).flatMap((unit, i) => unit.block > 0 ? [assigned[i].tile] : []));
      const possible = new Set(order.flatMap((unit, i) => i > depth && unit.block > 0
        ? domains[i].filter(o => !occupied.has(o.tile) && (!unit.attacker || !board.hasHealer || piece.heal || healed.get(o.tile)))
          .map(o => o.tile) : []));
      const guardPossible = assigned.every(pick => pick.paths.every(path => path.some(tile => blockers.has(tile) || possible.has(tile))));
      if (guardPossible && visit(depth + 1)) return true;
      if (piece.heal) for (const tile of option.cover) healed.set(tile, healed.get(tile) - 1);
      assigned.pop();
      occupied.delete(option.tile);
    }
    return false;
  };
  visit(0);
  return nodes > MAX_NODES;
}

function tacticalPlans(bot, board, tactics) {
  const maxDps = Math.max(1, ...board.pieces.map(piece => piece.dps));
  const pieces = board.pieces.map(piece => ({ piece, power: piece.dps / maxDps,
    options: [...piece.options.values()] }));
  pieces.sort((a, b) => Number(a.piece.heal) - Number(b.piece.heal)
    || Number(b.piece.block > 0) - Number(a.piece.block > 0) || b.power - a.power || a.piece.uid - b.piece.uid);
  let beam = [{ picks: [], occupied: new Set(), score: 0 }];
  for (const entry of pieces) {
    const { piece, power, options } = entry;
    const next = [];
    for (const state of beam) {
      for (const option of options) {
        if (state.occupied.has(option.tile)) continue;
        const aim = option.hits ? 1 + 0.07 * Math.min(option.hitTiles, 4) : 0;
        const hold = piece.block > 0 ? Math.min(option.hold, 3) : 0;
        const waveCover = piece.attacker ? Math.min(option.waveCover, 3) : 0;
        const supports = piece.heal ? state.picks.filter(({ piece: ally, option: allyOption }) =>
          !ally.heal && option.cover.has(allyOption.tile)).reduce((sum, ally) =>
          sum + ally.power + Number(ally.piece.block > 0) * 0.35, 0) : 0;
        const adjacent = state.picks.filter(({ option: ally }) => distance(ally.position, option.position) <= 1).length;
        const score = state.score + power * (tactics.aim * aim + 0.16 * waveCover)
          + tactics.hold * hold + tactics.heal * supports - tactics.spread * adjacent;
        next.push({ picks: [...state.picks, { piece, power, option }], occupied: new Set([...state.occupied, option.tile]), score });
      }
    }
    next.sort((a, b) => b.score - a.score);
    const seen = new Set();
    beam = next.filter(({ picks }) => {
      const key = picks.map(({ option }) => option.tile).join('/');
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    }).slice(0, 18);
  }
  return beam.map(({ picks }) => {
    const plan = new bot.LayoutPlan();
    for (const { piece, option } of picks) {
      plan.set(piece.uid, option.tile);
      plan.dirs.set(piece.uid, option.dir);
    }
    return plan;
  });
}

function average(rows, key) {
  return rows.reduce((sum, row) => sum + row[key], 0) / rows.length;
}

function scorePlan(entry, rows, trialCount, lp) {
  if (rows?.length !== trialCount || !rows.every(row => row &&
    Number.isFinite(row.boss) && Number.isFinite(row.leaks))) return null;
  const loss = rows.map(row => Math.min(lp, row.lpc ?? row.leaks));
  const cleared = rows.filter((row, index) => row.end === 'cleared' && loss[index] < lp).length;
  return { ...entry, rows, cleared, rehearsals: trialCount, lpLoss: loss.reduce((sum, value) => sum + value, 0) / trialCount,
    boss: average(rows, 'boss'), leaks: average(rows, 'leaks'),
    layers: rows.every(row => Number.isFinite(row.layers)) ? average(rows, 'layers') : 0,
    deaths: rows.every(row => Number.isFinite(row.deaths)) ? average(rows, 'deaths') : null };
}

function compareBoss(a, b) {
  return b.cleared - a.cleared
    || a.outOfRangeDps - b.outOfRangeDps
    || (a.cleared < a.rehearsals ? Math.round(b.boss) - Math.round(a.boss) : 0)
    || a.lpLoss - b.lpLoss || a.leaks - b.leaks || (a.deaths ?? 0) - (b.deaths ?? 0);
}

function confirmBossLayout(bot, m, ps, board, ranked, seeds) {
  const reference = ranked[0];
  if (!reference.cleared) return reference;
  const promising = ranked.filter(({ cleared }) => cleared > 0);
  const finalists = promising.slice(0, 3);
  const finalistFamilies = new Set(finalists.map(({ family }) => family));
  const distinct = promising.find(({ family, cleared }) => cleared === reference.cleared && !finalistFamilies.has(family));
  const other = distinct ?? promising[3];
  if (other) finalists.push(other);
  const confirmation = CONFIRM_SEEDS.filter(seed => !seeds.includes(seed));
  if (finalists.length < 2 || !confirmation.length) return reference;
  const confirmed = bot.xRehearseForTraining(m, ps, board.chosen, finalists.map(({ plan }) => plan),
    confirmation, '', { roster: true }) ?? [];
  const rescored = finalists.map((entry, i) => scorePlan(entry,
    [...entry.rows, ...(confirmed[i] ?? [])], seeds.length + confirmation.length, ps.lp));
  return rescored.every(Boolean) ? rescored.sort(compareBoss)[0] : reference;
}

/** Choose a giant-BOSS layout on an instrumented engine seat before applying it. */
export function chooseBoss9Layout(bot, m, ps, { budget = DEFAULT_BUDGET, seeds = DEFAULT_SEEDS } = {}) {
  if (!Number.isSafeInteger(budget) || budget < 1 || !seeds.length) {
    throw new RangeError('BOSS9 requires a positive budget and rehearsal seeds');
  }
  const board = makeBoard(bot, m, ps);
  if (!board) return { status: 'unsupported' };
  const candidates = new Map();
  const add = (plan, family = 'incumbent') => {
    if (plan && candidates.size < budget && board.placement.board(plan)) {
      const key = planKey(plan);
      if (!candidates.has(key)) candidates.set(key, { plan, family });
    }
    return candidates.size;
  };
  const native = bot.candidatePoolForTraining(m, ps, { K: 6, tmpl: 4, edits: 3, max: 13 });
  const limit = Math.ceil(budget / 2);
  for (const plan of native?.cands ?? []) {
    if (add(plan, 'native') >= limit) break;
  }
  for (const plan of bot.xHardPlansForTraining?.(m, ps, board.chosen) ?? []) add(plan);
  const current = bot.xCurrentPlanForTraining(ps);
  add(current);
  for (const tactics of TACTICS) {
    const cap = Math.min(budget, candidates.size + 2);
    if (candidates.size >= cap) break;
    for (const plan of tacticalPlans(bot, board, tactics)) {
      if (add(plan, 'tactical') >= cap) break;
    }
  }
  const initial = Math.min(budget, candidates.size + 2);
  const limited = candidates.size < initial && construct(bot, board, initial,
    plan => violations(board, plan) ? candidates.size : add(plan, 'strict'));
  for (const plan of native?.cands ?? []) add(plan, 'native');
  if (!candidates.size) {
    const details = violations(board, current);
    return { status: limited ? 'search_limit' : 'no_feasible_layout', details };
  }
  // A timed search must see plans covering the leader before generic plans.
  // Weight misses by attacker power so a support unit cannot displace a carry.
  const entries = [...candidates.values()].map(entry => {
    const tactical = violations(board, entry.plan);
    const missed = new Set(tactical?.aim);
    const outOfRangeDps = board.pieces.reduce((sum, piece) =>
      sum + (missed.has(piece.uid) ? piece.dps : 0), 0);
    return { ...entry, tactical, outOfRangeDps };
  }).filter(entry => !entry.tactical?.incomplete.length)
    .sort((a, b) => a.outOfRangeDps - b.outOfRangeDps);
  const plans = entries.map(({ plan }) => plan);
  const results = bot.xRehearseForTraining(m, ps, board.chosen, plans, seeds, '', { roster: true }) ?? [];
  const scored = entries.map((entry, i) => scorePlan(entry, results[i], seeds.length, ps.lp)).filter(Boolean);
  if (!scored.length) return { status: 'rehearsal_unavailable', candidates: plans.length };
  scored.sort(compareBoss);
  const { rows, ...selected } = confirmBossLayout(bot, m, ps, board, scored, seeds);
  const previousRank = scored.findIndex(({ plan }) => plan === selected.plan);
  scored.splice(previousRank, 1);
  scored.unshift(selected);
  return { status: 'selected', ...scored[0], chosen: board.chosen,
    candidates: plans.length, scored: scored.length };
}

/** Validate a fully fielded layout against the current giant BOSS geometry. */
export function validateBoss9Layout(bot, m, ps, plan) {
  const board = makeBoard(bot, m, ps);
  return board ? violations(board, plan) : { unsupported: true };
}

/** Apply a validated fixed roster atomically on a simulation seat. */
export function settleBoss9Layout(bot, m, ps, { chosen, plan }) {
  if (!m.sched?.virtual || ps.m !== m || ps._gate()) return { invalid: 'seat_cannot_place' };
  const fielded = [...ps.board.values()].filter(piece => piece.kind === 'chess');
  const ids = new Set(fielded.map(piece => piece.uid));
  if (ids.size !== chosen.length || chosen.some(piece => !ids.has(piece.uid))) return { invalid: 'changed_roster' };
  const board = bot.normalTrainingPlacement(m, ps, fielded, ps.deployCap).board(plan);
  if (!board) return { invalid: 'illegal_fixed_roster' };
  ps.board = board;
  ps.recompute();
  return null;
}
