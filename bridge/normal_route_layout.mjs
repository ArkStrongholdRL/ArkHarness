/** Normal-round route proposals plus a time-bounded, paired full-rehearsal guard. */
const DIRECTIONS = ['UP', 'RIGHT', 'DOWN', 'LEFT'];
const GUARD_SEEDS = [1820, 1821];
const SCREEN_SEED = 1810;
const BUDGET_MS = 2500;
const KILL = 'gar_event_enemykilled_inrange';
const FREEZE = 'gar_event_enemy_abflag_inrange';

function routeEstimator(bot, gd, problem, includePerRoute = false) {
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
    let health = 0, growth = 0, killGrowth = 0;
    const routeSurvivors = includePerRoute ? [] : null;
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
      routeSurvivors?.push(route.n * remaining);
      health -= route.n * remaining;
    }
    for (const [i, unit] of units.entries()) {
      for (const [event, estimate] of [[KILL, kill[i]], [FREEZE, freeze[i]]]) {
        const [weight, limit] = unit.growth[event] ?? [0, 0];
        const expected = weight * Math.min(limit, estimate);
        growth += expected;
        if (event === KILL) killGrowth += expected;
      }
      for (const grant of unit.grants) {
        const target = at.get(placed[i].front[Number(grant.behind)]);
        if (target) growth += grant.sale ? target.sale * grant.multi : target.count * grant.count;
      }
    }
    return [health + 0.05 * growth, health + 0.4 * growth, growth, killGrowth, health, routeSurvivors];
  };
}

function editedPlan(bot, baseline, changes) {
  const plan = new bot.LayoutPlan(baseline);
  plan.dirs = new Map(baseline.dirs);
  for (const [uid, tile, dir] of changes) {
    plan.set(uid, tile);
    plan.dirs.set(uid, dir);
  }
  return plan;
}

function* singleEdits(problem, baseline, rightIds = new Set()) {
  const at = new Map([...baseline].map(([uid, tile]) => [tile, uid]));
  const legal = new Map(problem.pieces.map((p) => [p.uid, new Set([...p.legal, baseline.get(p.uid)].sort())]));
  for (const { uid, id } of problem.pieces) {
    const key = baseline.get(uid), dir = baseline.dirOf(uid);
    for (const tile of legal.get(uid)) {
      const other = at.get(tile);
      const swap = other != null && other !== uid;
      if (swap && !legal.get(other).has(key)) continue;
      for (const direction of rightIds.has(id) ? ['RIGHT'] : DIRECTIONS) {
        if (tile === key && direction === dir) continue;
        const changes = [[uid, tile, direction]];
        if (swap) changes.push([other, key, baseline.dirOf(other)]);
        yield changes;
      }
    }
  }
}

function propose(bot, gd, problem, baseline, rightIds, expired) {
  const score = routeEstimator(bot, gd, problem);
  const single = new Map();
  for (const changes of singleEdits(problem, baseline, rightIds)) {
    if (expired()) return [];
    const plan = editedPlan(bot, baseline, changes);
    const sig = bot.oracleSigForTraining(plan);
    if (!single.has(sig)) single.set(sig, { sig, plan, changes, scores: score(plan) });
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
      const plan = editedPlan(bot, baseline, [...a.changes, ...b.changes]);
      if (new Set(plan.values()).size !== plan.size) continue;
      const sig = bot.oracleSigForTraining(plan);
      if (!joint.has(sig)) joint.set(sig, { plan, scores: score(plan) });
    }
  }
  return [...joint.values()].sort((a, b) => b.scores[0] - a.scores[0]);
}

// Match a counted enemy to the lane nearest its actual spawn and leak positions.
const coordinates = (tile) => tile.split(',').map(Number);
const distance = ([r, c], [y, x]) => Math.abs(r - y) + Math.abs(c - x);

function leakLane(problem, leaks) {
  const routes = problem.model.routes.map((route) => ({
    route,
    start: coordinates(route.tiles[0]),
    end: coordinates(route.tiles.at(-1)),
    leaks: 0,
  }));
  for (const leak of leaks) {
    const lanes = routes.filter(({ route }) => route.fly === leak.fly);
    const rank = (lane) => distance(lane.start, leak.start) + distance(lane.end, leak.end);
    const best = lanes.reduce((a, b) => !a || rank(b) < rank(a) ? b : a, null);
    if (best) best.leaks++;
  }
  return routes.reduce((a, b) => b.leaks > (a?.leaks ?? 0) ? b : a, null);
}

