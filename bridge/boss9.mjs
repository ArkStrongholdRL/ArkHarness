const DIRECTIONS = ['UP', 'RIGHT', 'DOWN', 'LEFT'];
const DEFAULT_SEEDS = [41501, 41502];
const DEFAULT_BUDGET = 16;
const MAX_NODES = 24000;

function distance(a, b) {
  return Math.max(Math.abs(a[0] - b[0]), Math.abs(a[1] - b[1]));
}

function makeBoard(bot, m, ps, { allowedTiles, needsHealing = () => true, coverage = [] } = {}) {
  const body = bot.fieldModel(m, ps, true).lead?.tiles;
  if (!body?.size) return null;
  const problem = bot.xPlaceProblemForTraining(m, ps);
  if (!problem?.pieces.length) return null;
  // The giant's own body is an attack target, not an add route that can be blocked.
  const routes = problem.model.routes.filter(route => !route.fly && !route.lead && route.n > 0).map(route => route.tiles);
  const blockable = new Set(problem.pieces.filter(piece => piece.block > 0).flatMap(piece => piece.legal));
  const guards = new Map();
  const pieces = problem.pieces.map(piece => {
    const attacker = !piece.heal && piece.dps > 0;
    const options = new Map();
    for (const tile of piece.legal) {
      if (allowedTiles && !allowedTiles.has(tile)) continue;
      const position = tile.split(',').map(Number);
      if (!guards.has(tile)) {
        const paths = routes.flatMap(route => {
          const contact = route.findIndex(key => distance(key.split(',').map(Number), position) <= 1);
          return contact < 0 ? [] : [route.slice(0, contact + 1)];
        });
        guards.set(tile, paths);
      }
      for (const dir of [piece.dir, ...DIRECTIONS.filter(dir => dir !== piece.dir)].filter(Boolean)) {
        const cover = new Set(bot.rangeTiles(piece.rec, ...position, dir));
        const hits = [...body].some(key => cover.has(key));
        options.set(`${tile}:${dir}`, { tile, dir, cover, hits,
          paths: attacker && piece.cls === 'ranged' ? guards.get(tile) : [] });
      }
    }
    return { ...piece, attacker, needsHealing: attacker && needsHealing(piece), options };
  });
  const tokenOwners = new Map([...ps.board].filter(([, p]) => p.kind === 'token').map(([key, token]) => [key, token]));
  const byUid = new Map(problem.chosen.map(piece => [piece.uid, piece]));
  for (const piece of pieces) {
    for (const [key, token] of tokenOwners) {
      if (token.ownerUid !== piece.uid) continue;
      const position = key.split(',').map(Number);
      for (const [signature, { tile, dir }] of piece.options) {
        if (!ps._legal(token, ...position, { key: tile, dir, piece: byUid.get(piece.uid) })) piece.options.delete(signature);
      }
    }
  }
  return { chosen: problem.chosen, pieces, hasHealer: pieces.some(piece => piece.heal), coverage, blockable };
}

function uncovered(board, choices) {
  return board.coverage.filter(({ sources, target }) => {
    const targets = choices.get(target) ?? [];
    return !sources.some(uid => (choices.get(uid) ?? []).some(source => targets.some(to => source.cover.has(to.tile))));
  }).map(group => group.target);
}

function violations(board, plan) {
  const incomplete = [], aim = [], healing = [], guarded = [];
  const occupied = new Set(), blockers = new Set(), healed = new Set(), attackers = [], picks = new Map();
  for (const piece of board.pieces) {
    const tile = plan.get(piece.uid);
    const option = piece.options.get(`${tile}:${plan.dirs.get(piece.uid)}`);
    if (!option || occupied.has(tile)) {
      incomplete.push(piece.uid);
      continue;
    }
    occupied.add(tile);
    picks.set(piece.uid, [option]);
    if (piece.block > 0) blockers.add(tile);
    if (piece.heal) for (const key of option.cover) healed.add(key);
    if (piece.attacker) attackers.push([piece, option]);
  }
  for (const [piece, option] of attackers) {
    if (!option.hits) aim.push(piece.uid);
    if (board.hasHealer && piece.needsHealing && !healed.has(option.tile)) healing.push(piece.uid);
    if (option.paths.some(path => !path.some(key => blockers.has(key)))) guarded.push(piece.uid);
  }
  const missingCoverage = uncovered(board, picks);
  if (plan.size !== board.pieces.length || incomplete.length || aim.length || healing.length || guarded.length || missingCoverage.length) {
    return { incomplete, aim, healing, guarded, ...(missingCoverage.length ? { missingCoverage } : {}) };
  }
  return null;
}

