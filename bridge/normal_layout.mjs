import { chooseScreenedNormalLayout, layoutEdits, retainedLayout, selectLayout } from './normal_route_layout.mjs';
import { trackLeakContacts } from './attack_opportunity_stats.mjs';

/** Normal-round route proposals plus a time-bounded, paired full-rehearsal guard. */
const DIRECTIONS = ['UP', 'RIGHT', 'DOWN', 'LEFT'];
const GUARD_SEEDS = [1780, 1781];
const BUDGET_MS = 2500;
const KILL = 'gar_event_enemykilled_inrange';
const FREEZE = 'gar_event_enemy_abflag_inrange';

function routeEstimator(bot, gd, problem) {
  const routes = problem.model.routes.filter((row) => row.n && row.tiles.length);
  const active = new Set(Object.entries(problem.bonds).filter(([, bond]) => bond.tier > 0).map(([id]) => id));
  const units = problem.pieces.map((piece) => {
    const card = piece.rec0;
    const activeBonds = (ids) => (ids ?? []).filter((id) => active.has(id)).length;
    const count = activeBonds(card?.bonds);
    const price = card?.sellPrice ?? 0;
    const stats = card?.stats;
    const dps = piece.dps || (stats?.atk ?? 0) / Math.max(stats?.bat || 1, 0.2);
    const traits = (card?.garrisonIds ?? []).map((id) => gd.garrison(id)).filter(Boolean);
    const growth = {};
    const grants = [];
    for (const trait of traits) {
      const { effectKey } = trait;
      const bb = trait.bb ?? {}, bbStr = trait.bbStr ?? {};
      const event = bbStr.garrison_event_key;
      const bonds = activeBonds(bbStr.bond_id?.split(','));
      if (bonds && bbStr.garrison_type === 'garrison_add_bond'
          && (event === KILL || (event === FREEZE && bb.check_ab_flag === 16))) {
        growth[event] = [bonds * (bb.bond_add_count ?? 1), bb.max_add_count_per_battle ?? 99];
      }
      if (effectKey === 'SERVER_ADD_BOND_POSITION' || effectKey === 'SERVER_ADD_BOND_POSITION_COUNT_SELL_PRICE') {
        grants.push({ behind: bbStr.dir === 'behind', sale: effectKey.endsWith('COUNT_SELL_PRICE'),
          multi: bb.multi ?? 1, count: bb.count ?? 0 });
      }
    }
    const cold = traits.some((trait) => trait.effectKey?.includes('cold'))
      || piece.items.some((id) => id.startsWith('chess_item_5_02_e'));
    return { ...piece, dps, count, sale: price * count, growth, grants, cold, cache: new Map() };
  });
  const coverage = (unit, tile, dir) => {
    const key = tile + ':' + dir;
    if (!unit.cache.has(key)) {
      const [r, c] = tile.split(',').map(Number);
      const range = new Set(bot.rangeTiles(unit.rec0 ?? { rangeGrid: [[0, 0]] }, r, c, dir));
      const front = bot.rangeTiles({ rangeGrid: [[0, 1], [0, -1]] }, r, c, dir);
      unit.cache.set(key, { tile, range, front });
    }
    return unit.cache.get(key);
  };

  return (plan) => {
    const placed = units.map((unit) => coverage(unit, plan.get(unit.uid), plan.dirs.get(unit.uid)));
    const at = new Map(placed.map((option, i) => [option.tile, units[i]]));
    const kill = new Float64Array(units.length), freeze = new Float64Array(units.length);
    let health = 0, growth = 0;
    for (const route of routes) {
      let remaining = 1, blocked = false;
      for (const [index, tile] of route.tiles.entries()) {
        let damage = 0, support = 0, cold = false;
        for (const [i, unit] of units.entries()) {
          if (!placed[i].range.has(tile)) continue;
          if (route.fly ? unit.air : unit.ground) damage += unit.dps;
          if (unit.heal) support++;
          cold ||= unit.cold;
        }
        const blocks = route.fly ? 0 : (at.get(tile)?.block ?? 0);
        const hold = 4 * blocks * (1 + 0.5 * Math.min(support, 2)) * (blocked ? 0.5 : 1);
        blocked ||= blocks > 0;
        const seconds = (route.tileTime || 1) + (index < 2 ? route.dwell || 0 : 0) + hold;
        const after = remaining * Math.exp(-damage * seconds / (1.5 * Math.max(1, route.hp || 1000)));
        for (const [i, unit] of units.entries()) {
          if (!placed[i].range.has(tile)) continue;
          if (unit.growth[KILL]) kill[i] += (remaining - after) * route.n;
          if (cold && unit.growth[FREEZE]) freeze[i] += remaining * route.n * 0.2;
        }
        remaining = after;
      }
      health -= route.n * remaining;
    }
    for (const [i, unit] of units.entries()) {
      for (const [event, estimate] of [[KILL, kill[i]], [FREEZE, freeze[i]]]) {
        const [weight, limit] = unit.growth[event] ?? [0, 0];
        growth += weight * Math.min(limit, estimate);
      }
      for (const grant of unit.grants) {
        const target = at.get(placed[i].front[Number(grant.behind)]);
        if (target) growth += grant.sale ? target.sale * grant.multi : target.count * grant.count;
      }
    }
    return [health + 0.05 * growth, health + 0.4 * growth];
  };
}