function contactProposal(bot, problem, baseline, exclude, route, expired) {
  const at = new Map([...baseline].map(([uid, tile]) => [tile, uid]));
  const attackers = problem.pieces.filter((p) => route.fly ? p.air : p.ground);
  const blockers = problem.pieces.filter((p) => p.block > 0);
  const tiles = route.tiles;
  let best = null;
  for (const [index, contact] of tiles.entries()) {
    const window = tiles.slice(Math.max(0, index - 2), index + 1);
    // The first candidate protects globally. This score asks whether a particular late contact gains damage.
    const holds = route.fly ? [null] : blockers.filter((p) => p.legal.includes(contact));
    for (const blocker of holds) {
      const blockerFrom = blocker && baseline.get(blocker.uid);
      const displaced = blocker && at.get(contact);
      for (const dealer of attackers) {
        if (expired()) return null;
        if (dealer === blocker || (displaced != null && displaced !== blocker.uid && displaced !== dealer.uid)) continue;
        const dealerFrom = baseline.get(dealer.uid);
        const coverageScore = (tile, dir) => {
          const covered = new Set(bot.rangeTiles(dealer.rec, ...coordinates(tile), dir));
          return window.reduce((sum, key, i) => sum + (covered.has(key) ? (i === window.length - 1 ? 3 : 1) : 0), 0);
        };
        const initial = coverageScore(dealerFrom, baseline.dirOf(dealer.uid));
        for (const tile of dealer.legal) {
          if ((blocker && tile === contact) || (at.has(tile) && tile !== dealerFrom && tile !== blockerFrom)) continue;
          if (blocker && blockerFrom === contact && tile === dealerFrom) continue;
          for (const dir of DIRECTIONS) {
            const coverage = coverageScore(tile, dir);
            if (coverage <= initial || coverage < 3) continue;
            const dps = dealer.dps || 0;
            const gain = (coverage - initial) * dps * (1 + index / tiles.length)
              * (1 + (blocker?.block ?? 0) * 0.15);
            if (gain <= (best?.gain ?? 0)) continue;
            const plan = new bot.LayoutPlan(baseline);
            plan.dirs = new Map(baseline.dirs);
            if (blocker) plan.set(blocker.uid, contact);
            plan.set(dealer.uid, tile);
            plan.dirs.set(dealer.uid, dir);
            if (bot.oracleSigForTraining(plan) !== exclude) best = { plan, gain, contact };
          }
        }
      }
    }
  }
  return best;
}

function capacityHotspot(runs) {
  const byTile = new Map();
  for (const [seed, leakers] of runs.entries()) {
    for (const leak of leakers) {
      const hit = leak.capacity;
      if (leak.fly || leak.timeout || !hit || hit.used <= 0 || hit.weight > hit.cap) continue;
      // A rejection followed by a successful hold is weaker evidence than a final rejection.
      if (leak.block && (!leak.block.end || hit.time < leak.block.end)) continue;
      const tile = hit.tile.join(',');
      if (!byTile.has(tile)) byTile.set(tile, { tile, seeds: new Set(), leakers: [] });
      const row = byTile.get(tile);
      row.seeds.add(seed);
      row.leakers.push(leak);
    }
  }
  return [...byTile.values()].filter((row) => row.seeds.size >= 2)
    .sort((a, b) => b.leakers.length - a.leakers.length)[0];
}

function capacityProposal(bot, gd, problem, baseline, exclude, hotspot, expired, audit, preferFacing) {
  const lane = hotspot.route ?? leakLane(problem, hotspot.leakers)?.route;
  if (!lane) return null;
  const point = coordinates(hotspot.tile);
  const closest = lane.tiles.reduce((best, tile, i) =>
    distance(coordinates(tile), point) < distance(coordinates(lane.tiles[best]), point) ? i : best, 0);
  const sites = new Map();
  for (let i = Math.max(1, closest - 2); i <= Math.min(lane.tiles.length - 1, closest + 3); i++) {
    sites.set(lane.tiles[i], { incoming: lane.tiles[i - 1], weight: 1 / (1 + 0.25 * Math.abs(i - closest)) });
  }
  const units = new Map(problem.pieces.map((piece) => [piece.uid, piece]));
  const maxDps = Math.max(1, ...problem.pieces.filter((piece) => piece.ground).map((piece) => piece.dps));
  const rangeCache = new Map();
  const range = (piece, tile, dir) => {
    const key = `${piece.uid}:${tile}:${dir}`;
    if (!rangeCache.has(key)) rangeCache.set(key, new Set(bot.rangeTiles(piece.rec, ...coordinates(tile), dir)));
    return rangeCache.get(key);
  };
  const local = (plan) => {
    const placed = [...plan].map(([uid, tile]) => [units.get(uid), tile, range(units.get(uid), tile, plan.dirOf(uid))]);
    let value = 0, slots = 0, contactDamage = 0;
    for (const [blocker, tile, ownRange] of placed) {
      const site = sites.get(tile);
      if (!site || !blocker.block) continue;
      slots += site.weight * blocker.block;
      let damage = 0, sustain = 0;
      for (const [piece, , area] of placed) {
        if (piece.heal && area.has(tile)) sustain++;
        if (piece.ground && area.has(site.incoming)) damage += piece.dps / maxDps;
      }
      // Count the direction the enemy approaches from, where the attacker can clear the slot.
      const selfContact = blocker.ground && ownRange.has(site.incoming) ? blocker.dps / maxDps : 0;
      const pressure = site.weight * blocker.block;
      contactDamage += pressure * (damage + selfContact);
      value += pressure * (1 + damage + selfContact + 0.5 * Math.min(2, sustain));
    }
    return { value, slots, contactDamage };
  };
  const original = local(baseline);
  const candidates = new Map();
  const anchors = new Map();
  for (const changes of singleEdits(problem, baseline)) {
    if (expired()) return null;
    const movesBlocker = changes.some(([uid, tile]) => units.get(uid).block && sites.has(tile));
    if (!movesBlocker) continue;
    const plan = editedPlan(bot, baseline, changes);
    const { value, slots } = local(plan);
    if (slots + 1e-9 < original.slots || value <= original.value) continue;
    const key = JSON.stringify(changes.map(([uid, tile]) => [uid, tile]));
    const prior = anchors.get(key);
    if (!prior || value > prior.value) anchors.set(key, { plan, value });
  }
  const score = routeEstimator(bot, gd, problem);
  const shortlist = [...anchors.values()].sort((a, b) => b.value - a.value).slice(0, 10);
  for (const anchor of shortlist) {
    for (const changes of singleEdits(problem, anchor.plan)) {
      if (expired()) break;
      const plan = editedPlan(bot, anchor.plan, changes);
      const moved = [...plan].filter(([uid, tile]) => baseline.get(uid) !== tile || baseline.dirOf(uid) !== plan.dirOf(uid));
      if (moved.length < 2 || moved.length > 3) continue;
      const sig = bot.oracleSigForTraining(plan);
      if (sig === exclude || candidates.has(sig)) continue;
      const { value, slots, contactDamage } = local(plan);
      if (slots + 1e-9 < original.slots || value <= anchor.value) continue;
      candidates.set(sig, { plan, value, slots, contactDamage, moved: moved.map(([uid]) => uid),
        relocations: moved.filter(([uid, tile]) => baseline.get(uid) !== tile).length });
    }
  }
  const ranked = [...candidates.values()].sort((a, b) => b.value - a.value);
  const choices = ranked.slice(0, 12);
  if (audit) {
    const groups = new Map();
    for (const row of ranked) {
      const key = [...row.moved].sort((a, b) => a - b).join(',');
      if (!groups.has(key)) groups.set(key, row);
    }
    audit.push(...new Set([...choices, ...[...groups.values()].slice(0, 12)]));
  }
  const baseScore = score(baseline)[0];
  const choose = (rows) => {
    let best = null;
    for (const row of rows) {
      if (expired()) break;
      const globalDelta = score(row.plan)[0] - baseScore;
      const rank = row.value - original.value + Math.min(0, globalDelta);
      if (rank > (best?.rank ?? 0)) best = { ...row, rank, globalDelta };
    }
    return best;
  };
  const best = choose(choices);
  if (!preferFacing || best?.relocations === 0 || (best && best.slots > original.slots + 1e-9)) return best;
  const facing = choose(ranked.filter((row) => row.relocations === 0 &&
    row.contactDamage > original.contactDamage + 1e-9).slice(0, 12));
  return facing ? { ...facing, facingPriority: true, replaced: best?.moved,
    slotsDelta: facing.slots - original.slots, contactDamageDelta: facing.contactDamage - original.contactDamage } : best;
}

