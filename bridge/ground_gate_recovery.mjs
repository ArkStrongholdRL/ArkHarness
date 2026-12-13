const point = tile => tile.split(',').map(Number);
const distance = ([r, c], [a, b]) => Math.max(Math.abs(r - a), Math.abs(c - b));

export function groundGatePaths(problem) {
  const routes = new Map();
  for (const route of problem.model.routes) {
    if (route.fly || route.n <= 0 || !route.tiles.length) continue;
    const gate = route.tiles[0];
    const paths = routes.get(gate) ?? new Map();
    const key = route.tiles.join(';');
    const path = paths.get(key) ?? { tiles: route.tiles, count: 0 };
    path.count += route.n;
    paths.set(key, path);
    routes.set(gate, paths);
  }
  return new Map([...routes].map(([gate, paths]) => [gate, [...paths.values()]]));
}

export function observeGroundGateLeaks(battle, paths, plan, blockers) {
  const occupants = new Map([...plan].filter(([uid]) => blockers.has(uid)).map(([uid, tile]) => [tile, uid]));
  const first = new Map([...paths].map(([gate, routes]) => [gate,
    new Set(routes.map(({ tiles }) => occupants.get(tiles.find(tile => occupants.has(tile)))).filter(uid => uid != null))]));
  const fallen = new Set();
  const leaks = {};
  battle.on('death', ({ unit, reason }) => {
    if (unit.side === 'ally' && reason === 'killed' && blockers.has(unit.uid)) fallen.add(unit.uid);
  });
  battle.on('enemyLeak', ({ enemy }) => {
    if (!enemy.counted || enemy.isFlying) return;
    const gate = `${Math.round(enemy.spawnY)},${Math.round(enemy.spawnX)}`;
    const front = first.get(gate);
    if (!front) return;
    const counts = leaks[gate] ??= { leaks: 0, afterFront: 0 };
    counts.leaks++;
    if ([...front].some(uid => fallen.has(uid))) counts.afterFront++;
  });
  return leaks;
}

function candidatesForGate({ bot, m, ps, problem, rules, placement, raid, base, paths, gate, afterFront, calibrated }) {
  const allowed = calibrated && new Set(calibrated.map(tile => tile.join(',')));
  const domains = rules.legalPlacements(m, ps, problem);
  const units = problem.pieces.filter(unit => !raid.has(unit.uid));
  const byUid = new Map(units.map(unit => [unit.uid, unit]));
  const occupied = new Map([...base].map(([uid, tile]) => [tile, uid]));
  const cover = new Map();
  function range(unit, tile, dir) {
    const key = `${unit.uid}:${tile}:${dir}`;
    if (!cover.has(key)) cover.set(key, new Set(bot.rangeTiles(unit.rec, ...point(tile), dir)));
    return cover.get(key);
  }
  const windows = [...paths].flatMap(([entry, routes]) => routes.map(({ tiles, count }) => {
    const first = tiles.findIndex(tile => (byUid.get(occupied.get(tile))?.block ?? 0) > 0);
    const contact = first === -1 ? Math.floor(tiles.length / 2) : first;
    const backup = tiles.findIndex((tile, index) => index > contact && (byUid.get(occupied.get(tile))?.block ?? 0) > 0);
    const end = backup === -1 ? Math.min(tiles.length - 1, contact + 3) : backup;
    return { entry, count, contact: tiles[contact], front: occupied.get(tiles[contact]),
      approach: tiles.slice(Math.max(0, contact - 3), contact + 1), exit: tiles.slice(contact + 1, end + 1) };
  }));

  function value(unit, tile, dir, window) {
    const tiles = range(unit, tile, dir);
    const at = cells => cells.reduce((total, cell) => total + Number(tiles.has(cell)), 0);
    if (unit.heal) {
      const front = byUid.get(window.front);
      return front && rules.acceptsDirectHealing(front.rec0, bot.resolveProfile) && tiles.has(window.contact) ? 18 : 0;
    }
    const damage = Math.sqrt(Math.max(0, unit.dps));
    const support = unit.ground ? damage * (at(window.approach) + Number(tiles.has(window.contact))) : 0;
    if (!afterFront) return support;
    return support + (unit.uid === window.front ? 0 :
      (unit.ground ? damage * at(window.exit) : 0) + (window.exit.includes(tile) ? 12 * unit.block : 0));
  }

  const uncovered = rules.unprotectedBackline(bot, m, ps, problem, base, raid).length;
  const best = new Map();
  function propose(changes, family) {
    let focus = 0;
    let other = 0;
    for (const [uid, { tile, dir }] of changes) {
      const unit = byUid.get(uid);
      for (const window of windows) {
        const gain = window.count * (value(unit, tile, dir, window) - value(unit, base.get(uid), base.dirOf(uid), window));
        if (window.entry === gate) focus += gain;
        else other += gain;
      }
    }
    const score = focus + Math.min(0, other);
    if (focus <= 0 || score <= 0) return;
    const key = `${family}:${[...changes.keys()].sort().join(',')}`;
    if ((best.get(key)?.score ?? -Infinity) >= score) return;
    const plan = new bot.LayoutPlan(base);
    plan.dirs = new Map(base.dirs);
    for (const [uid, { tile, dir }] of changes) {
      plan.set(uid, tile);
      plan.dirs.set(uid, dir);
    }
    if (!placement.board(plan) || rules.unprotectedBackline(bot, m, ps, problem, plan, raid).length > uncovered) return;
    best.set(key, { plan, family, score, changes });
  }

  for (const unit of units) {
    const tile = base.get(unit.uid);
    const origin = point(tile);
    const facing = base.dirOf(unit.uid);
    for (const option of domains.get(unit.uid)) {
      if (option.tile === tile && option.dir === facing) continue;
      if (distance(origin, option.point) > 3 || (allowed && !allowed.has(option.tile))) continue;
      const other = occupied.get(option.tile);
      const changes = new Map([[unit.uid, option]]);
      if (other != null && other !== unit.uid) {
        if (!byUid.has(other) || (allowed && !allowed.has(tile))) continue;
        const target = domains.get(other).find(slot => slot.tile === tile && slot.dir === base.dirOf(other));
        if (!target) continue;
        changes.set(other, target);
      }
      const family = changes.size > 1 ? 'gate-swap' : option.tile === tile ? 'gate-facing' : 'gate-support';
      propose(changes, family);
    }
  }
  const sorted = () => [...best.values()].sort((a, b) => b.score - a.score);
  const singles = sorted().filter(candidate => candidate.changes.size === 1).slice(0, 4);
  for (const [index, a] of singles.entries()) {
    for (const b of singles.slice(index + 1)) {
      const changes = new Map([...a.changes, ...b.changes]);
      if (changes.size === 2) propose(changes, 'gate-pair');
    }
  }
  for (const { changes } of sorted().filter(candidate => candidate.family === 'gate-swap').slice(0, 4)) {
    const [[uid, target], [other]] = changes;
    const origin = point(base.get(other));
    for (const option of domains.get(other)) {
      if (option.tile === target.tile || distance(origin, option.point) > 2
        || (occupied.has(option.tile) && option.tile !== base.get(uid))
        || (allowed && !allowed.has(option.tile))) continue;
      propose(new Map([[uid, target], [other, option]]), 'gate-relocate');
    }
  }
  const shortlist = sorted();
  return ['gate-facing', 'gate-support', 'gate-swap', 'gate-pair', 'gate-relocate']
    .flatMap(family => shortlist.filter(candidate => candidate.family === family).slice(0, family === 'gate-swap' ? 1 : 2));
}

