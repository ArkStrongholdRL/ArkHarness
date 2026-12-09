const DIRECTIONS = ['RIGHT', 'UP', 'DOWN', 'LEFT'];
const WIDTH = 14;
const RAID_LANDING_DISTANCE = 2;
export const SHELL_ENEMIES = new Set(['enemy_1112_emppnt', 'enemy_1112_emppnt_2']);
const coords = (key) => key.split(',').map(Number);
const gap = (a, b) => Math.max(Math.abs(a[0] - b[0]), Math.abs(a[1] - b[1]));
const clamp = (n, min, max) => Math.max(min, Math.min(max, n));

export function safeNormalTile(stage, [r, c]) {
  if (stage.endsWith('_m06')) return c !== 7 || r < 10 || r > 12;
  if (stage.endsWith('_m10')) return r < 9 || r > 10 || c < 5 || c > 7;
  return true;
}

export function acceptsDirectHealing(rec, resolveProfile) {
  if (!rec) return true;
  const abnormal = Array.isArray(rec.abnormal) ? rec.abnormal : [];
  const noHeal = resolveProfile ? resolveProfile(rec).noHeal : ['unyield', 'musha', 'reaper'].includes(rec.subProf);
  return !noHeal && !abnormal.includes('healFree') && !abnormal.includes('isolated');
}

export function raidRedeploymentUids(bot, m, ps, problem) {
  if (!problem?.bonds?.raidShip?.active) return new Set();
  const members = new Set();
  const roster = new Map(problem.chosen.map((piece) => [piece.uid, piece]));
  for (const p of problem.pieces) {
    const piece = roster.get(p.uid);
    const bonds = piece && bot.pieceBonds ? bot.pieceBonds(ps.gd, piece, m.rules) : p.rec0?.bonds ?? [];
    if (bonds.includes('raidShip')) members.add(p.uid);
  }
  return members;
}

export function normalThreats(m, ps, problem, wave = m.wave) {
  const ground = groundWatch(problem.model?.routes ?? []);
  const spawns = wave?.spawns ?? [];
  return {
    shell: spawns.some(({ enemyKey }) => SHELL_ENEMIES.has(enemyKey)),
    heavy: ground.paths.length > 1 && spawns.some(({ enemyKey, preview }) => {
      const enemy = ps.gd.enemy(enemyKey);
      return preview?.elite === true && enemy?.isFlyEnemy === false && enemy.applyWay !== 'NONE';
    }),
  };
}

function fixedRole(piece, raid) {
  return raid.has(piece.uid) ? { ...piece, mobile: true, block: 0 } : piece;
}

const fixedHealer = (unit) => unit.heal && !unit.mobile;
const fixedBackline = (unit, option) =>
  unit.attacker && !unit.mobile && (unit.cls === 'ranged' || option?.high);

function bondIds(value) {
  return String(value ?? '').split(',').map((id) => id.trim()).filter(Boolean);
}

function layerSources(records, own, active) {
  return records.flatMap((g) => {
    const { bb = {}, bbStr = {} } = g;
    if (g.eventType !== 'IN_BATTLE' || bbStr.garrison_type !== 'garrison_add_bond'
        || !(bb.bond_add_count > 0) || bb.bond_add_as_tmp === 1) return [];
    const kind = bbStr.bond_type;
    const ids = kind === 'bond_self' ? own : bondIds(bbStr.bond_id);
    const bonds = kind === 'bond_actived_maxstack' || kind === 'bond_allinrange' ? 1
      : ids.filter((id) => active.has(id)).length;
    if (!bonds || !active.size) return [];
    return [{
      event: bbStr.garrison_event_key ?? g.effectKey,
      amount: bb.bond_add_count, cap: bb.max_add_count_per_battle || Infinity,
      probability: bb.prob ?? 1, bonds,
    }];
  });
}

function layerComponents(gd, records) {
  const caps = new Map();
  const extra = [];
  for (const g of records) {
    const { bbStr = {} } = g;
    const granted = gd.garrison(bbStr.give_garrison_id ?? '');
    if (g.battleRuneKey === 'give_garrison_to_front'
        && granted?.effectKey === 'act3autochess_gar_effect_ex_bond_cnt' && granted.bb?.extra_cnt > 0) {
      extra.push({
        kind: 'extra', id: granted.garrisonId, scope: 'front',
        extra: granted.bb.extra_cnt, needs: bondIds(bbStr.check_bond_id),
      });
    }
    const payload = g.effectKey === 'act3autochess_gar_effect_bondstackmax' ? g
      : gd.garrison(bbStr.garrison_trigger_buff_garrison_key ?? '');
    if (payload?.effectKey !== 'act3autochess_gar_effect_bondstackmax') continue;
    const scope = payload.bbStr?.range_id;
    if (!['x-4', '1-1', '1-5'].includes(scope) || payload.bb?.use_global_range === 1) continue;
    const { max_add: add, max_factor: factor } = payload.bb ?? {};
    if (!(add > 0 || factor > 0)) continue;
    caps.set(payload.garrisonId, {
      kind: 'cap', id: payload.garrisonId, scope: scope === 'x-4' ? 'adjacent' : 'front',
      add, factor, needs: bondIds(payload.bbStr.filter_bond_ids),
    });
  }
  return [...extra, ...caps.values()];
}

function growthTraits(bot, m, ps, piece, held, active) {
  const own = held && bot.pieceBonds ? bot.pieceBonds(ps.gd, held, m.rules) : piece.rec0?.bonds ?? [];
  const records = (piece.rec0?.garrisonIds ?? []).map((id) => ps.gd.garrison(id)).filter(Boolean);
  return { own, records, production: layerSources(records, own, active), components: layerComponents(ps.gd, records) };
}

function suitedTo(component, unit) {
  return (!component.needs.length || component.needs.some((id) => unit.own.includes(id)))
    && unit.production.some((source) => component.kind === 'extra' || Number.isFinite(source.cap));
}

function reachesComponent(component, from, to) {
  return component.scope === 'front' ? from.front === to.tile : gap(from.point, to.point) === 1;
}