function propose(bot, gd, problem, baseline, rightIds, expired) {
  const score = routeEstimator(bot, gd, problem);
  const at = new Map([...baseline].map(([uid, tile]) => [tile, uid]));
  const legal = new Map(problem.pieces.map((p) => [p.uid, new Set([...p.legal, p.key].sort())]));
  const apply = (changes) => {
    const plan = new bot.LayoutPlan(baseline);
    plan.dirs = new Map(baseline.dirs);
    for (const [uid, tile, dir] of changes) {
      plan.set(uid, tile);
      plan.dirs.set(uid, dir);
    }
    return plan;
  };
  const single = new Map();
  for (const { uid, id, key, dir } of problem.pieces) {
    for (const tile of legal.get(uid)) {
      const other = at.get(tile);
      const swap = other != null && other !== uid;
      if (swap && !legal.get(other).has(key)) continue;
      for (const direction of rightIds.has(id) ? ['RIGHT'] : DIRECTIONS) {
        if (expired()) return [];
        if (tile === key && direction === dir) continue;
        const changes = [[uid, tile, direction]];
        if (swap) changes.push([other, key, baseline.dirs.get(other)]);
        const plan = apply(changes);
        const sig = bot.oracleSigForTraining(plan);
        if (!single.has(sig)) single.set(sig, { sig, plan, changes, scores: score(plan) });
      }
    }
  }
  const rows = [...single.values()];
  const leaders = new Map();
  for (const objective of [0, 1]) {
    const counts = new Map();
    let kept = 0;
    for (const row of [...rows].sort((a, b) => b.scores[objective] - a.scores[objective])) {
      const [[uid]] = row.changes;
      const count = counts.get(uid) ?? 0;
      if (count === 2) continue;
      leaders.set(row.sig, row);
      counts.set(uid, count + 1);
      if (++kept === 10) break;
    }
  }
  const picked = [...leaders.values()];
  const joint = new Map(leaders);
  for (const [i, a] of picked.entries()) {
    for (const b of picked.slice(i + 1)) {
      if (expired()) return [];
      if (a.changes.some(([uid]) => b.changes.some(([other]) => uid === other))) continue;
      const plan = apply([...a.changes, ...b.changes]);
      if (new Set(plan.values()).size !== plan.size) continue;
      const sig = bot.oracleSigForTraining(plan);
      if (!joint.has(sig)) joint.set(sig, { plan, scores: score(plan) });
    }
  }
  return [...joint.values()].sort((a, b) => b.scores[0] - a.scores[0]).slice(0, 2).map((row) => row.plan);
}

export function chooseNormalLayout(bot, m, ps, forceRightIds = [], radiusSq, liveBoard) {
  if (forceRightIds.length) return chooseRouteLayout(bot, m, ps, forceRightIds, liveBoard);
  const cap = process.env.ARK_PLACE_CAP;
  process.env.ARK_PLACE_CAP = 'ps';
  try {
    return chooseScreenedNormalLayout(bot, m, ps, (battle) => trackLeakContacts(battle, radiusSq), liveBoard);
  } finally {
    if (cap === undefined) delete process.env.ARK_PLACE_CAP;
    else process.env.ARK_PLACE_CAP = cap;
  }
}