function metrics(bot, m, ps, problem, plan, seeds, expired) {
  const rows = [];
  for (const seed of seeds) {
    if (expired()) return null;
    const row = bot.xRehearseForTraining(m, ps, problem.chosen, [plan], [seed])?.[0]?.[0];
    if (!row || expired()) return null;
    rows.push(row);
  }
  const prep = bot.positionalGainForTraining(m, ps, plan).layers;
  if (expired() || !Number.isFinite(prep)) return null;
  const mean = (field) => rows.reduce((sum, row) => sum + row[field], 0) / rows.length;
  const leaks = mean('leaks');
  return { leaks, utility: -2 * leaks + 0.2 * (mean('layers') + prep) + 0.05 * mean('kills') };
}

function staticContact(problem) {
  const routes = new Map();
  for (const route of problem.model.routes) {
    if (route.fly || route.tiles.length < 2) continue;
    const key = route.tiles.join('|');
    const entry = routes.get(key) ?? { route, pressure: 0 };
    entry.pressure += route.n * Math.sqrt(Math.max(1, route.hp));
    routes.set(key, entry);
  }
  let best;
  for (const { route, pressure } of routes.values()) {
    for (const piece of problem.pieces) {
      if (!piece.block || !route.tiles.slice(1).includes(piece.key)) continue;
      const value = pressure / piece.block;
      if (!best || value > best.value) best = { route, tile: piece.key, value };
    }
  }
  return best;
}

function unitTraits(gd, piece) {
  return (piece.rec0?.garrisonIds ?? []).map((id) => gd.garrison(id)).filter(Boolean);
}

function directionalGrant(gd, trait) {
  const strings = trait.bbStr ?? {};
  if (trait.effectKey === 'SERVER_ADD_BOND_POSITION' ||
      trait.effectKey === 'SERVER_ADD_BOND_POSITION_COUNT_SELL_PRICE') {
    return { rear: strings.dir === 'behind', type: 'prep', gain: trait.bb?.count ?? trait.bb?.multi ?? 1,
      sell: trait.effectKey.endsWith('COUNT_SELL_PRICE') };
  }
  if (strings.bond_type === 'bond_allinrange' && strings.bond_range_id === 'b-4' &&
      strings.garrison_type === 'garrison_add_bond') {
    return { rear: true, type: 'rear', gain: trait.bb?.max_add_count_per_battle ?? 1 };
  }
  const payload = gd.garrison(strings.garrison_trigger_buff_garrison_key ?? '');
  if (payload?.effectKey === 'act3autochess_gar_effect_bondstackmax' && payload.bbStr?.range_id === '1-1') {
    return { rear: false, type: 'cap', gain: payload.bb?.max_factor ?? 0,
      eligible: (payload.bbStr.filter_bond_ids ?? '').split(',').filter(Boolean) };
  }
  return null;
}