function planKey(plan) {
  return JSON.stringify([...plan].sort(([a], [b]) => a - b).map(([uid, tile]) => [uid, tile, plan.dirs.get(uid)]));
}

function copyPlan(bot, plan) {
  const copy = new bot.LayoutPlan(plan);
  copy.dirs = new Map(plan.dirs);
  return copy;
}

function construct(bot, board, limit, add) {
  const domains = new Map(board.pieces.map(piece => {
    const options = [...piece.options.values()].filter(option =>
      (!piece.attacker || option.hits) && option.paths.every(path => path.some(tile => board.blockable.has(tile))));
    const origin = piece.key?.split(',').map(Number);
    // Prefer keeping a workable tile and facing while first solving the most constrained units.
    if (origin) options.sort((a, b) => distance(a.tile.split(',').map(Number), origin) -
      distance(b.tile.split(',').map(Number), origin));
    return [piece.uid, options];
  }));
  const assigned = new Map(), occupied = new Set(), healed = new Map();
  let nodes = 0;
  const visit = remaining => {
    if (++nodes > MAX_NODES) return true;
    if (!remaining.length) {
      const plan = new bot.LayoutPlan();
      for (const { uid } of board.pieces) {
        const { tile, dir } = assigned.get(uid);
        plan.set(uid, tile);
        plan.dirs.set(uid, dir);
      }
      return add(plan) >= limit;
    }
    const healersLeft = remaining.some(piece => piece.heal);
    const choices = new Map([...assigned].map(([uid, option]) => [uid, [option]]));
    const blockers = new Set();
    for (const piece of board.pieces) {
      const fixed = assigned.get(piece.uid);
      if (fixed) {
        if (piece.block > 0) blockers.add(fixed.tile);
        continue;
      }
      const options = domains.get(piece.uid).filter(option => !occupied.has(option.tile) &&
        (healersLeft || !board.hasHealer || !piece.needsHealing || healed.get(option.tile)));
      if (!options.length) return false;
      choices.set(piece.uid, options);
      if (piece.block > 0) for (const option of options) blockers.add(option.tile);
    }
    if ([...assigned.values()].some(option => option.paths.some(path => !path.some(tile => blockers.has(tile)))) ||
        uncovered(board, choices).length) return false;

    const eligible = healersLeft ? remaining.filter(piece => piece.heal) : remaining;
    const tileCount = piece => new Set(choices.get(piece.uid).map(option => option.tile)).size;
    const piece = eligible.reduce((best, unit) => tileCount(unit) < tileCount(best) ? unit : best);
    const next = remaining.filter(unit => unit !== piece);
    for (const option of choices.get(piece.uid)) {
      assigned.set(piece.uid, option);
      occupied.add(option.tile);
      if (piece.heal) for (const tile of option.cover) healed.set(tile, (healed.get(tile) ?? 0) + 1);
      if (visit(next)) return true;
      if (piece.heal) for (const tile of option.cover) healed.set(tile, healed.get(tile) - 1);
      occupied.delete(option.tile);
      assigned.delete(piece.uid);
    }
    return false;
  };
  visit(board.pieces);
  return nodes > MAX_NODES;
}

function editPlans(bot, board, start, limit, add) {
  const occupants = new Map([...start].map(([uid, tile]) => [tile, uid]));
  for (const piece of board.pieces) {
    for (const option of piece.options.values()) {
      const oldTile = start.get(piece.uid);
      if (option.tile === oldTile && option.dir === start.dirs.get(piece.uid)) continue;
      const other = occupants.get(option.tile);
      const candidate = copyPlan(bot, start);
      candidate.set(piece.uid, option.tile);
      candidate.dirs.set(piece.uid, option.dir);
      if (other != null && other !== piece.uid) candidate.set(other, oldTile);
      if (add(candidate) >= limit) return;
    }
  }
}