function exposureToWave(option, lanes) {
  return lanes.reduce((sum, lane) => {
    const near = lane.around.filter((tile) => option.cover.has(tile)).length / lane.around.length;
    return sum + lane.n * near;
  }, 0);
}

// A proposal heuristic. Confirmation uses the engine's credited layers and actual caps.
function componentGain(component, target, option, lanes) {
  const exposure = exposureToWave(option, lanes);
  return target.production.reduce((sum, source) => {
    let events;
    if (source.event.endsWith('enemykilled_inrange')) events = exposure;
    else if (source.event.endsWith('selfkillenemy')) events = exposure * 0.35;
    else if (source.event.endsWith('onstart')) events = target.mobile ? 4 : 2;
    else if (source.event.endsWith('battlestart') || source.event.endsWith('selfdead')) events = 1;
    else events = Math.min(6, 1 + exposure / 5);
    events *= source.probability;
    const cap = source.cap;
    const potential = events * source.amount;
    if (component.kind === 'extra') {
      return sum + Math.min(events, Math.ceil(cap / source.amount)) * component.extra * source.bonds;
    }
    if (!Number.isFinite(cap)) return sum;
    const raised = component.add > 0 ? cap + component.add : Math.floor(cap * (1 + component.factor));
    return sum + (Math.min(potential, raised) - Math.min(potential, cap)) * source.bonds;
  }, 0);
}

function matchingComponents(unit, option, other, target) {
  return unit.components.filter((component) => suitedTo(component, other) && reachesComponent(component, option, target));
}

function killLayersInRange(records, active) {
  return records.some(({ bbStr, effectKey }) => bbStr?.garrison_type === 'garrison_add_bond'
    && (bbStr.garrison_event_key ?? effectKey ?? '').endsWith('enemykilled_inrange')
    && bbStr.bond_id?.split(',').some((id) => active.has(id)));
}

function traits(piece, active, resolveProfile, g) {
  const { records } = g;
  const owns = (ids) => ids?.split(',').some((id) => active.has(id));
  const event = (t) => t.bbStr?.garrison_event_key ?? t.effectKey ?? '';
  const gains = (t) => t.bbStr?.garrison_type === 'garrison_add_bond';
  const kill = killLayersInRange(records, active);
  const freeze = records.some((t) => gains(t) && event(t).endsWith('enemy_abflag_inrange')
    && Number(t.bb?.check_ab_flag) === 16 && owns(t.bbStr?.bond_id));
  const control = records.some((t) => gains(t) && event(t).endsWith('allyenemy_sleepstun_inrange')
    && t.bbStr?.bond_type === 'bond_allinrange');
  const cold = ['灵知', '圣聆初雪'].includes(piece.rec0?.name) || records.some((t) => t.effectKey?.includes('cold'))
    || piece.items.some((id) => id.startsWith('chess_item_5_02_e'));
  const grants = records.flatMap((t) => {
    if (t.effectKey === 'SERVER_ADD_BOND_POSITION') return [{ behind: t.bbStr?.dir === 'behind', value: t.bb?.count ?? 1 }];
    if (t.effectKey === 'SERVER_ADD_BOND_POSITION_COUNT_SELL_PRICE') {
      return [{ behind: t.bbStr?.dir === 'behind', value: t.bb?.multi ?? 1, sale: true }];
    }
    return [];
  });
  const bonds = g.own.filter((id) => active.has(id));
  return { ...piece, ...g, attacker: !!(piece.dps > 0 && !piece.heal && (piece.ground || piece.air)),
    acceptsHeal: acceptsDirectHealing(piece.rec0, resolveProfile), kill, freeze, control, cold, grants, bonds };
}

function modelFor(problem, pieces, fraction, rangedPressure) {
  const routes = problem.model.routes.filter((r) => r.tiles.length > 0 && r.n > 0);
  const blockOptions = new Set(pieces.filter((piece) => piece.block > 0).flatMap((p) => p.options.map((o) => o.tile)));
  const healableBlockOptions = new Set(pieces.filter((piece) => piece.block > 0 && piece.acceptsHeal)
    .flatMap((piece) => [...piece.optionTiles]));
  const total = routes.reduce((s, r) => s + r.n * Math.sqrt(r.hp), 0);
  return routes.map((r) => {
    const target = Math.round(clamp(fraction - rangedPressure * 0.12, 0.05, 0.9) * (r.tiles.length - 1));
    let index = target;
    if (!r.fly) {
      const legal = r.tiles.map((tile, i) => ({ i, tile })).filter(({ tile }) => blockOptions.has(tile));
      if (legal.length) index = legal.reduce((a, b) => Math.abs(a.i - target) <= Math.abs(b.i - target) ? a : b).i;
    }
    const front = [...new Set(r.tiles.slice(Math.max(0, index - 2), index))];
    const around = [...new Set(r.tiles.slice(Math.max(0, index - 2), index + 3))];
    const firing = r.tiles.slice(Math.max(0, index - 3), index + 1);
    return { ...r, anchor: r.tiles[index], point: coords(r.tiles[index]), front, around, firing, index,
      healableContact: !r.fly && healableBlockOptions.has(r.tiles[index]),
      weight: r.n * Math.sqrt(r.hp) / total };
  }).sort((a, b) => b.weight - a.weight);
}

function rangeBonus(unit, option, lanes, forward) {
  if (!unit.attacker || unit.mobile) return 0;
  const power = Math.min(2.2, Math.sqrt(unit.dps / 260)) * option.airflow;
  return power * lanes.reduce((value, lane) => {
    if (!(lane.fly ? unit.air : unit.ground)) return value;
    const inRange = Number(option.cover.has(lane.anchor));
    const local = lane.around.filter((tile) => option.cover.has(tile)).length / lane.around.length;
    const entire = lane.tiles.filter((tile) => option.cover.has(tile)).length / lane.tiles.length;
    const returnFire = forward ? lane.firing.filter((tile) => option.cover.has(tile)).length / lane.firing.length : 0;
    return value + lane.weight * (3.6 * inRange + 2.1 * local + 2.3 * entire + 2.7 * returnFire);
  }, 0);
}