function survival(rows) {
  const losses = rows.map(row => row.lp).sort((a, b) => b - a);
  return [rows.filter(row => row.defeated).length, losses[0] + losses[1],
    losses.reduce((sum, lp) => sum + lp, 0), rows.reduce((sum, row) => sum + row.leaks, 0)];
}

const compare = (a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2] || a[3] - b[3];
const gateLeaks = (rows, gate) => rows.reduce((total, row) => total + (row.groundGates?.[gate]?.leaks ?? 0), 0);

/** Compare a small repair pool against the selected fixed-roster layout. */
export function recoverGroundGateLayout({ selected, trial, seeds, paths, accept, pressure = 1.5, ...context }) {
  if (paths.size < 2) return selected;
  const baseline = seeds.map(seed => trial(selected, seed));
  if (!baseline.every(Boolean)) return selected;
  const repeated = [...paths.keys()].filter(gate => baseline.filter(row => row.groundGates?.[gate]?.leaks).length >= 2);
  const gate = repeated.sort((a, b) => gateLeaks(baseline, b) - gateLeaks(baseline, a))[0];
  if (!gate) return selected;
  const afterFront = baseline.reduce((total, row) => total + (row.groundGates?.[gate]?.afterFront ?? 0), 0);
  const candidates = candidatesForGate({ ...context, paths, gate, base: selected.plan,
    afterFront: 2 * afterFront >= gateLeaks(baseline, gate) });
  const budget = seeds.slice(0, 2);
  const baseRisk = survival(baseline);
  const initialDefeats = survival(baseline.slice(0, 2))[0];
  const screened = candidates.flatMap(candidate => {
    const rows = budget.map(seed => trial(candidate, seed));
    return rows.every(Boolean) && survival(rows)[0] <= initialDefeats
      ? [{ candidate, risk: survival(rows) }] : [];
  }).sort((a, b) => compare(a.risk, b.risk) || b.candidate.score - a.candidate.score);
  let best = selected;
  let bestRisk = baseRisk;
  let bestLeak = gateLeaks(baseline, gate);
  const stressSeeds = [seeds[0], seeds[2]];
  let baselineStress;
  const finalists = screened.slice(0, 4);
  const relocation = screened.find(({ candidate }) => candidate.family === 'gate-relocate');
  if (relocation && !finalists.includes(relocation)) finalists.push(relocation);
  for (const { candidate } of finalists) {
    const rows = seeds.map(seed => trial(candidate, seed));
    if (!rows.every(Boolean)) continue;
    const risk = survival(rows);
    const leaks = gateLeaks(rows, gate);
    const difference = compare(risk, bestRisk);
    if (difference > 0 || leaks > bestLeak || (difference === 0 && leaks === bestLeak) || [...paths.keys()].some(other =>
      other !== gate && gateLeaks(rows, other) > gateLeaks(baseline, other))) continue;
    baselineStress ??= stressSeeds.map(seed => trial(selected, seed, pressure));
    const stress = stressSeeds.map(seed => trial(candidate, seed, pressure));
    if (!stress.every(Boolean) || !baselineStress.every(Boolean) || survival(stress)[0] > survival(baselineStress)[0]) continue;
    if (accept && !accept(candidate)) continue;
    best = { ...selected, plan: candidate.plan, family: candidate.family,
      recovery: { gate, baselineLeaks: gateLeaks(baseline, gate), afterFront, leaks } };
    bestRisk = risk;
    bestLeak = leaks;
  }
  return { ...best, gateCandidates: candidates.length };
}