function average(rows, key) {
  return rows.reduce((sum, row) => sum + row[key], 0) / rows.length;
}

/** Choose a strict giant-BOSS layout on an instrumented engine seat. This does not apply it. */
export function chooseBoss9Layout(bot, m, ps, options = {}) {
  const { budget = DEFAULT_BUDGET, seeds = DEFAULT_SEEDS } = options;
  if (!Number.isSafeInteger(budget) || budget < 1 || !seeds.length) {
    throw new RangeError('BOSS9 requires a positive budget and rehearsal seeds');
  }
  const board = makeBoard(bot, m, ps, options);
  if (!board) return { status: 'unsupported' };
  const candidates = new Map();
  const add = plan => {
    if (candidates.size < budget && !violations(board, plan)) candidates.set(planKey(plan), plan);
    return candidates.size;
  };
  for (const plan of bot.xHardPlansForTraining?.(m, ps, board.chosen) ?? []) add(plan);
  const current = bot.xCurrentPlanForTraining(ps);
  add(current);
  const initial = Math.min(budget, 4);
  const limited = candidates.size < initial && construct(bot, board, initial, add);
  for (const start of [...candidates.values()]) {
    if (candidates.size >= budget) break;
    editPlans(bot, board, start, budget, add);
  }
  if (!candidates.size) {
    const details = violations(board, current);
    return { status: limited ? 'search_limit' : 'no_feasible_layout', details };
  }
  const plans = [...candidates.values()];
  const results = bot.xRehearseForTraining(m, ps, board.chosen, plans, seeds) ?? [];
  if (options.allowSingle && plans.length === 1 && !results.length) {
    return { status: 'selected', plan: plans[0], chosen: board.chosen, candidates: 1, scored: 0 };
  }
  const scored = plans.flatMap((plan, i) => {
    const rows = results[i];
    if (rows?.length !== seeds.length || !rows.every(row => row &&
      Number.isFinite(row.boss) && Number.isFinite(row.leaks))) return [];
    return [{ plan, boss: average(rows, 'boss'), leaks: average(rows, 'leaks'),
      lpLoss: rows.reduce((sum, row) => sum + Math.min(ps.lp, m.gd.lpCapPerRound, row.lpc ?? row.leaks), 0) / rows.length,
      buffRuns: rows.filter(row => Number.isFinite(row.firstBuff)).length,
      firstBuff: rows.every(row => Number.isFinite(row.firstBuff)) ? average(rows, 'firstBuff') : null,
      seconds: rows.every(row => Number.isFinite(row.seconds)) ? average(rows, 'seconds') : null,
      rangedDamage: rows.some(row => row.rangedDamage) ? rows.map(row => row.rangedDamage) : undefined,
      deaths: rows.every(row => Number.isFinite(row.deaths)) ? average(rows, 'deaths') : null }];
  });
  scored.sort((a, b) => b.boss - a.boss || a.leaks - b.leaks ||
    ((a.deaths ?? Infinity) - (b.deaths ?? Infinity) || b.buffRuns - a.buffRuns ||
      (a.firstBuff ?? Infinity) - (b.firstBuff ?? Infinity) || (a.seconds ?? Infinity) - (b.seconds ?? Infinity)));
  if (!scored.length) return { status: 'rehearsal_unavailable', candidates: plans.length };
  return { status: 'selected', ...scored[0], chosen: board.chosen, candidates: plans.length, scored: scored.length };
}

/** Validate a fully fielded layout against the current giant BOSS geometry. */
export function validateBoss9Layout(bot, m, ps, plan, options) {
  const board = makeBoard(bot, m, ps, options);
  return board ? violations(board, plan) : { unsupported: true };
}

/** Apply to a disposable shadow seat and verify what the engine actually placed. */
export function settleBoss9Layout(bot, m, ps, { chosen, plan }) {
  bot.applyPlanForPicker(m, ps, chosen, plan, ps.deployCap);
  const settled = bot.xCurrentPlanForTraining(ps);
  const invalid = validateBoss9Layout(bot, m, ps, settled);
  const moved = [...plan].some(([uid, tile]) => settled.get(uid) !== tile || settled.dirOf(uid) !== plan.dirOf(uid));
  return invalid || moved ? { invalid, moved } : null;
}