function optionScore(unit, option, lanes, variant, hasHeal, rangedPressure) {
  const primary = lanes.find((l) => !l.fly) ?? lanes[0];
  let value = rangeBonus(unit, option, lanes, variant.forward);
  if (unit.block > 0) {
    value += lanes.reduce((sum, lane) => {
      const i = lane.tiles.indexOf(option.tile);
      if (lane.fly || i < 0) return sum;
      const front = clamp(lane.index - i, 0, 3);
      return sum + lane.weight * (3.2 + 0.45 * unit.block)
        * Math.exp(-0.36 * Math.abs(i - lane.index)) * (1 + 0.13 * rangedPressure * front);
    }, 0);
  }
  if (fixedHealer(unit)) {
    value += 4 * lanes.reduce((sum, lane) => sum + lane.weight * Number(lane.healableContact && option.cover.has(lane.anchor)), 0);
  }
  const onApproach = lanes.some((lane) => !lane.fly && lane.front.includes(option.tile));
  if (!unit.block && onApproach) value -= 2.5;
  if (needsGuard(unit, option) && lanes.some((lane) => !lane.fly && lane.tiles.includes(option.tile))) {
    value -= unit.heal ? 2.6 : 0.85;
  }
  const distance = gap(primary.point, option.point);
  value -= (variant.forward ? 0.88 : variant.side === 'blue' ? 0.45 : unit.block ? 0.17 : 0.09) * distance;
  if (variant.forward && !unit.block) {
    const upstream = coords(primary.tiles[Math.max(0, primary.index - 2)]);
    value -= 0.18 * gap(upstream, option.point);
  }
  if (!variant.forward && variant.side === 'red' && !unit.block) {
    const middle = coords(primary.tiles[Math.floor((primary.index + primary.tiles.length - 1) / 2)]);
    value -= 0.21 * gap(middle, option.point);
  }
  if (option.originium) value += hasHeal && (unit.attacker || unit.heal) ? 1.3 : -2.5;
  if (variant.growth > 0 && unit.kill && !unit.mobile) {
    value += variant.growth * lanes.reduce((s, lane) => s
      + lane.weight * Number(option.cover.has(lane.anchor)) * (lane.fly ? 0.7 : 1.7), 0);
  }
  return value;
}

function linkBonus(unit, option, other, target, lanes, growth) {
  let out = 0;
  if (fixedHealer(unit) && !other.mobile && other.acceptsHeal && option.cover.has(target.tile)) out += other.block ? 2.8 : other.attacker ? 2.2 : 0.6;
  if (unit.block && other.attacker && !other.mobile && target.cover.has(option.tile)) out += 0.7 * Number(!other.block);
  if (!growth) return out;
  const onContact = lanes.some((l) => !l.fly && l.around.includes(option.tile));
  const sharedContact = !unit.mobile && !other.mobile
    && lanes.some((l) => option.cover.has(l.anchor) && target.cover.has(l.anchor));
  if (unit.kill && other.attacker && sharedContact) out += 0.38 * growth;
  if (unit.freeze && other.cold && sharedContact) out += 0.85 * growth;
  if (unit.control && onContact && target.tile === option.behind) out += 0.45 * growth * other.bonds.length;
  for (const grant of unit.grants) {
    if (target.tile !== (grant.behind ? option.behind : option.front)) continue;
    out += 0.22 * growth * grant.value * other.bonds.length * (grant.sale ? other.rec0?.sellPrice ?? 0 : 1);
  }
  for (const component of matchingComponents(unit, option, other, target)) {
    out += growth * (0.7 + 0.27 * Math.min(24, componentGain(component, other, target, lanes)));
  }
  return out;
}

function countAssignments(units, tilesFor) {
  const owners = new Map();
  function match(unit, seen) {
    for (const tile of tilesFor(unit)) {
      if (seen.has(tile)) continue;
      seen.add(tile);
      if (!owners.has(tile) || match(owners.get(tile), seen)) {
        owners.set(tile, unit);
        return true;
      }
    }
    return false;
  }
  return units.filter((unit) => match(unit, new Set())).length;
}

function deployableRear(units, covered, occupied, taken, domains) {
  return countAssignments(units, (unit) => domains.get(unit.uid)
    .map(({ tile }) => tile).filter((tile) => tile !== taken && !occupied.has(tile) && covered.has(tile))) === units.length;
}

function groundWatch(routes) {
  const ground = new Map();
  let total = 0;
  for (const route of routes) {
    if (route.fly || !(route.n > 0) || !route.tiles.length) continue;
    const key = route.tiles.join('|');
    const lane = ground.get(key);
    if (lane) lane.count += route.n;
    else ground.set(key, { tiles: route.tiles, count: route.n });
    total += route.n;
  }
  const lanes = [...ground.values()];
  const paths = lanes.map((lane) => lane.tiles);
  const weights = lanes.map((lane) => lane.count / total);
  const cache = new Map();
  const indices = (tile) => {
    if (!cache.has(tile)) cache.set(tile, paths.map((path) => path.indexOf(tile)));
    return cache.get(tile);
  };
  let sharedLength = 0;
  if (paths.length > 1) {
    const [first] = paths;
    while (sharedLength < first.length && paths.every((path) => path.at(-1 - sharedLength) === first.at(-1 - sharedLength))) {
      sharedLength++;
    }
  }
  const junction = paths.map((path) => path.length - sharedLength);
  return { paths, weights, indices, tiles: new Set(paths.flat()), junction, sharedLength };
}

function killContactCoverage(watch, guard, range) {
  return watch.paths.reduce((sum, path, i) => {
    const stop = guard[i];
    if (!Number.isFinite(stop)) return sum;
    return sum + watch.weights[i] * (Number(range.has(path[stop])) + 1.5 * Number(range.has(path[stop - 1])));
  }, 0);
}