function pairPlan(bot, baseline, legal, assignments) {
  const targets = new Set(assignments.map(([, tile]) => tile));
  const actors = new Set(assignments.map(([uid]) => uid));
  const displaced = [...baseline].filter(([uid, tile]) => !actors.has(uid) && targets.has(tile));
  const used = new Set([...targets, ...[...baseline].filter(([uid]) =>
    !actors.has(uid) && !displaced.some(([other]) => other === uid)).map(([, tile]) => tile)]);
  const changes = [...assignments];
  for (const [uid, oldTile] of displaced) {
    const from = coordinates(oldTile);
    const free = [...legal.get(uid)].filter((tile) => !used.has(tile))
      .sort((a, b) => distance(from, coordinates(a)) - distance(from, coordinates(b)));
    if (!free.length) return null;
    used.add(free[0]);
    changes.push([uid, free[0], baseline.dirOf(uid)]);
  }
  return editedPlan(bot, baseline, changes);
}

function bondPlan(bot, gd, problem, baseline, estimate, excluded, expired, defensive = false) {
  const units = problem.pieces;
  const active = new Set(Object.entries(problem.bonds).filter(([, bond]) => bond.tier > 0).map(([id]) => id));
  const legal = new Map(units.map((piece) => [piece.uid, new Set(piece.legal)]));
  const occupied = new Map([...baseline].map(([uid, tile]) => [tile, uid]));
  const routes = problem.model.routes;
  const pressure = new Map();
  for (const { tiles, n } of routes) {
    for (const tile of tiles) pressure.set(tile, (pressure.get(tile) ?? 0) + n);
  }
  const proposals = [];
  for (const grantor of units) {
    const grants = unitTraits(gd, grantor).map((trait) => directionalGrant(gd, trait)).filter(Boolean);
    if (!grants.length) continue;
    const activity = (tile) => {
      const [r, c] = coordinates(tile);
      let load = 0;
      for (let dr = -1; dr <= 1; dr++) {
        for (let dc = -1; dc <= 1; dc++) load += pressure.get(`${r + dr},${c + dc}`) ?? 0;
      }
      return Math.min(1, load / 12);
    };
    for (const grant of grants) {
      const value = (target) => {
        const bonds = target?.rec0?.bonds ?? [];
        const count = bonds.filter((id) => active.has(id)).length;
        if (grant.type === 'cap') {
          if (!count || !bonds.some((id) => grant.eligible.includes(id))) return 0;
          return grant.gain * Math.max(0, ...unitTraits(gd, target).map((g) => g.bb?.max_add_count_per_battle ?? 0));
        }
        return grant.gain * count * (grant.sell ? target.rec0.sellPrice ?? 0 : 1);
      };
      const targetTile = (tile, dir) => bot.rangeTiles({ rangeGrid: [[0, grant.rear ? -1 : 1]] },
        ...coordinates(tile), dir)[0];
      const source = baseline.get(grantor.uid);
      const oldUid = occupied.get(targetTile(source, baseline.dirOf(grantor.uid)));
      const old = value(units.find((piece) => piece.uid === oldUid)) * (grant.type === 'rear' ? activity(source) : 1);
      for (const receiver of units) {
        if (expired()) return null;
        if (receiver.uid === grantor.uid) continue;
        const potential = value(receiver);
        if (potential <= 0) continue;
        for (const tile of legal.get(grantor.uid)) {
          for (const dir of DIRECTIONS) {
            const target = targetTile(tile, dir);
            if (!legal.get(receiver.uid).has(target)) continue;
            const gain = potential * (grant.type === 'rear' ? activity(tile) : 1) - old;
            if (gain <= 0) continue;
            const edits = Number(tile !== source) + Number(target !== baseline.get(receiver.uid));
            proposals.push({ gain, edits, assignments: [[grantor.uid, tile, dir],
              [receiver.uid, target, baseline.dirOf(receiver.uid)]] });
          }
        }
      }
    }
  }
  proposals.sort((a, b) => b.gain - a.gain || a.edits - b.edits);
  const before = estimate(baseline);
  let best;
  for (const option of proposals.slice(0, 24)) {
    if (expired()) break;
    const plan = pairPlan(bot, baseline, legal, option.assignments);
    if (!plan || excluded.has(bot.oracleSigForTraining(plan))) continue;
    const scores = estimate(plan);
    if (defensive && scores[5].some((survivors, i) => survivors - before[5][i] > 0.75)) continue;
    const rank = 0.2 * option.gain + Math.min(0, scores[4] - before[4]);
    if (rank > (best?.rank ?? 0)) best = { plan, rank };
  }
  return best?.plan;
}