function chooseRouteLayout(bot, m, ps, forceRightIds, liveBoard) {
  const started = performance.now();
  const expired = () => performance.now() - started >= BUDGET_MS;
  const report = { source: 'sidecar', budgetMs: BUDGET_MS, candidates: 0, completed: 0 };
  const finish = (reason) => ({ ...report, ...(reason ? { reason } : {}), ms: Math.round(performance.now() - started) });
  const rightIds = new Set(forceRightIds);
  // The overrides facing rule is also used for the reference simulation.
  for (const piece of ps.board.values()) {
    if (piece.kind === 'chess' && rightIds.has(piece.id)) piece.dir = 'RIGHT';
  }
  const problem = bot.xPlaceProblemForTraining(m, ps);
  if (!problem || !problem.model.routes?.length) return finish('No projected formation or routes');
  const baseline = bot.xCurrentPlanForTraining(ps);
  const retained = liveBoard && retainedLayout(bot, problem, baseline, liveBoard, rightIds);
  const candidates = propose(bot, ps.gd, problem, baseline, rightIds, expired);
  if (retained) candidates.unshift(retained);
  report.candidates = candidates.length;
  if (!candidates.length) return finish(expired() ? 'Budget exhausted during proposals' : 'No legal alternatives');

  const newBattle = m.newBattle;
  m.newBattle = function (...args) {
    const battle = newBattle.apply(this, args);
    const step = battle.step;
    let ticks = 0;
    battle.step = function (...stepArgs) {
      if (++ticks % 16 === 0 && expired()) throw new Error('Normal layout guard time limit');
      return step.apply(this, stepArgs);
    };
    return battle;
  };
  const cap = process.env.ARK_PLACE_CAP;
  process.env.ARK_PLACE_CAP = 'ps';
  const evaluate = (plan) => {
    let leaks = 0, utility = 0;
    for (const seed of GUARD_SEEDS) {
      if (expired()) return null;
      const row = bot.xRehearseForTraining(m, ps, problem.chosen, [plan], [seed])?.[0]?.[0];
      if (!row || expired()) return null;
      leaks += row.leaks;
      utility += -2 * row.leaks + 0.2 * row.layers + 0.05 * row.kills;
    }
    const layers = bot.positionalGainForTraining(m, ps, plan).layers;
    if (expired() || !Number.isFinite(layers)) return null;
    return { leaks: leaks / GUARD_SEEDS.length, utility: utility / GUARD_SEEDS.length + 0.2 * layers };
  };
  try {
    const base = evaluate(baseline);
    if (!base) return finish(expired() ? 'Budget exhausted during reference rehearsal' : 'Reference rehearsal unavailable');
    report.baseLeaks = base.leaks;
    const results = [{ ...base, plan: baseline, index: -1 }];
    for (const [index, plan] of candidates.entries()) {
      if (expired()) break;
      const prediction = evaluate(plan);
      if (!prediction) continue;
      report.completed++;
      results.push({ ...prediction, plan, index });
    }
    const best = selectLayout(results, liveBoard);
    if (liveBoard) {
      report.baseEdits = layoutEdits(baseline, liveBoard);
      report.edits = layoutEdits(best.plan, liveBoard);
    }
    if (best.index >= 0) {
      report.source = 'normal-route';
      report.index = best.index;
      if (best.plan === retained) report.candidateSource = 'retained';
      report.gain = best.utility - base.utility;
      report.leaks = best.leaks;
      report.board = [...best.plan].map(([uid, tile]) => ({ uid, to: tile.split(',').map(Number), dir: best.plan.dirOf(uid) }));
    }
    return finish(expired() ? 'Guard time limit reached'
      : (best.index < 0 ? 'No completed candidate improved with at most the reference leaks' : null));
  } finally {
    m.newBattle = newBattle;
    if (cap === undefined) delete process.env.ARK_PLACE_CAP;
    else process.env.ARK_PLACE_CAP = cap;
  }
}