// A ground route that crosses the rear position needs an earlier intercept on that route.
function needsGuard(unit, opt) {
  return !unit.block && (fixedHealer(unit) || fixedBackline(unit, opt));
}

function exposureViolations(watch, picks, support = true) {
  const ranged = picks.filter(({ unit }) => unit.attacker && unit.ground && !unit.block && !unit.mobile);
  const defenders = picks.filter(({ unit }) => unit.block > 0);
  if (support && !defenders.length) return [];
  const protectedAt = watch.paths.map((_, i) => Math.min(Infinity, ...defenders.flatMap(({ opt }) => {
    const k = watch.indices(opt.tile)[i];
    return k >= 0 && (!support || !ranged.length || ranged.some(({ opt: rear }) => rear.cover.has(opt.tile))) ? [k] : [];
  })));
  return picks.filter(({ unit, opt }) => needsGuard(unit, opt)).flatMap(({ unit, opt }) =>
    watch.indices(opt.tile).flatMap((contact, lane) =>
      contact >= 0 && protectedAt[lane] > contact
        ? [{ uid: unit.uid, tile: opt.tile, entry: watch.paths[lane][0], contact: watch.paths[lane][contact] }]
        : []));
}

export function unprotectedBackline(bot, m, ps, problem, plan, raid = raidRedeploymentUids(bot, m, ps, problem), support = true) {
  if (!problem?.model?.routes?.length) return [];
  const watch = groundWatch(problem.model.routes);
  const picks = problem.pieces.flatMap((p) => {
    const tile = plan.get(p.uid);
    if (!tile) return [];
    const point = coords(tile);
    const cover = new Set(bot.rangeTiles(p.rec, ...point, plan.dirOf(p.uid)));
    const terrain = m.stage.tiles?.[m.stage.rows?.[point[0]]?.[point[1]]];
    const high = problem.map?.get(tile) === 'ranged' || terrain?.height === 'HIGH';
    const attacker = !!(p.dps > 0 && !p.heal && (p.ground || p.air));
    return [{ unit: fixedRole({ ...p, attacker }, raid), opt: { tile, cover, high } }];
  });
  return exposureViolations(watch, picks, support);
}

export function legalPlacements(m, ps, problem) {
  const tokens = [...ps.board].filter(([, piece]) => piece.kind === 'token');
  const chosen = new Map(problem.chosen.map((piece) => [piece.uid, piece]));
  return new Map(problem.pieces.map((unit) => {
    const facing = problem.facings?.get(unit.uid);
    const directions = facing ? [facing] : DIRECTIONS;
    const dependents = tokens.filter(([, token]) => token.ownerUid === unit.uid);
    const tiles = unit.legal.flatMap((tile) => {
      const point = coords(tile);
      if (!problem.boss && !safeNormalTile(m.stageId, point)) return [];
      return directions
        .filter((dir) => dependents.every(([pos, token]) =>
          ps._legal(token, ...coords(pos), { key: tile, piece: chosen.get(unit.uid), dir })))
        .map((dir) => ({ tile, point, dir }));
    });
    return [unit.uid, tiles];
  }));
}

function contactDomains(blockers, placements, watch) {
  return new Map(blockers.map(({ uid }) => [uid, [...new Set(placements.get(uid)
    .map(({ tile }) => tile).filter((tile) => watch.tiles.has(tile)))]]));
}

export function frontlineDeployment(bot, m, ps, problem, plan, raid = raidRedeploymentUids(bot, m, ps, problem)) {
  const watch = groundWatch(problem.model?.routes ?? []);
  const blockers = problem.pieces.filter((p) => p.block > 0 && !raid.has(p.uid));
  if (!watch.tiles.size || !blockers.length) return { placed: 0, capacity: 0 };
  const contacts = contactDomains(blockers, legalPlacements(m, ps, problem), watch);
  return {
    placed: blockers.filter(({ uid }) => contacts.get(uid).includes(plan.get(uid))).length,
    capacity: countAssignments(blockers, ({ uid }) => contacts.get(uid)),
  };
}

function raidApproach(watch, guard) {
  return new Set(watch.paths.flatMap((path, i) => path.slice(0, Math.min(path.length, guard[i] + 1))));
}

function raidSpace(picks, occupied, approach, watch) {
  const members = picks.filter(({ unit }) => unit.mobile);
  if (!members.length || !approach.size) return undefined;
  const landings = new Map(members.map(({ unit, opt }) => [unit.uid, unit.options
    .filter((slot) => slot.dir === opt.dir && !occupied.has(slot.tile)
      && slot.raidLanding.some((tile) => approach.has(tile)))
    .map(({ tile }) => tile)]));
  return {
    members: members.length,
    startOnPath: members.filter(({ opt }) => watch.tiles.has(opt.tile)).length,
    startInRange: members.filter(({ opt }) => opt.raidCover.some((tile) => approach.has(tile))).length,
    landingSlots: countAssignments(members, ({ unit }) => landings.get(unit.uid)),
  };
}

function branchOf(indices) {
  const first = indices.findIndex((index) => index >= 0);
  return first >= 0 && !indices.slice(first + 1).some((index) => index >= 0) ? first : -1;
}

function nearJunction(indices, watch) {
  return indices.map((index, i) => index >= Math.max(0, watch.junction[i] - 3));
}

export function placedLayerComponents(bot, m, ps, problem, plan) {
  const active = new Set(Object.entries(problem.bonds).filter(([, b]) => b.active || b.tier > 0).map(([id]) => id));
  const held = new Map(problem.chosen.map((piece) => [piece.uid, piece]));
  const placed = problem.pieces.map((p) => {
    const tile = plan.get(p.uid);
    const point = coords(tile);
    const [front] = bot.rangeTiles({ rangeGrid: [[0, 1]] }, ...point, plan.dirOf(p.uid));
    return { unit: { uid: p.uid, ...growthTraits(bot, m, ps, p, held.get(p.uid), active) }, opt: { tile, point, front } };
  });
  const given = new Set();
  const links = [];
  for (const { unit, opt } of placed) {
    for (const { unit: other, opt: target } of placed) {
      if (unit === other) continue;
      for (const c of matchingComponents(unit, opt, other, target)) {
        const key = `${other.uid}|${c.id}`;
        if (c.kind === 'extra' && given.has(key)) continue;
        given.add(key);
        links.push({ from: unit.uid, to: other.uid, kind: c.kind,
          ...(c.kind === 'extra' ? { extra: c.extra } : { factor: c.factor, add: c.add }) });
      }
    }
  }
  return links;
}