function killZonePlan(bot, gd, problem, baseline, estimate, excluded, expired, defensive = false) {
  const active = new Set(Object.entries(problem.bonds).filter(([, bond]) => bond.tier > 0).map(([id]) => id));
  const collectors = new Set(problem.pieces.filter((p) => unitTraits(gd, p).some((trait) =>
    trait.bbStr?.garrison_event_key === KILL &&
    (trait.bbStr.bond_id ?? '').split(',').some((id) => active.has(id)))).map((p) => p.uid));
  if (!collectors.size) return null;
  const before = estimate(baseline);
  const rank = (scores) => {
    if (defensive && scores[5].some((survivors, i) => survivors - before[5][i] > 0.75)) return -Infinity;
    return 0.2 * (scores[3] - before[3]) + 2 * Math.min(0, scores[4] - before[4]);
  };
  const edits = [];
  for (const changes of singleEdits(problem, baseline)) {
    if (expired()) return null;
    const plan = editedPlan(bot, baseline, changes);
    const score = estimate(plan);
    edits.push({ plan, changes, score, rank: rank(score),
      collector: changes.some(([uid]) => collectors.has(uid)) });
  }
  edits.sort((a, b) => b.rank - a.rank);
  const anchors = edits.filter((row) => row.collector).slice(0, 8);
  const support = edits.filter((row) => !row.collector).slice(0, 16);
  let best;
  const consider = (plan, quality) => {
    if (quality > (best?.rank ?? 0) && !excluded.has(bot.oracleSigForTraining(plan))) best = { plan, rank: quality };
  };
  for (const row of [...anchors, ...support]) consider(row.plan, row.rank);
  for (const anchor of anchors) {
    const moved = new Set(anchor.changes.map(([uid]) => uid));
    for (const other of support) {
      if (expired()) return best?.plan;
      if (other.changes.some(([uid]) => moved.has(uid))) continue;
      const plan = editedPlan(bot, anchor.plan, other.changes);
      if (new Set(plan.values()).size !== plan.size) continue;
      consider(plan, rank(estimate(plan)));
    }
  }
  return best?.plan;
}

function rebuiltGrowthCandidates(bot, ps, problem, baseline, variants, unavailable, expired) {
  const score = routeEstimator(bot, ps.gd, problem, true);
  const signature = (plan) => bot.oracleSigForTraining(plan);
  const old = score(baseline);
  const routeDamage = (scores) => Math.max(0, ...scores[5].map((n, i) => n - old[5][i]));
  const starts = variants.cands.filter((plan) => {
    const relocations = [...plan].filter(([uid, tile]) => baseline.get(uid) !== tile).length;
    return relocations >= 2 && plan.size === baseline.size;
  }).map((plan) => ({ plan, scores: score(plan) }));
  starts.sort((a, b) => b.scores[4] - a.scores[4] + routeDamage(a.scores) - routeDamage(b.scores));
  const safe = starts.filter(({ scores }) => routeDamage(scores) <= 0.75);
  if (!safe.length) return [];
  const found = [];
  const add = (plan, source, scores = plan && score(plan)) => {
    if (!plan || unavailable.has(signature(plan)) || routeDamage(scores) > 0.75) return;
    unavailable.add(signature(plan));
    found.push({ plan, source, scores });
  };
  for (const start of safe.slice(0, 2)) {
    if (expired()) break;
    add(bondPlan(bot, ps.gd, problem, start.plan, score, unavailable, expired, true), 'rebuilt-grant');
  }
  if (!expired()) {
    add(killZonePlan(bot, ps.gd, problem, safe[0].plan, score, unavailable, expired, true), 'rebuilt-kill-zone');
  }
  const picked = [];
  for (const source of ['rebuilt-grant', 'rebuilt-kill-zone']) {
    const sameSource = found.filter((row) => row.source === source);
    sameSource.sort((a, b) => b.scores[1] - a.scores[1]);
    if (sameSource.length) picked.push(sameSource[0]);
  }
  return picked;
}

function screenSecond(bot, m, ps, problem, baseline, plans, pool, runs, reserve, started, mode) {
  const screeningExpired = () => performance.now() - started >= BUDGET_MS - reserve;
  if (screeningExpired()) return null;
  const signature = (plan) => bot.oracleSigForTraining(plan);
  const excluded = new Set([signature(baseline), signature(plans[0])]);
  const choices = new Map();
  const add = (plan, source) => {
    if (!plan) return;
    const key = signature(plan);
    if (!excluded.has(key) && !choices.has(key)) choices.set(key, { plan, source });
  };
  add(plans[1], 'route');
  const hotspot = capacityHotspot(runs) ?? staticContact(problem);
  if (hotspot) {
    const contact = capacityProposal(bot, ps.gd, problem, baseline, signature(plans[0]),
      hotspot, screeningExpired, undefined, true);
    add(contact?.plan, 'contact');
  }
  if (mode === 'growth' && !screeningExpired()) {
    const estimate = routeEstimator(bot, ps.gd, problem);
    const unavailable = new Set([...excluded, ...choices.keys()]);
    const bond = bondPlan(bot, ps.gd, problem, baseline, estimate, unavailable, screeningExpired);
    add(bond, 'directional-grant');
    if (bond) unavailable.add(signature(bond));
    add(killZonePlan(bot, ps.gd, problem, baseline, estimate, unavailable, screeningExpired), 'kill-zone');
  }
  if (!screeningExpired()) {
    const variants = bot.candidatePoolForTraining(m, ps, { K: 4, tmpl: 5, edits: 0, max: 10 });
    if (mode === 'rebuild' && variants) {
      const unavailable = new Set([...excluded, ...choices.keys()]);
      for (const candidate of rebuiltGrowthCandidates(bot, ps, problem, baseline,
        variants, unavailable, screeningExpired)) add(candidate.plan, candidate.source);
    }
    if (variants) {
      const firstByType = new Set();
      for (const [i, plan] of variants.cands.entries()) {
        const type = variants.src[i];
        if (firstByType.has(type)) continue;
        firstByType.add(type);
        add(plan, type);
      }
    }
  }
  add(pool[2]?.plan, 'route');
  const screened = [];
  let winner;
  const base = metrics(bot, m, ps, problem, baseline, [SCREEN_SEED], screeningExpired);
  if (!base) return null;
  for (const option of [...choices.values()].slice(0, 6)) {
    if (screeningExpired()) break;
    const result = metrics(bot, m, ps, problem, option.plan, [SCREEN_SEED], screeningExpired);
    if (!result) continue;
    const gain = result.utility - base.utility;
    screened.push({ source: option.source, gain, leaksDelta: result.leaks - base.leaks,
      ...(mode === 'rebuild' ? { plan: { tiles: [...option.plan], dirs: [...option.plan.dirs] } } : {}) });
    if (result.leaks <= base.leaks && gain > (winner?.gain ?? 0)) winner = { ...option, gain };
  }
  return { winner, screened, contact: hotspot?.tile, seed: SCREEN_SEED };
}