function formationFits(formation, watch, picks) {
  if (formation === 'components') {
    return picks.some(({ unit, opt }) => picks.some(({ unit: other, opt: target }) =>
      unit !== other && matchingComponents(unit, opt, other, target).length));
  }
  if (!['split', 'merge', 'junction'].includes(formation)) return true;
  const defenders = picks.filter(({ unit }) => unit.block > 0).map(({ opt }) => watch.indices(opt.tile));
  if (formation === 'split') return new Set(defenders.map(branchOf).filter((n) => n >= 0)).size === watch.paths.length;
  if (formation === 'junction') {
    return defenders.some((indices) => indices.some((index, i) => index >= watch.junction[i]))
      && defenders.filter((indices) => nearJunction(indices, watch).some(Boolean)).length >= 2;
  }
  if (formation === 'merge') return watch.paths.every((_, i) => {
    const contacts = defenders.map((indices) => indices[i]).filter((index) => index >= Math.max(0, watch.junction[i] - 3));
    return contacts.length >= 2 && contacts.some((index) => index >= watch.junction[i]);
  });
  return true;
}

function critical(unit) {
  return fixedHealer(unit) || unit.block > 0 || unit.attacker && unit.air && !unit.mobile;
}

function addedShellRisk(unit, opt, picks) {
  const nearby = picks.filter(({ opt: other }) => gap(opt.point, other.point) <= 1);
  const count = nearby.filter(({ unit: other }) => critical(other)).length;
  const key = Number(critical(unit));
  // A shell can be aimed at any ally. Its footprint also includes the diagonals.
  return (count + key) * Math.max(0, count + key - 1) / 2 + key * nearby.reduce((risk, center) => risk
    + picks.filter(({ unit: other, opt: tile }) => critical(other) && gap(center.opt.point, tile.point) <= 1).length, 0);
}

function beamPlan(bot, pieces, lanes, watch, contactTarget, variant, hasHeal, rangedPressure, expired) {
  const order = pieces.slice().sort((a, b) => {
    const rank = (u) => u.mobile ? 4 : fixedHealer(u) ? 0 : u.block ? 1 : fixedBackline(u) ? 2 : 3;
    return rank(a) - rank(b) || a.options.length - b.options.length || b.dps - a.dps || a.uid - b.uid;
  });
  const primary = lanes.find((l) => !l.fly) ?? lanes[0];
  const twoBlockerMerge = variant.formation === 'merge' && pieces.filter((p) => p.block > 0).length === 2;
  const shared = twoBlockerMerge ? new Set(watch.paths[0].slice(watch.junction[0])) : null;
  const domains = new Map(pieces.map((p) => [p.uid, p.options.filter((opt) =>
    (!variant.forward || gap(primary.point, opt.point) <= variant.radius)
    && (!shared || (p.block > 0
      ? shared.has(opt.tile)
      : !shared.has(opt.tile) && (!needsGuard(p, opt) || !watch.tiles.has(opt.tile)))))]));
  if ([...domains.values()].some((d) => !d.length)) return [];
  const rear = pieces.filter((p) => p.acceptsHeal && fixedBackline(p));
  const lastHealer = order.filter(fixedHealer).at(-1)?.uid;
  const blockers = order.filter((p) => p.block > 0);
  const contacts = contactDomains(blockers, domains, watch);
  if (contactTarget && countAssignments(blockers, ({ uid }) => contacts.get(uid)) < contactTarget) return [];
  const checkGuard = watch.paths.length > 0 && blockers.length > 0;
  const emptyLanes = watch.paths.map(() => Infinity);
  const approachByGuard = new Map();
  let beam = [{ picks: [], value: 0, covered: new Set(), used: new Set(),
    guard: emptyLanes, exposure: emptyLanes, frontline: 0 }];
  for (const [depth, unit] of order.entries()) {
    if (expired()) return [];
    const options = domains.get(unit.uid).map((opt) => ({
      opt, value: optionScore(unit, opt, lanes, variant, hasHeal, rangedPressure),
      indices: checkGuard ? watch.indices(opt.tile) : null,
    }));
    const futureBlockers = checkGuard ? order.slice(depth + 1).filter((p) => p.block > 0) : [];
    const futureContact = new Map();
    const next = [];
    for (const state of beam) {
      const guardKey = unit.mobile ? state.guard.join('|') : null;
      if (unit.mobile && !approachByGuard.has(guardKey)) {
        approachByGuard.set(guardKey, raidApproach(watch, state.guard));
      }
      const approach = approachByGuard.get(guardKey);
      const branches = variant.formation === 'split' && unit.block > 0
        ? new Set(state.picks.filter(({ unit: p }) => p.block > 0).map(({ opt }) => branchOf(watch.indices(opt.tile)))) : null;
      for (const { opt, value, indices } of options) {
        if (state.used.has(opt.tile)) continue;
        const frontline = state.frontline + Number(unit.block > 0 && watch.tiles.has(opt.tile));
        const missing = contactTarget - frontline;
        if (missing > futureBlockers.length) continue;
        if (missing > 0) {
          // Keep enough distinct contact tiles available for the blockers yet to place.
          const occupied = [...state.used, opt.tile].filter((tile) => watch.tiles.has(tile)).sort().join('|');
          if (!futureContact.has(occupied)) {
            futureContact.set(occupied, countAssignments(futureBlockers, ({ uid }) =>
              contacts.get(uid).filter((tile) => tile !== opt.tile && !state.used.has(tile))));
          }
          if (missing > futureContact.get(occupied)) continue;
        }
        // The joint healer placements must cover every back-line attacker.
        if (hasHeal && unit.acceptsHeal && fixedBackline(unit, opt) && !state.covered.has(opt.tile)) continue;
        const covered = fixedHealer(unit) ? new Set([...state.covered, ...opt.cover]) : state.covered;
        if (unit.uid === lastHealer && !deployableRear(rear, covered, state.used, opt.tile, domains)) continue;
        const guard = checkGuard && unit.block > 0
          ? state.guard.map((k, i) => indices[i] >= 0 ? Math.min(k, indices[i]) : k) : state.guard;
        const exposure = checkGuard && needsGuard(unit, opt)
          ? state.exposure.map((k, i) => indices[i] >= 0 ? Math.min(k, indices[i]) : k) : state.exposure;
        if (checkGuard && exposure.some((k, i) => k < guard[i] && !futureBlockers.some((p) =>
          domains.get(p.uid).some((row) => {
            if (row.tile === opt.tile || state.used.has(row.tile)) return false;
            const contact = watch.indices(row.tile)[i];
            return contact >= 0 && contact <= k;
          })))) continue;
        const openedLanes = guard.filter((k, i) => k < Infinity && state.guard[i] === Infinity).length;
        const shielded = guard.filter((k, i) => k <= exposure[i] && state.guard[i] > exposure[i]).length;
        // Multiple healers are laid out jointly. Give credit for a wider useful union.
        const freshHealing = fixedHealer(unit) ? [...opt.cover].filter((tile) => !state.covered.has(tile)
          && rear.some((p) => p.optionTiles.has(tile))).length * 0.17 : 0;
        let links = 0;
        for (const prev of state.picks) {
          links += linkBonus(unit, opt, prev.unit, prev.opt, lanes, variant.growth)
            + linkBonus(prev.unit, prev.opt, unit, opt, lanes, variant.growth);
        }
        const startPenalty = unit.mobile
          ? 7 * Number(watch.tiles.has(opt.tile)) + 4 * Number(opt.raidCover.some((tile) => approach.has(tile))) : 0;
        const raid = unit.mobile && depth + 1 === order.length && approach.size
          ? raidSpace([...state.picks, { unit, opt }], new Set([...state.used, opt.tile]), approach, watch) : undefined;
        let formationBonus = 0;
        if (branches) {
          const branch = branchOf(indices);
          if (branch >= 0 && !branches.has(branch)) formationBonus += 9;
        }
        if (['merge', 'junction'].includes(variant.formation) && unit.block > 0) {
          formationBonus += 3 * nearJunction(indices, watch).filter(Boolean).length;
        }
        if (variant.formation === 'spread') formationBonus -= 1.8 * addedShellRisk(unit, opt, state.picks);
        // Credit attacks where the first blocker actually stops enemies, including the incoming tile.
        const killContact = variant.frontlineGrowth && unit.kill && unit.ground && !unit.mobile
          ? 5 * killContactCoverage(watch, guard, opt.cover) : 0;
        next.push({ state, opt, covered, guard, exposure, frontline, raid,
          value: state.value + value + killContact + links + freshHealing + 2.1 * openedLanes + 2.7 * shielded - startPenalty
            + formationBonus + 4.5 * (raid?.landingSlots ?? 0) });
      }
    }
    next.sort((a, b) => b.value - a.value);
    const sameTiles = new Map();
    beam = [];
    for (const { state, opt, covered, guard, exposure, frontline, raid, value } of next) {
      const picks = [...state.picks, { unit, opt }];
      if (depth + 1 === order.length) {
        if (checkGuard && exposureViolations(watch, picks).length) continue;
        if (!formationFits(variant.formation, watch, picks)) continue;
      }
      const key = picks.map((r) => r.opt.tile).join('|');
      const count = sameTiles.get(key) ?? 0;
      if (count >= 2) continue;
      sameTiles.set(key, count + 1);
      beam.push({
        picks, value,
        covered, guard, exposure, frontline, raid,
        used: new Set([...state.used, opt.tile]),
      });
      const wide = variant.formation || checkGuard && watch.paths.length > 1;
      if (beam.length === (wide ? WIDTH + 6 : WIDTH)) break;
    }
    if (!beam.length) return [];
  }
  return beam.map(({ picks, value, raid }) => {
    const plan = new bot.LayoutPlan();
    for (const { unit, opt } of picks) {
      plan.set(unit.uid, opt.tile);
      plan.dirs.set(unit.uid, opt.dir);
    }
    return { plan, value, raid };
  });
}

export function airFacingAlternatives(bot, m, ps, problem, plan, raid, airRoutes) {
  const placements = legalPlacements(m, ps, problem);
  const routeWeights = { entry: new Map(), exit: new Map() };
  for (const route of airRoutes) {
    const cut = Math.ceil(route.tiles.length / 3);
    const perTile = route.n * (route.tileTime ?? 1) / route.tiles.length;
    for (const [i, key] of route.tiles.entries()) {
      const weight = i < cut ? routeWeights.entry : i >= route.tiles.length - cut ? routeWeights.exit : null;
      if (weight) weight.set(key, (weight.get(key) ?? 0) + perTile);
    }
  }
  const coverage = (unit, tile, dir) => {
    const keys = bot.rangeTiles(unit.rec, ...coords(tile), dir);
    return {
      entry: keys.reduce((sum, key) => sum + (routeWeights.entry.get(key) ?? 0), 0),
      exit: keys.reduce((sum, key) => sum + (routeWeights.exit.get(key) ?? 0), 0),
    };
  };
  const changes = problem.pieces.filter((p) => p.air && !p.heal && p.dps > 0 && !raid.has(p.uid)).flatMap((unit) => {
    const tile = plan.get(unit.uid);
    const dir = plan.dirOf(unit.uid);
    const original = coverage(unit, tile, dir);
    return placements.get(unit.uid).filter((opt) => opt.tile === tile && opt.dir !== dir).map((opt) => {
      const next = coverage(unit, tile, opt.dir);
      const power = Math.sqrt(unit.dps);
      return { uid: unit.uid, dir: opt.dir, entry: power * (next.entry - original.entry),
        exit: power * (next.exit - original.exit) };
    });
  });
  const options = ['entry', 'exit'].flatMap((window) => changes.filter((x) => x[window] > 0)
    .sort((a, b) => b[window] - a[window]).slice(0, 2));
  return [...new Set(options)].flatMap(({ uid, dir }) => {
    const candidate = new bot.LayoutPlan(plan);
    for (const [member, facing] of plan.dirs) candidate.dirs.set(member, facing);
    candidate.dirs.set(uid, dir);
    return unprotectedBackline(bot, m, ps, problem, candidate, raid).length ? [] : [candidate];
  });
}