// 0.10 utility is two simulated kills or half a bond layer.
const MOVE_UTILITY_TOLERANCE = 0.10;

export function layoutEdits(plan, liveBoard) {
  return [...plan].filter(([uid, tile]) => {
    const old = liveBoard.get(uid);
    return old && (old.tile !== tile || old.dir !== plan.dirOf(uid));
  }).length;
}

export function retainedLayout(bot, problem, baseline, liveBoard, forceRightIds = new Set()) {
  const occupied = new Set();
  const changes = [];
  const rest = [];
  for (const piece of problem.pieces) {
    const { uid } = piece;
    const old = liveBoard.get(uid);
    if (old && (old.tile === baseline.get(uid) || piece.legal.includes(old.tile))) {
      occupied.add(old.tile);
      changes.push([uid, old.tile, forceRightIds.has(piece.id) ? 'RIGHT' : old.dir]);
    } else {
      rest.push(piece);
    }
  }
  // Keep the legacy target for unaffected units where possible.
  const assigned = new Map();
  const assign = (piece, seen) => {
    for (const tile of [baseline.get(piece.uid), ...piece.legal]) {
      if (occupied.has(tile) || seen.has(tile)) continue;
      seen.add(tile);
      const previous = assigned.get(tile);
      if (previous && !assign(previous, seen)) continue;
      assigned.set(tile, piece);
      return true;
    }
    return false;
  };
  if (!rest.every((piece) => assign(piece, new Set()))) return null;
  for (const [tile, piece] of assigned) {
    changes.push([piece.uid, tile, baseline.dirOf(piece.uid)]);
  }
  const plan = editedPlan(bot, baseline, changes);
  return new Set(plan.values()).size === plan.size
    && layoutEdits(plan, liveBoard) < layoutEdits(baseline, liveBoard) ? plan : null;
}

export function selectLayout(results, liveBoard) {
  const reference = results[0];
  const eligible = results.filter(({ leaks }) => leaks <= reference.leaks);
  const best = eligible.reduce((a, b) => b.utility > a.utility ? b : a);
  if (!liveBoard) return best;
  return eligible.filter(({ leaks, utility }) => leaks === best.leaks
    && utility >= best.utility - MOVE_UTILITY_TOLERANCE)
    .reduce((a, b) => {
      const aEdits = layoutEdits(a.plan, liveBoard), bEdits = layoutEdits(b.plan, liveBoard);
      return bEdits < aEdits || (bEdits === aEdits && b.utility > a.utility) ? b : a;
    }, best);
}