export function groundFacingAlternatives(bot, m, ps, problem, plan, raid, focus) {
  const routes = problem.model.routes.filter((route) => !route.fly && route.n > 0 && route.tiles.length);
  if (!routes.length) return [];
  const shooters = problem.pieces.filter((p) => p.ground && !p.heal && !p.block && p.dps > 0 && !raid.has(p.uid));
  if (!shooters.length) return [];
  const guards = new Set(problem.pieces.filter((p) => p.block > 0 && !raid.has(p.uid)).map((p) => plan.get(p.uid)));
  const pathWeights = new Map();
  for (const route of routes) {
    const first = route.tiles.findIndex((tile) => guards.has(tile));
    const weight = route.n * (route.tileTime ?? 1) / route.tiles.length;
    for (let i = 0; i < route.tiles.length; i++) {
      const tile = route.tiles[i];
      const exposure = first < 0 || i <= first ? weight : weight * 0.25;
      pathWeights.set(tile, (pathWeights.get(tile) ?? 0) + exposure);
    }
  }
  const current = new Map(shooters.map(({ uid, rec }) => [uid,
    new Set(bot.rangeTiles(rec, ...coords(plan.get(uid)), plan.dirOf(uid)))]));
  const overlaps = new Map();
  for (const tiles of current.values()) {
    for (const tile of tiles) overlaps.set(tile, (overlaps.get(tile) ?? 0) + 1);
  }
  const placements = legalPlacements(m, ps, problem);
  const watch = groundWatch(routes);
  const guard = watch.paths.map((path) => {
    const stop = path.findIndex((tile) => guards.has(tile));
    return stop < 0 ? Infinity : stop;
  });
  const active = new Set(Object.entries(problem.bonds).filter(([, bond]) => bond.active).map(([id]) => id));
  const baseline = bot.positionalGainForTraining(m, ps, plan);
  const changes = [];
  for (const unit of shooters) {
    const { uid, rec, dps } = unit;
    const tile = plan.get(uid);
    const facing = plan.dirOf(uid);
    const old = current.get(uid);
    const coverage = (tiles) => [...tiles].reduce((sum, cell) => sum + (pathWeights.get(cell) ?? 0)
      / (1 + (overlaps.get(cell) ?? 0) - Number(old.has(cell))), 0);
    const original = coverage(old);
    const records = (unit.rec0?.garrisonIds ?? []).map((id) => ps.gd.garrison(id)).filter(Boolean);
    const growsOnKills = killLayersInRange(records, active);
    const killBefore = growsOnKills ? killContactCoverage(watch, guard, old) : 0;
    for (const opt of placements.get(uid)) {
      if (opt.tile !== tile || opt.dir === facing) continue;
      const next = new bot.LayoutPlan(plan);
      for (const [member, dir] of plan.dirs) next.dirs.set(member, dir);
      next.dirs.set(uid, opt.dir);
      const gain = bot.positionalGainForTraining(m, ps, next);
      const landed = new Set(bot.rangeTiles(rec, ...opt.point, opt.dir));
      const range = Math.sqrt(dps) * (coverage(landed) - original);
      const kill = growsOnKills ? killContactCoverage(watch, guard, landed) - killBefore : 0;
      const prep = gain.layers - baseline.layers;
      const primary = focus ? (gain.byBond?.[focus] ?? 0) - (baseline.byBond?.[focus] ?? 0) : 0;
      if (range <= 0 && kill <= 0 && prep <= 0 && primary <= 0) continue;
      if (!unprotectedBackline(bot, m, ps, problem, next, raid).length) changes.push({ plan: next, range, kill, prep, primary });
    }
  }
  const attack = changes.filter((row) => row.kill > 0 || row.range > 0)
    .sort((a, b) => b.kill - a.kill || b.range - a.range)[0];
  const growth = changes.filter((row) => row.primary > 0 || row.prep > 0)
    .sort((a, b) => b.primary - a.primary || b.prep - a.prep || b.range - a.range)[0];
  return [...new Set([growth, attack].filter(Boolean))].map(({ plan }) => plan);
}

export function generate(bot, m, ps, problem, expired, raid = raidRedeploymentUids(bot, m, ps, problem),
  threats, { wave = m.wave, side, stageTile = (r, c) => [r, c] } = {}) {
  threats ??= normalThreats(m, ps, problem, wave);
  // All unit domains are built from legal tiles, ranges and roster. Old keys and facings are never read.
  const active = new Set(Object.entries(problem.bonds)
    .filter(([, b]) => b.active || b.tier > 0).map(([id]) => id));
  const placements = legalPlacements(m, ps, problem);
  const watch = groundWatch(problem.model.routes);
  const held = new Map(problem.chosen.map((piece) => [piece.uid, piece]));
  const pieces = problem.pieces.map((p) => {
    const unit = traits(fixedRole(p, raid), active, bot.resolveProfile,
      growthTraits(bot, m, ps, p, held.get(p.uid), active));
    const options = placements.get(unit.uid).map(({ tile, point, dir }) => {
      const [row, col] = stageTile(...point);
      const terrain = m.stage.tiles?.[m.stage.rows?.[row]?.[col]];
      const originium = terrain?.special === 'infection';
      const high = problem.map?.get(tile) === 'ranged' || terrain?.height === 'HIGH';
      const cover = new Set(bot.rangeTiles(unit.rec, ...point, dir));
      const [front, behind] = bot.rangeTiles({ rangeGrid: [[0, 1], [0, -1]] }, ...point, dir);
      const raidCover = unit.mobile ? [...cover].filter((key) => watch.tiles.has(key)) : [];
      // Use the current facing and the engine's two-tile landing window.
      const raidLanding = unit.rec0?.position === 'RANGED' || !high
        ? raidCover.filter((key) => gap(point, coords(key)) <= RAID_LANDING_DISTANCE) : [];
      return { tile, dir, cover, point, front, behind, originium, high, raidCover, raidLanding,
        airflow: bot.xAirflowForTraining(problem.model, tile, dir) };
    });
    return { ...unit, options, optionTiles: new Set(options.map((o) => o.tile)) };
  });
  if (pieces.some((p) => !p.options.length)) return [];
  const blockers = pieces.filter((p) => p.block > 0);
  const contacts = contactDomains(blockers, placements, watch);
  const contactTarget = countAssignments(blockers, ({ uid }) => contacts.get(uid));
  const hasHeal = pieces.some(fixedHealer);
  const originMap = Object.values(m.stage.tiles ?? {}).some((t) => t.special === 'infection');
  const shift = originMap && !hasHeal ? 0.12 : 0;
  let total = 0, ranged = 0;
  for (const spawn of wave.spawns) {
    const enemy = ps.gd.enemy(spawn.enemyKey);
    const n = spawn.count ?? 1;
    total += n;
    if (enemy?.applyWay === 'RANGED' || (enemy?.applyWay === 'ALL' && enemy.stats?.rangeRadius >= 1.6)) ranged += n;
  }
  const rangedPressure = ranged / Math.max(1, total);
  const variants = [
    { side: 'red', fraction: 0.23, growth: 0 }, { side: 'blue', fraction: 0.73, growth: 0 },
    { side: 'red', fraction: 0.28, growth: 1 }, { side: 'blue', fraction: 0.80, growth: 1 },
    { side: 'red', fraction: 0.17, growth: 0.6 }, { side: 'blue', fraction: 0.66, growth: 0.6 },
  ];
  // Try a less extreme contact point for each family before settling on the usual anchors.
  if (raid.size && watch.tiles.size) {
    variants.splice(-2);
    variants.unshift({ side: 'red', fraction: 0.35, growth: 0 }, { side: 'blue', fraction: 0.56, growth: 0 });
  }
  const special = [];
  if (threats.shell) {
    special.push({ side: 'red', fraction: 0.23, growth: 0, formation: 'spread' },
      { side: 'blue', fraction: 0.56, growth: 0, formation: 'spread' });
  }
  if (threats.heavy) {
    if (contactTarget >= watch.paths.length) special.push({ side: 'red', fraction: 0.34, growth: 0, formation: 'split' });
    if (contactTarget >= 2 && watch.sharedLength > 0) {
      special.push({ side: 'blue', fraction: 0.85, growth: 0, formation: 'merge' },
        { side: 'blue', fraction: 0.85, growth: 0, formation: 'junction' });
    }
  }
  const hasComponents = pieces.some((unit) => unit.components.some((component) =>
    pieces.some((other) => other !== unit && suitedTo(component, other))));
  if (hasComponents) special.push({ side: 'blue', fraction: 0.68, growth: 1.4, formation: 'components' });
  // Give specialized formations a turn before spending the generation budget on growth variants.
  if (special.length) variants.splice(2, 0, ...special);
  const candidates = [];
  const seen = new Set();
  const forward = ranged > 0 && !(problem.boss && side === 'blue');
  for (const variant of variants) {
    if (side && variant.side !== side) continue;
    if (expired()) break;
    if (variant.formation === 'junction' && candidates.some((row) => row.formation === 'merge')) continue;
    const target = forward
      ? clamp(variant.fraction * (variant.side === 'red' ? 0.62 : 0.56) - 0.08 * rangedPressure - shift, 0.05, 0.43)
      : variant.fraction - shift - 0.12 * rangedPressure;
    const attempts = forward
      ? [{ offset: 0, radius: 3 }, { offset: 0, radius: 4 }, { offset: 0.10, radius: 4 },
        { offset: 0.16, radius: 5 }, { offset: 0.27, radius: 5 }, { offset: 0.40, radius: 5 }]
      : [{ offset: 0 }, { offset: variant.side === 'red' ? 0.17 : -0.12 },
        { offset: variant.side === 'red' ? 0.30 : -0.21 }];
    for (const { offset, radius } of attempts) {
      if (expired()) break;
      const lanes = modelFor(problem, pieces, target + offset, 0);
      if (!lanes.length) break;
      const ranked = beamPlan(bot, pieces, lanes, watch, contactTarget,
        { ...variant, forward, radius, frontlineGrowth: !problem.boss }, hasHeal, rangedPressure, expired);
      if (variant.growth > 0) {
        for (const entry of ranked) entry.value += 0.23 * variant.growth * bot.positionalGainForTraining(m, ps, entry.plan).layers;
        ranked.sort((a, b) => b.value - a.value);
      }
      const found = ranked.find((r) => !seen.has(bot.oracleSigForTraining(r.plan)));
      if (!found && ranked.length && variant.formation) {
        const sig = bot.oracleSigForTraining(ranked[0].plan);
        const same = candidates.find((row) => bot.oracleSigForTraining(row.plan) === sig);
        if (same && !same.formation) {
          same.formation = variant.formation;
          break;
        }
      }
      if (!found) continue;
      seen.add(bot.oracleSigForTraining(found.plan));
      const contact = lanes.find((l) => !l.fly) ?? lanes[0];
      candidates.push({ ...found, side: variant.side, growth: variant.growth, formation: variant.formation,
        rangedPressure, forward, radius,
        contact: contact.anchor, contactIndex: contact.index, pathLength: contact.tiles.length,
        maxTeamDistance: Math.max(...[...found.plan.values()].map((tile) => gap(contact.point, coords(tile)))) });
      break;
    }
  }
  return candidates;
}