function guard(bot, m, ps, problem, baseline, mode, trace, audit, started = performance.now(), liveBoard = null) {
  const expired = () => performance.now() - started >= BUDGET_MS;
  const newBattle = m.newBattle;
  const observed = [];
  const usingCapacity = ['capacity', 'facing', 'portfolio', 'growth', 'rebuild'].includes(mode);
  let record = mode !== 'route';
  m.newBattle = function (...args) {
    const battle = newBattle.apply(this, args);
    const step = battle.step;
    let ticks = 0;
    battle.step = function (...stepArgs) {
      if (++ticks % 16 === 0 && expired()) throw new Error('Normal layout guard time limit');
      return step.apply(this, stepArgs);
    };
    if (record && usingCapacity) observed.push(trace(battle));
    if (record && mode === 'contact') {
      const leak = battle._recordLeak;
      battle._recordLeak = function (enemy, timeout) {
        if (enemy.counted) observed.push({
          fly: enemy.motion === 'FLY',
          start: [enemy.spawnY, enemy.spawnX],
          end: [enemy.y, enemy.x],
          timeout: !!timeout,
        });
        return leak.call(this, enemy, timeout);
      };
    }
    return battle;
  };
  let plans = [], selected = baseline, completed = 0, action = 'route', diagnostic = {};
  try {
    const retained = liveBoard && retainedLayout(bot, problem, baseline, liveBoard);
    const pool = propose(bot, ps.gd, problem, baseline, new Set(), expired);
    plans = retained ? [retained] : pool.slice(0, 2).map((entry) => entry.plan);
    const beforeBaseline = performance.now();
    const base = metrics(bot, m, ps, problem, baseline, GUARD_SEEDS, expired);
    const baselineMs = performance.now() - beforeBaseline;
    record = false;
    if (!base) return { plans: [], selected, completed, action, diagnostic, ms: performance.now() - started, baselineComplete: false };
    if (mode === 'contact' && plans.length) {
      const lane = leakLane(problem, observed);
      const firstSig = bot.oracleSigForTraining(plans[0]);
      if (lane) {
        const alternate = contactProposal(bot, problem, baseline, firstSig, lane.route, expired);
        diagnostic = { baselineLeaks: base.leaks, observed: observed.length, lane: lane.route.tiles, contact: alternate?.contact };
        if (alternate) {
          plans[1] = alternate.plan;
          action = lane.route.fly ? 'air' : 'contact';
        }
      } else if (base.leaks === 0) {
        const growth = [...pool].sort((a, b) => b.scores[2] - a.scores[2]);
        const baseGrowth = routeEstimator(bot, ps.gd, problem)(baseline)[2];
        const alternate = growth.find((entry) => entry.scores[2] > baseGrowth && bot.oracleSigForTraining(entry.plan) !== firstSig);
        if (alternate) {
          plans[1] = alternate.plan;
          action = 'growth';
        }
      }
    }
    const usesScreen = ['portfolio', 'growth', 'rebuild'].includes(mode);
    if (usesScreen && plans.length) {
      const reserve = Math.max(650, 2 * baselineMs + 150);
      const preview = screenSecond(bot, m, ps, problem, baseline, plans, pool, observed, reserve, started, mode);
      if (preview) {
        const { winner, ...details } = preview;
        diagnostic = { ...details, source: winner?.source };
        if (winner) {
          plans[1] = winner.plan;
          action = winner.source;
        }
      }
      if (retained && !plans[1]) {
        const alternative = pool.find(({ plan }) =>
          bot.oracleSigForTraining(plan) !== bot.oracleSigForTraining(retained));
        if (alternative) plans[1] = alternative.plan;
      }
    }
    if (usingCapacity && !usesScreen && plans.length) {
      const hotspot = capacityHotspot(observed);
      diagnostic = { baseLeaks: base.leaks };
      if (hotspot) {
        const alt = capacityProposal(bot, ps.gd, problem, baseline, bot.oracleSigForTraining(plans[0]), hotspot, expired, audit, mode === 'facing');
        diagnostic = { ...diagnostic, tile: hotspot.tile, pressure: hotspot.leakers.length, moved: alt?.moved,
          slots: alt?.slots, local: alt?.value, globalDelta: alt?.globalDelta, relocations: alt?.relocations,
          facingPriority: alt?.facingPriority, replaced: alt?.replaced, slotsDelta: alt?.slotsDelta,
          contactDamageDelta: alt?.contactDamageDelta };
        if (alt) {
          plans[1] = alt.plan;
          action = alt.facingPriority ? 'facing' : 'capacity';
        }
      }
    }
    const results = [{ ...base, plan: baseline }];
    for (const plan of plans) {
      const result = metrics(bot, m, ps, problem, plan, GUARD_SEEDS, expired);
      if (!result) continue;
      completed++;
      results.push({ ...result, plan });
    }
    const best = selectLayout(results, liveBoard);
    selected = best.plan;
    return { plans, selected, completed, action, diagnostic, ms: performance.now() - started, baselineComplete: true,
      baseLeaks: base.leaks, leaks: best.leaks, gain: best.utility - base.utility, retained };
  } finally {
    m.newBattle = newBattle;
  }
}

/** Normal rounds use the same screened portfolio as the paired offline comparison. */
export function chooseScreenedNormalLayout(bot, m, ps, observeCapacity, liveBoard) {
  const started = performance.now();
  const problem = bot.xPlaceProblemForTraining(m, ps);
  if (!problem || !problem.model.routes?.length) {
    return { source: 'sidecar', version: 'screened-portfolio', budgetMs: BUDGET_MS,
      candidates: 0, completed: 0, ms: Math.round(performance.now() - started),
      reason: 'No projected formation or routes' };
  }
  const baseline = bot.xCurrentPlanForTraining(ps);
  const result = guard(bot, m, ps, problem, baseline, 'portfolio', observeCapacity, undefined, started, liveBoard);
  const { selected, plans, completed, baselineComplete, ms, diagnostic, baseLeaks } = result;
  const index = plans.indexOf(selected);
  const report = { source: 'sidecar', version: 'screened-portfolio', budgetMs: BUDGET_MS,
    candidates: plans.length, completed, ms: Math.round(ms), baseLeaks, screening: diagnostic };
  if (liveBoard) {
    report.baseEdits = layoutEdits(baseline, liveBoard);
    report.edits = layoutEdits(selected, liveBoard);
  }
  if (index < 0) {
    const reason = !baselineComplete ? 'Reference rehearsal unavailable'
      : ms >= BUDGET_MS ? 'Guard time limit reached'
      : 'No completed candidate improved with at most the reference leaks';
    return { ...report, reason };
  }
  return { ...report, source: 'normal-portfolio', index,
    candidateSource: selected === result.retained ? 'retained' : index === 0 ? 'route' : result.action,
    gain: result.gain, leaks: result.leaks,
    board: [...selected].map(([uid, tile]) => ({ uid, to: coordinates(tile), dir: selected.dirOf(uid) })) };
}

// The evaluator labels both guards' frozen shortlists on fresh seeds, then scores an independent offline reference.
export function compareContactLayouts(bot, m, ps, problem, baseline, trace = null, mode = 'contact', observeCapacity = null, auditCapacity = false) {
  const audit = auditCapacity ? [] : undefined;
  const arms = {
    route: guard(bot, m, ps, problem, baseline, 'route'),
    ...(mode === 'facing' ? { capacity: guard(bot, m, ps, problem, baseline, 'capacity', observeCapacity) } : {}),
    ...(['growth', 'rebuild'].includes(mode) ? { portfolio: guard(bot, m, ps, problem, baseline, 'portfolio', observeCapacity) } : {}),
    [mode]: guard(bot, m, ps, problem, baseline, mode, observeCapacity, audit),
  };
  const signature = (plan) => bot.oracleSigForTraining(plan);
  const never = () => false;
  const evaluate = (plan, seeds) => metrics(bot, m, ps, problem, plan, seeds, never);
  const referenceSeeds = [1830, 1831, 1832];
  const evaluationSeeds = [1840, 1841, 1842, 1843, 1844, 1845, 1846, 1847];
  const base = evaluate(baseline, evaluationSeeds);
  const referenceBase = evaluate(baseline, referenceSeeds);
  if (!base || !referenceBase) throw new Error('Offline baseline rehearsal unavailable');
  const candidates = bot.candidatePoolForTraining(m, ps, { K: 8, max: 16 })?.cands ?? [];
  const referencePool = new Map([...candidates, ...Object.values(arms).flatMap((arm) => arm.plans)]
    .map((plan) => [signature(plan), plan]));
  referencePool.delete(signature(baseline));
  let reference = baseline, best = referenceBase;
  for (const plan of referencePool.values()) {
    const result = evaluate(plan, referenceSeeds);
    if (result && result.leaks <= referenceBase.leaks && result.utility > best.utility) {
      reference = plan;
      best = result;
    }
  }
  const outcomes = new Map([[signature(baseline), base]]);
  for (const plan of [reference, ...Object.values(arms).flatMap((arm) => arm.plans)]) {
    const key = signature(plan);
    if (!outcomes.has(key)) outcomes.set(key, evaluate(plan, evaluationSeeds));
  }
  const gain = (plan, constrained = false) => {
    const outcome = outcomes.get(signature(plan));
    return outcome && (!constrained || outcome.leaks <= base.leaks) ? outcome.utility - base.utility : null;
  };
  const referenceResult = outcomes.get(signature(reference));
  const referenceGain = gain(reference, true);
  const threshold = referenceGain > 0 ? 0.9 * referenceGain : null;
  const results = Object.fromEntries(Object.entries(arms).map(([name, arm]) => {
    const candidates = arm.plans.map((plan) => gain(plan, true));
    return [name, {
      action: arm.action, ms: arm.ms, completed: arm.completed, baselineComplete: arm.baselineComplete,
      diagnostic: arm.diagnostic, candidateGains: candidates,
      hit: threshold === null ? null : candidates.some((value) => value !== null && value >= threshold - 1e-9),
      gain: gain(arm.selected), selected: arm.plans.indexOf(arm.selected) + 1,
      shortlist: arm.plans.map((plan) => ({ tiles: [...plan], dirs: [...plan.dirs] })),
      leaksDelta: outcomes.get(signature(arm.selected))?.leaks - base.leaks,
    }];
  }));
  const diagnostics = trace ? traceShortlists(bot, m, ps, problem, baseline, reference, arms, trace,
    [...GUARD_SEEDS, 1822, 1823, ...evaluationSeeds]) : undefined;
  const capacityPool = audit?.map((row) => {
    const result = evaluate(row.plan, evaluationSeeds);
    return { moved: row.moved, local: row.value, slots: row.slots,
      plan: { tiles: [...row.plan], dirs: [...row.plan.dirs] },
      gain: result ? result.utility - base.utility : null,
      leaksDelta: result ? result.leaks - base.leaks : null };
  });
  return { arms: results, diagnostics, capacityPool, baseLeaks: base.leaks, referenceGain,
    referenceLeaksDelta: referenceResult?.leaks - base.leaks, guardSeeds: GUARD_SEEDS, referenceSeeds, evaluationSeeds };
}

function traceShortlists(bot, m, ps, problem, baseline, reference, arms, trace, seeds) {
  const pool = new Map();
  const add = (plan, role) => {
    const key = bot.oracleSigForTraining(plan);
    if (!pool.has(key)) pool.set(key, { plan, roles: [] });
    pool.get(key).roles.push(role);
  };
  add(baseline, 'baseline');
  add(reference, 'reference');
  for (const [name, arm] of Object.entries(arms)) {
    arm.plans.forEach((plan, i) => add(plan, name + ':' + (i + 1)));
    add(arm.selected, name + ':selected');
  }
  const makeBattle = m.newBattle;
  let leakers;
  m.newBattle = function (...args) {
    const battle = makeBattle.apply(this, args);
    leakers = trace(battle);
    return battle;
  };
  try {
    return [...pool.values()].map(({ plan, roles }) => {
      const prep = bot.positionalGainForTraining(m, ps, plan).layers;
      const runs = seeds.map((seed) => {
        leakers = undefined;
        const row = bot.xRehearseForTraining(m, ps, problem.chosen, [plan], [seed])?.[0]?.[0];
        return row && { seed, leaks: row.leaks, layers: row.layers, prep, kills: row.kills,
          utility: -2 * row.leaks + 0.2 * (row.layers + prep) + 0.05 * row.kills, leakers };
      });
      return { roles, plan: { tiles: [...plan], dirs: [...plan.dirs] }, runs };
    });
  } finally {
    m.newBattle = makeBattle;
  }
}
