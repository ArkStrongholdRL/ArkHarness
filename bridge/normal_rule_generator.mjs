const DIRECTIONS = ['RIGHT', 'UP', 'DOWN', 'LEFT'];
const WIDTH = 14;
const RAID_LANDING_DISTANCE = 2;
const CONTROL_DURATION = /(?:^|[@_])(?:stun|sleep)(?:$|_(?:main|duration|time)$)/;
// Regulation season I: the equipped skill is what determines the activation rhythm.
const FREQUENT_SKILLS = new Set([
  'skchr_qiubai_1', // 仇白
  'skchr_f12yin_1', // 山
  'skchr_archet_1', // 空弦
  'skchr_jaksel_1', // 杰克
  'skchr_papyrs_1', // 莎草
]);
const FREQUENT_ELITE_SKILLS = new Set([
  'skchr_liesel_2', // 复奏
  'skchr_chnut_1', // 褐果
  'skchr_tinman_2', // 锡人
]);
const WAVE_DEPENDENT_SKILLS = new Set([
  'skchr_tinman_2', 'skchr_liesel_2', 'skchr_chnut_1',
  'skchr_vulpis_3', // 忍冬
  'skchr_greyy2_2', // 承曦格雷伊
  'skchr_cqbw_2', // W
  'skchr_lmlee_2', // 老鲤
  'skchr_thorn2_2', // 引星棘刺
  'skchr_gravel_1', 'skchr_gravel_2', // 砾
  'skchr_skadi_2', // 斯卡蒂
  'skchr_aglina_3', // 安洁莉娜
  'skchr_meteo_1', // 陨星
]);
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
  const heavyEntries = new Set(spawns.flatMap(({ enemyKey, preview, routeIndex }) => {
    const enemy = ps.gd.enemy(enemyKey);
    if (preview?.elite !== true || enemy?.isFlyEnemy !== false || enemy.applyWay === 'NONE') return [];
    const entry = wave.routes?.[routeIndex]?.start;
    return Array.isArray(entry) ? [entry.join(',')] : [];
  }));
  return {
    shell: spawns.some(({ enemyKey }) => SHELL_ENEMIES.has(enemyKey)),
    heavy: ground.paths.length > 1 && heavyEntries.size > 0,
    heavyEntries,
  };
}

export function heavyLaneCoverage(bot, problem, plan, raid, entries) {
  const paths = groundWatch(problem.model.routes).paths.filter((path) => entries.has(path[0]));
  if (!paths.length) return [];
  const units = problem.pieces.filter((p) => !raid.has(p.uid)).map((p) => {
    const tile = plan.get(p.uid);
    return { ...p, tile, cover: new Set(bot.rangeTiles(p.rec, ...coords(tile), plan.dirOf(p.uid))) };
  });
  return paths.map((path) => {
    const blockers = path.flatMap((tile, index) => units.filter((p) => p.tile === tile && p.block > 0)
      .map((p) => ({ uid: p.uid, tile, index })));
    const first = blockers[0];
    const fireAt = (tile, exclude) => units.reduce((sum, p) => sum
      + (p.uid !== exclude && p.ground && !p.heal && p.cover.has(tile) ? Math.max(0, p.dps) : 0), 0);
    const approach = path.slice(0, first ? first.index + 1 : path.length);
    const exit = path.slice(first ? first.index + 1 : 0);
    const approachFire = approach.reduce((sum, tile) => sum + fireAt(tile, first?.uid), 0);
    const exitFire = exit.reduce((sum, tile) => sum + fireAt(tile, first?.uid), 0);
    return { entry: path[0], first: first?.uid, firstTile: first?.tile, reserve: blockers[1]?.uid,
      contactFire: first ? fireAt(first.tile, first.uid) : 0, approachFire, exitFire,
      // Score coverage of the contact and its approach when the lead blocker's own damage is unavailable.
      score: first ? (approachFire + fireAt(first.tile, first.uid)) / Math.max(1, approach.length) : 0 };
  });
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
      probability: bb.prob ?? 1, killCount: Math.max(1, bb.kill_count ?? 1), bonds,
      self: kind === 'bond_self',
      rear: kind === 'bond_allinrange' && bbStr.bond_range_id === 'b-4',
      adjacent: bbStr.range_id === 'x-4',
    }];
  });
}

function layerComponents(gd, records) {
  const caps = new Map();
  const extra = [];
  const skills = [];
  for (const g of records) {
    const { bbStr = {} } = g;
    const granted = gd.garrison(bbStr.give_garrison_id ?? bbStr.give_garrion_id ?? '');
    if (g.battleRuneKey === 'give_garrison_to_front'
        && granted?.effectKey === 'act3autochess_gar_effect_ex_bond_cnt' && granted.bb?.extra_cnt > 0) {
      extra.push({
        kind: 'extra', id: granted.garrisonId, scope: 'front',
        extra: granted.bb.extra_cnt, needs: bondIds(bbStr.check_bond_id),
      });
    }
    if (g.eventType === 'IN_BATTLE' && g.desc?.includes('身前一格') && !g.desc.includes('所有')
        && granted?.bbStr?.garrison_event_key === 'gar_event_useskill'
        && granted.bbStr.bond_type === 'bond_self' && granted.bbStr.garrison_type === 'garrison_add_bond'
        && granted.bb?.bond_add_count > 0 && granted.bb.bond_add_as_tmp !== 1) {
      skills.push({ kind: 'skill', id: granted.garrisonId, scope: 'front',
        amount: granted.bb.bond_add_count, cap: granted.bb.max_add_count_per_battle || Infinity,
        needs: bondIds(bbStr.check_bond_id) });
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
  return [...extra, ...caps.values(), ...skills];
}

function hasControlSkill(piece) {
  return Object.entries(piece.skill?.bb ?? {})
    .some(([key, duration]) => duration > 0 && CONTROL_DURATION.test(key));
}

function activeLayerBonds(gd, problem) {
  return new Set(Object.entries(problem.bonds)
    .filter(([id, b]) => (b.active || b.tier > 0) && !(gd.regulationLayers && gd.bond(id)?.noStack))
    .map(([id]) => id));
}

const bondCredit = (bonds, focus) => bonds.length + Number(bonds.includes(focus));

function prepTriggers(records) {
  return records.flatMap(({ eventType, effectKey, bb, bbStr }) => {
    if (eventType !== 'SERVER_PREP_START' || (bbStr?.event ?? 'SERVER_GAIN') !== 'SERVER_GAIN') return [];
    if (effectKey === 'SERVER_TRIGGER_ANOTHER' && bbStr?.scope === 'front') return [1];
    return effectKey === 'SERVER_TRIGGER_FRONT_COUNT' ? [clamp(Math.floor(bb?.count ?? 1), 0, 8)] : [];
  });
}

const GAIN_RESOURCE_EFFECTS = new Set(['SERVER_GAIN_EQUIP', 'SERVER_POOL_EQUIP',
  'SERVER_GAIN_SPECIAL_REFRESH_BOND_CHAR', 'SERVER_GAIN_FREE_REFRESH_COUNT', 'SERVER_GAIN_FREE_REFRESH_UPGRADE_COUNT']);

function gainEffects(gd, ps, records, own, active) {
  return records.flatMap((trait) => {
    const { garrisonId, eventType, effectKey, bb = {}, bbStr = {}, desc = '' } = trait;
    if (eventType !== 'SERVER_GAIN') return [];
    if (GAIN_RESOURCE_EFFECTS.has(effectKey)) {
      if (effectKey === 'SERVER_GAIN_EQUIP' && !gd.item(bbStr.chess)) return [];
      const amount = effectKey === 'SERVER_GAIN_SPECIAL_REFRESH_BOND_CHAR' ? 1 : bb.count ?? 1;
      return amount > 0 ? [{ garrisonId, amount }] : [];
    }
    const self = effectKey === 'SERVER_ADD_BOND_CHESS_ALL';
    const listed = ['SERVER_ADD_BOND', 'SERVER_ADD_BOND_UPGRADE_LAYER', 'SERVER_ADD_MULTIPLE_BOND'].includes(effectKey);
    const shop = effectKey === 'SERVER_ADD_BOND_METHOD' && bbStr.add_method === 'shoplv';
    if (!(self || listed || shop)) return [];
    const counts = effectKey === 'SERVER_ADD_MULTIPLE_BOND' ? bondIds(bbStr.count).map(Number) : [];
    const requiresActive = !desc.includes('无需激活') && /已激活|激活且/.test(desc);
    return (self ? own : bondIds(bbStr.bond)).flatMap((bond, i) => {
      const record = gd.bond(bond);
      if (!record || (gd.regulationLayers && record.noStack) || (requiresActive && !active.has(bond))) return [];
      const amount = shop ? Math.min(bb.max ?? Infinity, ps.shop.level * (bb.multi ?? 1))
        : counts[i] ?? counts.at(-1) ?? bb.count ?? 0;
      return amount > 0 ? [{ garrisonId, bond, amount }] : [];
    });
  });
}

function frontTiles(bot, point, dir, count) {
  return bot.rangeTiles({ rangeGrid: Array.from({ length: count }, (_, i) => [0, i + 1]) }, ...point, dir);
}

function prepLink(unit, option, other, target) {
  if (!unit.triggers.length) return [];
  const distance = option.ahead.indexOf(target.tile);
  return distance >= 0 && unit.triggers.some((count) => distance < count) ? other.gainEffects : [];
}

function prepGrants(records, active, round) {
  return records.flatMap((trait) => {
    const { garrisonId, effectKey, eventType, bb = {}, bbStr = {} } = trait;
    if (!['SERVER_PREP_START', 'SERVER_PREP_FIN'].includes(eventType)) return [];
    const phase = { garrisonId, eventType };
    const behind = bbStr.dir === 'behind';
    if (effectKey === 'SERVER_ADD_BOND_POSITION' && bb.count > 0) {
      return [{ ...phase, kind: 'position', amount: bb.count, behind }];
    }
    if (effectKey === 'SERVER_ADD_BOND_POSITION_COUNT_SELL_PRICE' && (bb.multi ?? 1) > 0) {
      return [{ ...phase, kind: 'position', sale: true, amount: bb.multi ?? 1, behind }];
    }
    const bonds = bondIds(bbStr.bond).filter((id) => active.has(id));
    if (effectKey === 'SERVER_ADD_BOND_METHOD' && bbStr.add_method === 'same_row' && bonds.length) {
      return [{ ...phase, kind: 'row', amount: bb.multi ?? 1, cap: bb.max ?? Infinity, bonds }];
    }
    if (effectKey === 'SERVER_ADD_BOND_BOARD_SELL_PRICE' && bonds.length) {
      return [{ ...phase, kind: 'board-sale', amount: bb.multi ?? 1, cap: bb.max ?? Infinity, bonds }];
    }
    if (effectKey === 'SERVER_ADD_BOND_METHOD' && bbStr.add_method === 'round_gain_char' && bonds.length) {
      const amount = Math.min(bb.max ?? Infinity, (round?.gainedChess ?? 0) * (bb.multi ?? 1));
      return [{ ...phase, kind: 'fixed', amount, bonds }];
    }
    if (effectKey === 'SERVER_ADD_BOND' && !bbStr.conditionkey && bonds.length && bb.count > 0) {
      return [{ ...phase, kind: 'fixed', amount: bb.count, bonds }];
    }
    if (effectKey === 'SERVER_ADD_BOND_CHESS_ALL' && bb.count > 0) {
      return [{ ...phase, kind: 'self', amount: bb.count }];
    }
    return [];
  });
}

function directLayerAmount(grant, target) {
  return grant.sale ? grant.amount * target.sellPrice : grant.amount;
}

function positionLink(unit, option, other, target) {
  if (!other.activeBonds.length) return [];
  return unit.position.filter((grant) => target.tile === (grant.behind ? option.behind : option.front));
}

function prepCopyValue(unit, donor, focus) {
  return donor.prep.filter((grant) => grant.eventType === unit.copy?.eventType)
    .reduce((sum, grant) => {
      if (grant.kind === 'position') {
        return sum + directLayerAmount(grant, unit) * bondCredit(unit.activeBonds, focus)
          + (grant.behind ? 0 : directLayerAmount(grant, donor) * bondCredit(donor.activeBonds, focus));
      }
      const value = grant.kind === 'row' || grant.kind === 'board-sale'
        ? Math.min(grant.cap, grant.amount * 3) : grant.amount;
      return sum + value * bondCredit(grant.bonds ?? unit.activeBonds, focus);
    }, 0);
}

function growthTraits(bot, m, ps, piece, held, active) {
  const own = held && bot.pieceBonds ? bot.pieceBonds(ps.gd, held, m.rules) : piece.rec0?.bonds ?? [];
  const records = (piece.rec0?.garrisonIds ?? []).map((id) => ps.gd.garrison(id)).filter(Boolean);
  const production = layerSources(records, own, active);
  const prep = prepGrants(records, active, ps.round);
  const copy = records.find((trait) => trait.effectKey === 'SERVER_FRONT_SAME_EFFECT_PREP_FIN'
    || trait.effectKey === 'SERVER_FRONT_SAME_EFFECT_PREP_START');
  const control = production.filter((source) => source.adjacent
    && source.event?.endsWith('allyenemy_sleepstun_inrange'));
  return { own, records, production, activeBonds: own.filter((id) => active.has(id)),
    components: layerComponents(ps.gd, records), prep, copy, hasSkill: Boolean(piece.skill),
    sellPrice: held ? ps.sellPriceOf(held) : 0,
    position: prep.filter((grant) => grant.kind === 'position'),
    rows: prep.filter((grant) => grant.kind === 'row'),
    deployment: production.filter((source) => source.event?.endsWith('onstart_inrange')),
    selfControl: control.length > 0 && hasControlSkill(piece), controlSelf: control.filter((source) => source.self),
    controlRear: control.filter((source) => source.rear), triggers: prepTriggers(records),
    gainEffects: gainEffects(ps.gd, ps, records, own, active) };
}

// Approximate viable triggers from the reachable approach and contact tiles. Rehearsal credits actual triggers.
function controlEvents(unit, option, lanes) {
  if (!unit.selfControl || unit.mobile || !(unit.controlSelf.length || unit.controlRear.length)) return 0;
  return lanes.reduce((total, lane) => {
    if (!(lane.fly ? unit.air : unit.ground)) return total;
    const reachable = [lane.anchor, ...lane.front].filter((tile) => option.cover.has(tile)
      && gap(option.point, coords(tile)) <= 1).length;
    return total + lane.weight * lane.n * reachable / (1 + lane.front.length);
  }, 0);
}

function controlLayers(sources, events, bondCredit) {
  return bondCredit * sources.reduce((total, source) =>
    total + Math.min(source.cap, events * source.amount * source.probability), 0);
}

function suitedTo(component, unit) {
  if (component.needs.length && !component.needs.some((id) => unit.own.includes(id))) return false;
  if (component.kind === 'skill') return unit.hasSkill && unit.activeBonds.length > 0 && !unit.mobile
    && !unit.records.some(({ garrisonId }) => garrisonId === component.id);
  return unit.production.some((source) => component.kind === 'extra' || Number.isFinite(source.cap));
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
  if (component.kind === 'skill') return Math.min(component.amount * 2, component.cap) * target.bondCredit;
  const exposure = exposureToWave(option, lanes);
  return target.production.reduce((sum, source) => {
    let events;
    if (source.event.endsWith('enemykilled_inrange')) events = exposure / source.killCount;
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
    if (t.effectKey === 'SERVER_ADD_BOND_POSITION_COUNT_SELL_PRICE') {
      return [{ behind: t.bbStr?.dir === 'behind', value: t.bb?.multi ?? 1, sale: true }];
    }
    return [];
  });
  const bonds = g.own.filter((id) => active.has(id));
  return { ...piece, ...g, attacker: !!(piece.dps > 0 && !piece.heal && (piece.ground || piece.air)),
    acceptsHeal: acceptsDirectHealing(piece.rec0, resolveProfile), kill, freeze, control, cold, grants, bonds };
}

// A wave can contain several spawn rows at the same entry. Rank entries once
// and account for the bodies arriving together, including heavier enemies.
function entrancePressure(wave, watch) {
  const entries = new Map(watch.paths.map((path) => [path[0], 0]));
  const groups = new Map();
  for (const { routeIndex, count = 1, preview, time = 0 } of wave.spawns ?? []) {
    const entry = wave.routes?.[routeIndex]?.start?.join(',');
    if (!entries.has(entry) || preview?.fly) continue;
    const weight = count * (preview?.elite ? 1.5 : 1);
    entries.set(entry, entries.get(entry) + weight);
    const window = Math.floor(time / 15);
    const waves = groups.get(entry) ?? new Map();
    waves.set(window, (waves.get(window) ?? 0) + weight);
    groups.set(entry, waves);
  }
  return [...entries].map(([entry, weight]) => ({
    entry, pressure: weight + Math.max(0, ...(groups.get(entry)?.values() ?? [])),
  })).sort((a, b) => b.pressure - a.pressure);
}

function modelFor(problem, pieces, fraction, rangedPressure, entranceTargets, sharedContact) {
  const routes = problem.model.routes.filter((r) => r.tiles.length > 0 && r.n > 0);
  const blockOptions = new Set(pieces.filter((piece) => piece.block > 0).flatMap((p) => p.options.map((o) => o.tile)));
  const healableBlockOptions = new Set(pieces.filter((piece) => piece.block > 0 && piece.acceptsHeal)
    .flatMap((piece) => [...piece.optionTiles]));
  const total = routes.reduce((s, r) => s + r.n * Math.sqrt(r.hp), 0);
  return routes.map((r) => {
    const contact = !r.fly ? entranceTargets?.get(r.tiles[0]) ?? fraction : fraction;
    const shared = !r.fly && sharedContact ? r.tiles.indexOf(sharedContact) : -1;
    const target = shared >= 0 ? shared
      : Math.round(clamp(contact - rangedPressure * 0.12, 0.05, 0.9) * (r.tiles.length - 1));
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
  const primary = lanes.find((l) => l.tiles[0] === variant.mainEntrance && !l.fly)
    ?? lanes.find((l) => !l.fly) ?? lanes[0];
  let value = rangeBonus(unit, option, lanes, variant.forward || Boolean(variant.sharedContact));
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
  if (variant.entranceTargets && unit.ground && unit.attacker && !unit.mobile) {
    value += lanes.reduce((sum, lane) => {
      if (lane.fly) return sum;
      const support = Number(option.cover.has(lane.anchor)) + 0.5 * Number(option.cover.has(lane.tiles[lane.index - 1]));
      return sum + lane.weight * support * Math.min(2.2, Math.sqrt(unit.dps / 150));
    }, 0);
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
  if (option.controlEvents > 0) {
    value += 0.45 * variant.growth * controlLayers(unit.controlSelf, option.controlEvents, unit.bondCredit);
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
  if (target.tile === option.behind) {
    const controlled = option.controlEvents > 0
      ? controlLayers(unit.controlRear, option.controlEvents, other.bondCredit) : 0;
    const external = unit.control && onContact ? other.bonds.length : 0;
    out += 0.45 * growth * Math.max(controlled, external);
  }
  for (const grant of unit.grants) {
    if (target.tile !== (grant.behind ? option.behind : option.front)) continue;
    out += 0.22 * growth * grant.value * other.bonds.length * (grant.sale ? other.rec0?.sellPrice ?? 0 : 1);
  }
  for (const grant of positionLink(unit, option, other, target)) {
    out += 0.9 * growth * directLayerAmount(grant, other) * other.bondCredit;
  }
  if (unit.copy && option.front === target.tile) out += 0.75 * growth * prepCopyValue(unit, other, unit.focus);
  if (option.point[0] === target.point[0]) {
    for (const row of unit.rows) out += 0.65 * growth * row.amount * bondCredit(row.bonds, unit.focus);
  }
  if (option.cover.has(target.tile)) {
    for (const trigger of unit.deployment) {
      out += 0.65 * growth * trigger.amount * trigger.bonds * (other.mobile ? 2 : 1);
    }
  }
  for (const component of matchingComponents(unit, option, other, target)) {
    const gain = componentGain(component, other, target, lanes);
    const credit = 0.7 + 0.27 * Math.min(24, gain);
    out += growth * (component.kind === 'cap' && !gain ? 0 : credit);
  }
  for (const gain of prepLink(unit, option, other, target)) out += 0.9 * growth * gain.amount;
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

export function legalPlacements(m, ps, problem, { allowCannonContact = false } = {}) {
  const tokens = [...ps.board].filter(([, piece]) => piece.kind === 'token');
  const chosen = new Map(problem.chosen.map((piece) => [piece.uid, piece]));
  return new Map(problem.pieces.map((unit) => {
    const facing = problem.facings?.get(unit.uid);
    const directions = facing ? [facing] : DIRECTIONS;
    const dependents = tokens.filter(([, token]) => token.ownerUid === unit.uid);
    const tiles = unit.legal.flatMap((tile) => {
      const point = coords(tile);
      if (!problem.boss && !safeNormalTile(m.stageId, point)
        && !(allowCannonContact && m.stageId.endsWith('_m10'))) return [];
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

function placedGrowth(bot, m, ps, problem, plan) {
  const active = activeLayerBonds(ps.gd, problem);
  const held = new Map(problem.chosen.map((piece) => [piece.uid, piece]));
  return problem.pieces.map((piece) => {
    const { uid } = piece;
    const tile = plan.get(uid);
    const point = coords(tile);
    const dir = plan.dirOf(uid);
    const unit = { uid, mobile: piece.mobile, ...growthTraits(bot, m, ps, piece, held.get(uid), active) };
    const ahead = frontTiles(bot, point, dir, Math.max(1, ...unit.triggers));
    const [behind] = bot.rangeTiles({ rangeGrid: [[0, -1]] }, ...point, dir);
    return { unit: { ...unit, bondCredit: bondCredit(unit.activeBonds,
      ps._upperPrimary ?? ps._botSelf?.plan?.bonds?.[0]?.id) },
      opt: { tile, point, front: ahead[0], behind, ahead, cover: new Set(bot.rangeTiles(piece.rec, ...point, dir)) } };
  });
}

export function placedLayerComponents(bot, m, ps, problem, plan) {
  const placed = placedGrowth(bot, m, ps, problem, plan);
  const given = new Set();
  const links = [];
  for (const { unit, opt } of placed) {
    for (const { unit: other, opt: target } of placed) {
      if (unit === other) continue;
      for (const c of matchingComponents(unit, opt, other, target)) {
        const key = `${other.uid}|${c.id}`;
        if ((c.kind === 'extra' || c.kind === 'skill') && given.has(key)) continue;
        given.add(key);
        const effect = c.kind === 'extra' ? { extra: c.extra }
          : c.kind === 'skill' ? { perSkill: c.amount, cap: c.cap } : { factor: c.factor, add: c.add };
        links.push({ from: unit.uid, to: other.uid, kind: c.kind, ...effect });
      }
    }
  }
  return links;
}

export function extraLayerLinks(bot, m, ps, problem, plan) {
  const placed = placedGrowth(bot, m, ps, problem, plan);
  return placed.flatMap(({ unit, opt }) => unit.components.filter((c) => c.kind === 'extra').map((component) => {
    const targets = placed.filter(({ unit: other }) => other !== unit && suitedTo(component, other));
    const selected = targets.find(({ opt: target }) => reachesComponent(component, opt, target));
    return { from: unit.uid, eligible: targets.map(({ unit: other }) => other.uid),
      ...(selected ? { to: selected.unit.uid } : {}), extra: component.extra };
  }));
}

export function prepGainLinks(bot, m, ps, problem, plan) {
  const placed = placedGrowth(bot, m, ps, problem, plan);
  return placed.flatMap(({ unit, opt }) => {
    if (!unit.triggers.length) return [];
    const targets = placed.filter(({ unit: other }) => other !== unit && other.gainEffects.length);
    return [{ from: unit.uid, eligible: targets.map(({ unit: other }) => other.uid),
      triggers: targets.flatMap(({ unit: other, opt: target }) => prepLink(unit, opt, other, target)
        .map((gain) => ({ to: other.uid, ...gain }))) }];
  });
}

function prepLinkForPlan(source, grant, at, placed, copyFrom) {
  const { unit, opt } = source;
  const common = { from: unit.uid, ...grant, ...(copyFrom ? { copiedFrom: copyFrom.uid, copyId: unit.copy.garrisonId } : {}) };
  if (grant.kind === 'position') {
    const eligible = placed.filter(({ unit: other }) => other !== unit && other.activeBonds.length);
    const target = at.get(grant.behind ? opt.behind : opt.front)?.unit;
    const recipients = [unit, target].filter((member) => member?.activeBonds.length)
      .map((member) => ({ to: member.uid, bonds: member.activeBonds, amount: directLayerAmount(grant, member) }));
    return { ...common, eligible: eligible.map(({ unit: member }) => member.uid), recipients };
  }
  const row = grant.kind === 'row' ? placed.filter(({ opt: target }) => target.point[0] === opt.point[0]) : [];
  const base = grant.kind === 'board-sale' ? placed.reduce((sum, { unit: member }) => sum + member.sellPrice, 0)
    : grant.kind === 'row' ? row.length : 1;
  const amount = Math.min(grant.cap ?? Infinity, grant.amount * base);
  return { ...common, ...(row.length ? { row: row.map(({ unit: member }) => member.uid) } : {}),
    recipients: [{ to: unit.uid, amount, bonds: grant.bonds ?? unit.activeBonds }] };
}

function copyDonor(source, at) {
  const { copy } = source.unit;
  const visited = new Set([source.unit.uid]);
  let target = at.get(source.opt.front);
  for (let depth = 0; depth < 8 && target && !visited.has(target.unit.uid); depth++) {
    visited.add(target.unit.uid);
    const traits = target.unit.records.filter(({ eventType }) => eventType === copy.eventType);
    if (!traits.length) break;
    if (!traits.every(({ effectKey }) => effectKey === copy.effectKey)) return target.unit;
    target = at.get(target.opt.front);
  }
  return null;
}

export function positionLayerLinks(bot, m, ps, problem, plan) {
  const placed = placedGrowth(bot, m, ps, problem, plan);
  const at = new Map(placed.map((entry) => [entry.opt.tile, entry]));
  return placed.flatMap((source) => {
    const direct = [...source.unit.position, ...source.unit.rows].map((grant) => prepLinkForPlan(source, grant, at, placed));
    if (!source.unit.copy) return direct;
    const donor = copyDonor(source, at);
    const copied = donor?.prep.filter(({ eventType }) => eventType === source.unit.copy.eventType) ?? [];
    return [...direct, ...copied.map((grant) => prepLinkForPlan(source, grant, at, placed, donor))];
  });
}

export function deploymentLayerLinks(bot, m, ps, problem, plan) {
  const placed = placedGrowth(bot, m, ps, problem, plan);
  return placed.flatMap(({ unit, opt }) => unit.deployment.map(({ amount, cap }) => ({
    from: unit.uid, amount, cap,
    covers: placed.filter(({ opt: other }) => opt.cover.has(other.tile)).map(({ unit: other }) => other.uid),
  })));
}

export function positionalSwapAlternatives(bot, m, ps, problem, plan, raid) {
  const relative = positionLayerLinks(bot, m, ps, problem, plan)
    .filter((link) => link.kind === 'position' && !link.copiedFrom);
  if (!relative.length) return [];
  const legal = legalPlacements(m, ps, problem);
  const opposite = { RIGHT: 'LEFT', LEFT: 'RIGHT', UP: 'DOWN', DOWN: 'UP' };
  const alternatives = [];
  for (const { from, recipients } of relative) {
    const target = recipients.find(({ to, amount }) => to !== from && amount > 0);
    if (!target) continue;
    const { to } = target;
    const sourceTile = plan.get(from);
    const targetTile = plan.get(to);
    const dir = opposite[plan.dirOf(from)];
    if (!legal.get(from)?.some((slot) => slot.tile === targetTile && slot.dir === dir)
        || !legal.get(to)?.some((slot) => slot.tile === sourceTile && slot.dir === plan.dirOf(to))) continue;
    const swapped = new bot.LayoutPlan(plan);
    for (const [uid, facing] of plan.dirs) swapped.dirs.set(uid, facing);
    swapped.set(from, targetTile);
    swapped.set(to, sourceTile);
    swapped.dirs.set(from, dir);
    if (unprotectedBackline(bot, m, ps, problem, swapped, raid).length) continue;
    const front = frontlineDeployment(bot, m, ps, problem, swapped, raid);
    if (front.placed === front.capacity) alternatives.push(swapped);
    if (alternatives.length === 2) break;
  }
  return alternatives;
}

export function traitFacingAlternative(bot, m, ps, problem, plan, raid, focus) {
  const placed = placedGrowth(bot, m, ps, problem, plan);
  const at = new Map(placed.map((entry) => [entry.opt.tile, entry]));
  const placements = legalPlacements(m, ps, problem);
  const lanes = problem.model.routes.filter((route) => route.n > 0 && route.tiles.length)
    .map((route) => ({ n: route.n, around: route.tiles }));
  const pieces = new Map(problem.pieces.map((p) => [p.uid, p]));
  const value = (unit, option) => {
    let result = 0;
    const front = at.get(option.front);
    if (front && unit !== front.unit) {
      const cover = new Set(bot.rangeTiles(pieces.get(front.unit.uid).rec, ...front.opt.point, plan.dirOf(front.unit.uid)));
      result += matchingComponents(unit, option, front.unit, front.opt)
        .reduce((sum, c) => sum + componentGain(c, front.unit, { ...front.opt, cover }, lanes), 0);
    }
    for (const tile of new Set([option.front, option.behind])) {
      const other = at.get(tile);
      if (!other) continue;
      for (const grant of positionLink(unit, option, other.unit, other.opt)) {
        result += directLayerAmount(grant, other.unit) * bondCredit(other.unit.activeBonds, focus);
      }
    }
    if (unit.copy && front) result += prepCopyValue(unit, front.unit, focus);
    for (const trigger of unit.deployment) {
      result += placed.filter(({ opt: other }) => option.cover.has(other.tile)).length * trigger.amount * trigger.bonds;
    }
    for (const tile of option.ahead) {
      const other = at.get(tile);
      if (!other) continue;
      for (const gain of prepLink(unit, option, other.unit, other.opt)) {
        result += gain.amount * (gain.bond && gain.bond === focus ? 2 : 1);
      }
    }
    return result;
  };
  const alternatives = [];
  for (const { unit, opt } of placed) {
    if (!unit.triggers.length && !unit.position.length && !unit.copy && !unit.deployment.length
        && !unit.components.some((c) => c.scope === 'front')) continue;
    const baseline = value(unit, opt);
    for (const { dir, tile } of placements.get(unit.uid)) {
      if (tile !== opt.tile || dir === plan.dirOf(unit.uid)) continue;
      const ahead = frontTiles(bot, opt.point, dir, Math.max(1, ...unit.triggers));
      const [behind] = bot.rangeTiles({ rangeGrid: [[0, -1]] }, ...opt.point, dir);
      const cover = new Set(bot.rangeTiles(pieces.get(unit.uid).rec, ...opt.point, dir));
      const gain = value(unit, { ...opt, ahead, front: ahead[0], behind, cover }) - baseline;
      if (gain > 0) alternatives.push({ uid: unit.uid, dir, gain });
    }
  }
  alternatives.sort((a, b) => b.gain - a.gain);
  for (const { uid, dir } of alternatives) {
    const candidate = new bot.LayoutPlan(plan);
    for (const [member, facing] of plan.dirs) candidate.dirs.set(member, facing);
    candidate.dirs.set(uid, dir);
    if (!unprotectedBackline(bot, m, ps, problem, candidate, raid).length) return candidate;
  }
  return null;
}

function formationFits(formation, watch, picks) {
  if (formation === 'control-growth') {
    return picks.some(({ unit, opt }) => opt.controlEvents > 0 && (
      unit.controlSelf.length && unit.bondCredit > 0
      || unit.controlRear.length && picks.some(({ unit: other, opt: target }) =>
        target.tile === opt.behind && other.bondCredit > 0)));
  }
  if (['components', 'layer-cap', 'layer-bonus', 'skill-grant'].includes(formation)) {
    const required = { 'layer-cap': 'cap', 'layer-bonus': 'extra', 'skill-grant': 'skill' }[formation];
    return picks.some(({ unit, opt }) => picks.some(({ unit: other, opt: target }) => unit !== other
      && matchingComponents(unit, opt, other, target).some((component) => !required || component.kind === required)));
  }
  if (formation === 'gain-trigger') return picks.some(({ unit, opt }) => picks.some(({ unit: other, opt: target }) =>
    unit !== other && prepLink(unit, opt, other, target).length));
  if (formation === 'position-growth') return picks.some(({ unit, opt }) => picks.some(({ unit: other, opt: target }) =>
    unit !== other && positionLink(unit, opt, other, target).length));
  if (formation === 'prep-copy') return picks.some(({ unit, opt }) => unit.copy && picks.some(({ unit: other, opt: target }) =>
    unit !== other && opt.front === target.tile && prepCopyValue(unit, other, unit.focus) > 0));
  if (formation === 'row-growth') return picks.some(({ unit, opt }) => unit.rows.length && picks.some(({ unit: other, opt: target }) =>
    unit !== other && opt.point[0] === target.point[0]));
  if (formation === 'deploy-growth') return picks.some(({ unit, opt }) => unit.deployment.length && picks.some(({ unit: other, opt: target }) =>
    unit !== other && opt.cover.has(target.tile)));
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
  const primary = lanes.find((l) => l.tiles[0] === variant.mainEntrance && !l.fly)
    ?? lanes.find((l) => !l.fly) ?? lanes[0];
  const twoBlockerMerge = variant.formation === 'merge' && pieces.filter((p) => p.block > 0).length === 2;
  const shared = twoBlockerMerge ? new Set(watch.paths[0].slice(watch.junction[0])) : null;
  const contactTail = variant.sharedContact
    ? new Set(watch.paths[0].slice(watch.paths[0].indexOf(variant.sharedContact))) : null;
  const domains = new Map(pieces.map((p) => [p.uid, p.options.filter((opt) =>
    (!variant.forward || gap(primary.point, opt.point) <= variant.radius)
    && (!contactTail || p.block <= 0 || contactTail.has(opt.tile) || !watch.tiles.has(opt.tile))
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
  const entranceLanes = variant.entranceTargets ? [...new Map(lanes.filter((lane) => !lane.fly)
    .map((lane) => [lane.tiles.join('|'), lane])).values()] : [];
  let beam = [{ picks: [], value: 0, covered: new Set(), used: new Set(),
    guard: emptyLanes, exposure: emptyLanes, frontline: 0 }];
  for (const [depth, unit] of order.entries()) {
    if (expired()) return [];
    const options = domains.get(unit.uid).map((position) => {
      const events = variant.growth ? controlEvents(unit, position, lanes) : 0;
      const opt = events > 0 ? { ...position, controlEvents: events } : position;
      return { opt, value: optionScore(unit, opt, lanes, variant, hasHeal, rangedPressure),
        indices: checkGuard ? watch.indices(opt.tile) : null };
    });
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
        if (variant.entranceTargets) {
          for (const lane of entranceLanes) {
            const laneWeight = lane.tiles[0] === variant.mainEntrance ? 1 : 0.55;
            const contact = lane.tiles.indexOf(opt.tile);
            if (unit.block > 0 && contact >= 0) {
              formationBonus += laneWeight * (contact === lane.index ? 5 : Math.abs(contact - lane.index) === 1 ? 2 : 0);
              for (const { unit: helper, opt: support } of state.picks) {
                if (helper.attacker && helper.ground && !helper.mobile && support.cover.has(opt.tile)) {
                  formationBonus += laneWeight * Math.max(0, 2 - Math.abs(contact - lane.index));
                }
              }
            }
            if (unit.attacker && unit.ground && !unit.mobile) {
              for (const { unit: defender, opt: guard } of state.picks) {
                const at = lane.tiles.indexOf(guard.tile);
                if (defender.block > 0 && at >= 0 && opt.cover.has(guard.tile)) {
                  formationBonus += laneWeight * Math.max(0, 2 - Math.abs(at - lane.index));
                }
              }
            }
          }
        }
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
        if (variant.sharedContact && !picks.some(({ unit, opt }) =>
          unit.block > 0 && opt.tile === variant.sharedContact)) continue;
        if (!formationFits(variant.formation, watch, picks)) continue;
        if (variant.entranceTargets) {
          const defended = new Set(entranceLanes.filter((lane) => picks.some(({ unit, opt }) => {
            const at = lane.tiles.indexOf(opt.tile);
            return unit.block > 0 && at >= 0 && Math.abs(at - lane.index) <= 1;
          })).map((lane) => lane.tiles[0]));
          if (!defended.has(variant.mainEntrance)
              || (variant.formation === 'entrance-split' && defended.size < variant.entranceTargets.size)) continue;
        }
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
  const active = activeLayerBonds(ps.gd, problem);
  const held = new Map(problem.chosen.map((piece) => [piece.uid, piece]));
  const credit = new Map(problem.pieces.map((piece) => {
    const operator = held.get(piece.uid);
    const bonds = operator && bot.pieceBonds ? bot.pieceBonds(ps.gd, operator, m.rules) : piece.rec0?.bonds ?? [];
    return [piece.uid, bondCredit(bonds.filter((id) => active.has(id)), focus)];
  }));
  const control = new Map(problem.pieces.filter((p) => !raid.has(p.uid) && p.ground && hasControlSkill(p))
    .flatMap((piece) => {
      const traits = growthTraits(bot, m, ps, piece, held.get(piece.uid), active);
      return traits.selfControl ? [[piece.uid, { ...piece, ...traits }]] : [];
    }));
  if (!shooters.length && !control.size) return [];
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
  const occupied = new Map([...plan].map(([uid, tile]) => [tile, uid]));
  const routeCount = routes.reduce((sum, route) => sum + route.n, 0);
  const contacts = control.size ? routes.flatMap((route) => {
    const index = route.tiles.findIndex((tile) => guards.has(tile));
    return index < 0 ? [] : [{ ...route, anchor: route.tiles[index], weight: route.n / routeCount,
      front: route.tiles.slice(Math.max(0, index - 2), index) }];
  }) : [];
  function controlValue(unit, tile, dir, cover) {
    if (!unit) return 0;
    const point = coords(tile);
    const [behind] = bot.rangeTiles({ rangeGrid: [[0, -1]] }, ...point, dir);
    const events = controlEvents(unit, { point, cover }, contacts);
    return controlLayers(unit.controlSelf, events, credit.get(unit.uid) ?? 0)
      + controlLayers(unit.controlRear, events, credit.get(occupied.get(behind)) ?? 0);
  }
  const baseline = bot.positionalGainForTraining(m, ps, plan);
  const changes = [];
  const candidates = new Map([...shooters.map((unit) => [unit.uid, unit]), ...control]);
  for (const unit of candidates.values()) {
    const { uid, rec, dps } = unit;
    const tile = plan.get(uid);
    const facing = plan.dirOf(uid);
    const old = current.get(uid);
    const coverage = (tiles) => [...tiles].reduce((sum, cell) => sum + (pathWeights.get(cell) ?? 0)
      / (1 + (overlaps.get(cell) ?? 0) - Number(old.has(cell))), 0);
    const original = old ? coverage(old) : 0;
    const source = control.get(uid);
    const controlBefore = source ? controlValue(source, tile, facing,
      old ?? new Set(bot.rangeTiles(rec, ...coords(tile), facing))) : 0;
    const records = (unit.rec0?.garrisonIds ?? []).map((id) => ps.gd.garrison(id)).filter(Boolean);
    const growsOnKills = old && killLayersInRange(records, active);
    const killBefore = growsOnKills ? killContactCoverage(watch, guard, old) : 0;
    for (const opt of placements.get(uid)) {
      if (opt.tile !== tile || opt.dir === facing) continue;
      const next = new bot.LayoutPlan(plan);
      for (const [member, dir] of plan.dirs) next.dirs.set(member, dir);
      next.dirs.set(uid, opt.dir);
      const gain = bot.positionalGainForTraining(m, ps, next);
      const landed = new Set(bot.rangeTiles(rec, ...opt.point, opt.dir));
      const range = old ? Math.sqrt(dps) * (coverage(landed) - original) : 0;
      const kill = growsOnKills ? killContactCoverage(watch, guard, landed) - killBefore : 0;
      const prep = gain.layers - baseline.layers;
      const primary = focus ? (gain.byBond?.[focus] ?? 0) - (baseline.byBond?.[focus] ?? 0) : 0;
      const controlGain = controlValue(source, tile, opt.dir, landed) - controlBefore;
      if (range <= 0 && kill <= 0 && prep <= 0 && primary <= 0 && controlGain <= 0) continue;
      if (!unprotectedBackline(bot, m, ps, problem, next, raid).length) {
        changes.push({ plan: next, range, kill, prep, primary, controlGain });
      }
    }
  }
  const attack = changes.filter((row) => row.kill > 0 || row.range > 0)
    .sort((a, b) => b.kill - a.kill || b.range - a.range)[0];
  const growth = changes.filter((row) => row.primary > 0 || row.prep > 0 || row.controlGain > 0)
    .sort((a, b) => b.primary - a.primary || b.controlGain - a.controlGain || b.prep - a.prep || b.range - a.range)[0];
  return [...new Set([growth, attack].filter(Boolean))].map(({ plan }) => plan);
}

export function hasSkillGrant(ps, problem) {
  return problem.pieces.some(({ rec0 }) => {
    const records = (rec0?.garrisonIds ?? []).map((id) => ps.gd.garrison(id)).filter(Boolean);
    return layerComponents(ps.gd, records).some(({ kind }) => kind === 'skill');
  });
}

export function rearControlGrowthCount(ps, problem) {
  return problem.pieces.filter(({ rec0 }) => rec0?.garrisonIds?.some((id) => {
    const { eventType, bb, bbStr } = ps.gd.garrison(id) ?? {};
    return eventType === 'IN_BATTLE' && bbStr?.garrison_event_key === 'gar_event_allyenemy_sleepstun_inrange'
      && bbStr.bond_type === 'bond_allinrange' && bbStr.bond_range_id === 'b-4' && bb?.bond_add_count > 0;
  })).length;
}

function prefersSkillGrant(unit, casts) {
  const id = unit.skill?.skillId;
  if (FREQUENT_SKILLS.has(id) || unit.rec0.isGolden && FREQUENT_ELITE_SKILLS.has(id)) return true;
  return (casts?.get(unit.uid) ?? 0) >= 3
    && (WAVE_DEPENDENT_SKILLS.has(id)
      || unit.rec0.chessId === 'chess_char_3_26_b' && id === 'skcom_charge_cost[3]');
}

// Generate small, whole-board alternatives. Battle rehearsal decides whether
// assigning a different finisher, grantee or blocker actually improves the wave.
export function relationAlternatives(bot, m, ps, problem, plan, raid, focus, casts, { focusedGrowth = false, controlEntries, pairControls = false, allowCannonContact = false, joinGrants = false } = {}) {
  const watch = groundWatch(problem.model.routes);
  if (!watch.paths.length) return [];
  const active = activeLayerBonds(ps.gd, problem);
  const held = new Map(problem.chosen.map((piece) => [piece.uid, piece]));
  const legal = legalPlacements(m, ps, problem, { allowCannonContact: allowCannonContact || joinGrants });
  const units = problem.pieces.map((piece) => {
    const unit = fixedRole(piece, raid);
    const growth = growthTraits(bot, m, ps, piece, held.get(piece.uid), active);
    const slots = legal.get(piece.uid)
      .filter(({ tile, point }) => !joinGrants || safeNormalTile(m.stageId, point) || tile === plan.get(piece.uid))
      .map(({ tile, point, dir }) => ({
        tile, point, dir, cover: new Set(bot.rangeTiles(unit.rec, ...point, dir)),
        front: bot.rangeTiles({ rangeGrid: [[0, 1]] }, ...point, dir)[0],
        ...(focusedGrowth ? { behind: bot.rangeTiles({ rangeGrid: [[0, -1]] }, ...point, dir)[0] } : {}),
      }));
    const at = slots.find(({ tile, dir }) => tile === plan.get(unit.uid) && dir === plan.dirOf(unit.uid));
    return { ...unit, ...growth, slots, at };
  });
  if (units.some(({ at }) => !at)) return [];

  const combat = units.filter(({ mobile, ground, heal, dps }) => !mobile && ground && !heal && dps > 0);
  const guards = units.filter(({ block }) => block > 0);
  const occupied = new Map(units.map((unit) => [unit.at.tile, unit]));
  const lanes = watch.paths.map((path, index) => {
    const line = path.flatMap((tile, i) => {
      const unit = occupied.get(tile);
      return unit?.block > 0 ? [{ unit, i }] : [];
    });
    const stop = line[0]?.i ?? path.length - 1;
    return { path, line, stop, weight: watch.weights[index] };
  }).sort((a, b) => b.weight - a.weight);
  const contactWeights = new Map();
  for (const { path, stop, weight } of lanes) {
    for (let index = Math.max(0, stop - 2); index <= Math.min(path.length - 1, stop + 1); index++) {
      const tile = path[index];
      const amount = index === stop ? 2 : index < stop ? 1 : 0.5;
      contactWeights.set(tile, (contactWeights.get(tile) ?? 0) + weight * amount);
    }
  }
  const exposure = ({ cover }) => [...contactWeights].reduce((sum, [tile, weight]) =>
    sum + (cover.has(tile) ? weight : 0), 0);
  const optionsAt = (unit, tile, count = 2) => unit.slots.filter((slot) => slot.tile === tile)
    .sort((a, b) => exposure(b) - exposure(a) || Number(b.dir === unit.at.dir) - Number(a.dir === unit.at.dir))
    .slice(0, count);

  function place(changes) {
    const edits = new Map();
    for (const [unit, slot] of changes) {
      if (edits.has(unit.uid) && edits.get(unit.uid) !== slot) return null;
      edits.set(unit.uid, slot);
    }
    const targets = new Set([...edits.values()].map(({ tile }) => tile));
    if (targets.size !== edits.size) return null;
    const vacant = [...edits.keys()].map((uid) => plan.get(uid)).filter((tile) => !targets.has(tile));
    for (const tile of targets) {
      const displaced = occupied.get(tile);
      if (!displaced || edits.has(displaced.uid)) continue;
      const slot = vacant.flatMap((released) => optionsAt(displaced, released, 1))
        .sort((a, b) => Number(b.dir === displaced.at.dir) - Number(a.dir === displaced.at.dir)
          || exposure(b) - exposure(a))[0];
      if (!slot) return null;
      edits.set(displaced.uid, slot);
      vacant.splice(vacant.indexOf(slot.tile), 1);
    }
    return edits;
  }

  function copy(edits) {
    const result = new bot.LayoutPlan(plan);
    for (const [uid, dir] of plan.dirs) result.dirs.set(uid, dir);
    for (const [uid, { tile, dir }] of edits) {
      result.set(uid, tile);
      result.dirs.set(uid, dir);
    }
    return result;
  }

  const rows = [];
  function add(formation, changes, score) {
    const edits = place(changes);
    if (edits && [...edits].some(([uid, slot]) => slot.tile !== plan.get(uid) || slot.dir !== plan.dirOf(uid))) {
      const row = { formation, edits, score: score(edits) };
      rows.push(row);
      return row;
    }
  }
  const current = (unit, edits) => edits.get(unit.uid) ?? unit.at;

  const killSources = combat.filter(({ records, activeBonds }) => records.some(({ bbStr, effectKey, bb }) =>
    (bbStr?.garrison_event_key ?? effectKey ?? '').endsWith('selfkillenemy') && bb?.bond_add_count > 0
    && (bondIds(bbStr?.bond_id).includes('siracusaShip') || bbStr?.bond_type === 'bond_self'
      && activeBonds.includes('siracusaShip'))));
  if (!focusedGrowth && active.has('siracusaShip') && killSources.length) {
    const credited = new Set(killSources.map(({ uid }) => uid));
    const score = (edits) => {
      let value = 0;
      for (const [tile, weight] of contactWeights) {
        let total = 0;
        let credit = 0;
        for (const unit of combat) {
          if (!current(unit, edits).cover.has(tile)) continue;
          const power = Math.sqrt(unit.dps);
          total += power;
          if (credited.has(unit.uid)) credit += power;
        }
        value += weight * credit / Math.max(1, total) * Math.min(total, 2 * credit + 16);
      }
      return value;
    };
    for (const unit of combat) {
      const source = credited.has(unit.uid);
      const candidates = unit.slots.filter((slot) => source
        ? gap(slot.point, unit.at.point) <= 2 && exposure(slot) > 0
        : slot.tile === unit.at.tile);
      for (const slot of candidates) add('kill-credit', [[unit, slot]], score);
    }
  }

  const grantAnchors = new Map();
  let skillDelta;
  const priorityEnabled = ps.gd.raw.config?.version?.id === 'act3autochess@V3_1_1';
  const priorityRecipients = new Set(priorityEnabled
    ? units.filter((unit) => prefersSkillGrant(unit, casts)).map(({ uid }) => uid) : []);
  if (casts?.size || priorityRecipients.size) {
    const donors = units.filter((unit) => !unit.mobile && unit.components.some(({ kind }) => kind === 'skill'));
    const recipients = units.filter(({ uid, activeBonds }) => focusedGrowth
      ? activeBonds.length > 0 && (priorityRecipients.has(uid) || (casts?.get(uid) ?? 0) >= 3)
      : casts?.has(uid) || priorityRecipients.has(uid));
    const estimatedCasts = (unit, slot) => {
      const before = exposure(unit.at);
      const after = exposure(slot);
      const coverage = unit.ground && !unit.heal ? (1 + after) / (1 + before) : 1;
      return (casts?.get(unit.uid) ?? (focusedGrowth && priorityRecipients.has(unit.uid) ? 1 : 0))
        * clamp(coverage, 0.5, 1.5);
    };

    // Each edge specifies the donor, the beneficiary and the actual payload.
    // The engine installs an identical payload only once per recipient.
    function assignment(edits) {
      const at = new Map(units.map((unit) => [current(unit, edits).tile, unit]));
      const installed = new Set();
      const edges = [];
      let score = 0;
      for (const donor of donors) {
        const receiver = at.get(current(donor, edits).front);
        if (!receiver || donor === receiver) continue;
        for (const payload of donor.components) {
          if (payload.kind !== 'skill' || !suitedTo(payload, receiver)) continue;
          const key = receiver.uid + '/' + payload.id;
          if (installed.has(key)) continue;
          installed.add(key);
          edges.push({ from: donor.uid, to: receiver.uid, payload: payload.id });
          score += Math.min(payload.cap, payload.amount * estimatedCasts(receiver, current(receiver, edits)))
            * bondCredit(receiver.activeBonds, focus);
        }
      }
      return { edges, score };
    }

    const before = assignment(new Map());
    if (joinGrants) skillDelta = (edits) => assignment(edits).score - before.score;
    const previous = new Set(before.edges.map(({ to, payload }) => to + '/' + payload));
    const offers = new Map();
    function offer(changes, intended) {
      const edits = place(changes);
      if (!edits || ![...edits].some(([uid, slot]) => slot.tile !== plan.get(uid) || slot.dir !== plan.dirOf(uid))) return;
      const { edges, score } = assignment(edits);
      if (intended.some(([from, to]) => !edges.some((edge) => edge.from === from && edge.to === to))) return;
      const grants = edges.filter(({ to, payload }) => !previous.has(to + '/' + payload));
      const priority = grants.some(({ to }) => priorityRecipients.has(to));
      if (!grants.length || score <= before.score && !priority) return;
      const moved = [...edits].reduce((total, [uid, slot]) => total + Number(plan.get(uid) !== slot.tile), 0);
      const anchored = changes.every(([unit, slot]) => !donors.includes(unit) || unit.at.tile === slot.tile);
      const keepsFacing = changes.every(([unit, slot]) => unit.at.dir === slot.dir);
      const keepsReceiver = focusedGrowth && grants.some(({ to }) => {
        const previous = units.find(({ uid }) => uid === to).at;
        const next = edits.get(to) ?? previous;
        return previous.tile === next.tile && previous.dir === next.dir;
      });
      rows.push({ formation: 'skill-recipient', edits, score: score - 0.08 * moved,
        grants, anchored, keepsFacing, priority, keepsReceiver });
      return { changes, intended, score };
    }

    for (const donor of donors) {
      const pairCandidates = [];
      for (const receiver of recipients) {
        if (receiver === donor || !donor.components.some((payload) => payload.kind === 'skill' && suitedTo(payload, receiver))) continue;
        const options = donor.slots.filter((slot) => gap(slot.point, donor.at.point) <= (focusedGrowth ? 2 : 1));
        let best;
        for (const slot of options) {
          if (joinGrants && receiver.slots.some((target) => target.tile === slot.front)) {
            const key = receiver.uid + '/' + slot.front;
            if (!grantAnchors.has(key)) grantAnchors.set(key, []);
            grantAnchors.get(key).push({ donor, slot });
          }
          if (joinGrants) continue;
          const oldFacing = receiver.slots.find((target) => target.tile === slot.front && target.dir === receiver.at.dir);
          const targets = new Set([...optionsAt(receiver, slot.front, 1), oldFacing].filter(Boolean));
          for (const target of targets) {
            const pair = offer([[donor, slot], [receiver, target]], [[donor.uid, receiver.uid]]);
            if (pair && (!best || pair.score > best.score)) best = pair;
          }
        }
        if (best) pairCandidates.push(best);
      }
      pairCandidates.sort((a, b) => b.score - a.score);
      offers.set(donor.uid, pairCandidates.slice(0, 2));
    }

    const groups = [...offers.values()].filter((pairs) => pairs.length).slice(0, 4);
    for (let i = 0; i < groups.length; i++) {
      for (const others of groups.slice(i + 1)) {
        for (const a of groups[i]) for (const b of others) {
          offer([...a.changes, ...b.changes], [...a.intended, ...b.intended]);
        }
      }
    }
  }

  if (focusedGrowth) {
    const controllers = units.filter((unit) => !unit.mobile && unit.controlRear.length
      && (unit.selfControl || controlEntries?.size));
    const receivers = units.filter((unit) => !unit.mobile && unit.activeBonds.length);
    const contacts = problem.model.routes.filter(({ fly, n, tiles }) => !fly && n > 0 && tiles.length);
    const total = contacts.reduce((count, lane) => count + lane.n, 0);
    const opportunities = contacts.flatMap((lane) => {
      const stop = lane.tiles.findIndex((tile) => occupied.get(tile)?.block > 0);
      return stop < 0 ? [] : [{ ...lane, anchor: lane.tiles[stop], weight: lane.n / total,
        front: lane.tiles.slice(Math.max(0, stop - 2), stop) }];
    });
    const observedByTile = new Map();
    const projectedBySlot = new Map();
    const credit = (unit, opt, receiver) => {
      if (!receiver || receiver === unit) return 0;
      if (!observedByTile.has(opt.tile)) {
        let entries = 0;
        for (const [tile, count] of controlEntries ?? []) {
          if (gap(opt.point, coords(tile)) === 1) entries += count;
        }
        observedByTile.set(opt.tile, entries);
      }
      if (!projectedBySlot.has(opt)) {
        projectedBySlot.set(opt, controlEvents(unit, opt, opportunities));
      }
      const events = Math.max(projectedBySlot.get(opt), observedByTile.get(opt.tile));
      const active = receiver.activeBonds;
      return controlLayers(unit.controlRear, events, allowCannonContact
        ? active.length + Number(active.includes(focus)) * 0.4 : bondCredit(active, focus));
    };
    const controlValue = (edits) => {
      const at = new Map(units.map((unit) => [current(unit, edits).tile, unit]));
      return controllers.reduce((sum, unit) => {
        const opt = current(unit, edits);
        return sum + credit(unit, opt, at.get(opt.behind));
      }, 0);
    };
    const before = controlValue(new Map());
    const score = (edits) => {
      const after = controlValue(edits);
      return after > before ? after - before - 0.08 * edits.size : -Infinity;
    };
    const jointScore = (edits) => controlValue(edits) - before + skillDelta(edits) - 0.12 * edits.size;
    const bySource = [];
    for (const source of controllers) {
      const placements = [];
      for (const slot of source.slots) {
        if (gap(slot.point, source.at.point) > (allowCannonContact ? 4 : 2)) continue;
        for (const receiver of receivers) {
          if (source === receiver || credit(source, slot, receiver) <= 0) continue;
          const facing = receiver.slots.find((opt) => opt.tile === slot.behind && opt.dir === receiver.at.dir);
          const targets = new Set([facing, optionsAt(receiver, slot.behind, 1)[0]].filter(Boolean));
          for (const target of targets) {
            const changes = [[source, slot], [receiver, target]];
            const row = joinGrants ? null : add('control-recipient', changes, score);
            for (const { donor, slot: grant } of grantAnchors.get(receiver.uid + '/' + target.tile) ?? []) {
              if (donor === source || grant.tile === slot.tile) continue;
              const joint = add('shared-growth-recipient', [...changes, [donor, grant]], jointScore);
              if (joint) joint.recipient = receiver.uid;
            }
            if (pairControls && row && Number.isFinite(row.score)) placements.push({ changes, score: row.score, to: receiver.uid });
          }
        }
      }
      const beneficiaries = new Set();
      const best = placements.sort((a, b) => b.score - a.score).filter(({ to }) => {
        if (beneficiaries.has(to)) return false;
        beneficiaries.add(to);
        return true;
      }).slice(0, 3);
      if (best.length) bySource.push(best);
    }
    for (const [i, first] of bySource.entries()) {
      for (const second of bySource.slice(i + 1)) {
        for (const a of first) for (const b of second) {
          if (a.to !== b.to) add('control-pair', [...a.changes, ...b.changes], score);
        }
      }
    }
  }

  const frontScore = (edits) => {
    let value = 0;
    for (const { path, weight, stop } of lanes) {
      const first = guards.map((unit) => ({ unit, index: path.indexOf(current(unit, edits).tile) }))
        .filter(({ index }) => index >= 0).sort((a, b) => a.index - b.index);
      if (!first.length) continue;
      const contact = first[0].index;
      const firing = path.slice(Math.max(0, contact - 2), contact + 1);
      const support = combat.reduce((sum, unit) => sum + Math.sqrt(unit.dps)
        * firing.filter((tile) => current(unit, edits).cover.has(tile)).length, 0);
      const cover = first.slice(0, 3).reduce((sum, { unit }, index) => sum + unit.block / (1 + index), 0);
      value += weight * (support + 4 * cover - 2 * Math.max(0, contact - stop));
    }
    return value;
  };
  for (const { path, line } of focusedGrowth ? [] : lanes.slice(0, 2)) {
    for (let index = 0; index < Math.min(2, line.length - 1); index++) {
      const a = line[index].unit;
      const b = line[index + 1].unit;
      for (const left of optionsAt(a, b.at.tile)) for (const right of optionsAt(b, a.at.tile)) {
        add('front-order', [[a, left], [b, right]], frontScore);
      }
    }
    const lead = line.slice(0, 3);
    if (lead.length < 2) continue;
    for (const shift of [-2, -1, 0, 1]) {
      const edits = lead.map(({ unit, i }) => [unit, optionsAt(unit, path[i + shift], 1)[0]]);
      if (edits.every(([, slot]) => slot) && edits.filter(([unit, slot]) => unit.at !== slot).length >= 2) {
        add('front-group', edits, frontScore);
      }
    }
  }

  const seen = new Set([bot.oracleSigForTraining(plan)]);
  const result = [];
  const formations = joinGrants ? ['shared-growth-recipient']
    : focusedGrowth ? ['skill-recipient', 'control-recipient', 'control-pair']
      : ['kill-credit', 'skill-recipient', 'front-order', 'front-group'];
  for (const formation of formations) {
    const candidates = rows.filter((row) => row.formation === formation && Number.isFinite(row.score))
      .sort((a, b) => b.score - a.score);
    if (allowCannonContact) {
      candidates.sort((a, b) => Number([...b.edits.values()].some(({ point }) => !safeNormalTile(m.stageId, point)))
        - Number([...a.edits.values()].some(({ point }) => !safeNormalTile(m.stageId, point))) || b.score - a.score);
    } else if (formation === 'skill-recipient' && focusedGrowth) {
      candidates.sort((a, b) => Number(b.keepsReceiver) - Number(a.keepsReceiver) || b.score - a.score);
    } else if (formation === 'skill-recipient') {
      // Reserve a trial for a listed recipient, then retain the low-disruption alternative.
      const anchor = candidates.find((row) => row.anchored && row.keepsFacing) ?? candidates.find((row) => row.anchored);
      const index = candidates.indexOf(anchor);
      if (index > 0) candidates.unshift(...candidates.splice(index, 1));
      const preferred = candidates.findIndex((row) => row.priority && row.anchored && row.keepsFacing);
      const fallback = preferred < 0 ? candidates.findIndex((row) => row.priority) : preferred;
      if (fallback > 0) candidates.unshift(...candidates.splice(fallback, 1));
    }
    if (formation === 'shared-growth-recipient') {
      const first = candidates[0];
      const next = candidates.findIndex((row) => row.recipient !== first?.recipient);
      if (next > 1) candidates.splice(1, 0, ...candidates.splice(next, 1));
    }
    let kept = 0;
    const arrangements = new Set();
    for (const { edits, grants, priority } of candidates) {
      const arrangement = formation === 'front-order' || focusedGrowth
        ? [...edits].map(([uid, { tile }]) => uid + '@' + tile).sort().join('|')
        : null;
      if (arrangement && arrangements.has(arrangement)) continue;
      const candidate = copy(edits);
      const signature = bot.oracleSigForTraining(candidate);
      if (seen.has(signature) || unprotectedBackline(bot, m, ps, problem, candidate, raid).length) continue;
      seen.add(signature);
      if (arrangement) arrangements.add(arrangement);
      result.push({ formation, plan: candidate, ...(grants ? { grants } : {}), ...(priority ? { priority } : {}) });
      if (++kept === (formation === 'control-pair' || formation === 'shared-growth-recipient' ? 2
        : formation === 'skill-recipient' || focusedGrowth ? 3 : 2)) break;
    }
  }
  const preferred = result.findIndex(({ priority }) => priority);
  if (preferred > 0) result.unshift(...result.splice(preferred, 1));
  return result;
}

export function generate(bot, m, ps, problem, expired, raid = raidRedeploymentUids(bot, m, ps, problem),
  threats, { wave = m.wave, side, stageTile = (r, c) => [r, c], sharedContact = false } = {}) {
  threats ??= normalThreats(m, ps, problem, wave);
  // All unit domains are built from legal tiles, ranges and roster. Old keys and facings are never read.
  const active = activeLayerBonds(ps.gd, problem);
  const focus = ps._upperPrimary ?? ps._botSelf?.plan?.bonds?.[0]?.id;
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
      const ahead = unit.triggers.length ? frontTiles(bot, point, dir, Math.max(...unit.triggers)) : [];
      const raidCover = unit.mobile ? [...cover].filter((key) => watch.tiles.has(key)) : [];
      // Use the current facing and the engine's two-tile landing window.
      const raidLanding = unit.rec0?.position === 'RANGED' || !high
        ? raidCover.filter((key) => gap(point, coords(key)) <= RAID_LANDING_DISTANCE) : [];
      return { tile, dir, cover, point, front, behind, ahead, originium, high, raidCover, raidLanding,
        airflow: bot.xAirflowForTraining(problem.model, tile, dir) };
    });
    return { ...unit, options, focus, optionTiles: new Set(options.map((o) => o.tile)),
      bondCredit: bondCredit(unit.bonds, focus) };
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
  const controlGrowth = !problem.boss && pieces.some((unit) => unit.selfControl && !unit.mobile && (unit.controlSelf.length
    || unit.controlRear.length && pieces.some((other) => other !== unit && other.bondCredit > 0)));
  const growthVariants = [{ side: 'red', fraction: 0.28, growth: 1 }, { side: 'blue', fraction: 0.80, growth: 1 }];
  const variants = [
    { side: 'red', fraction: 0.23, growth: 0 }, { side: 'blue', fraction: 0.73, growth: 0 },
    ...(controlGrowth ? [] : growthVariants),
    { side: 'red', fraction: 0.17, growth: 0.6 }, { side: 'blue', fraction: 0.66, growth: 0.6 },
  ];
  // Try a less extreme contact point for each family before settling on the usual anchors.
  if (raid.size && watch.tiles.size) {
    variants.splice(-2);
    variants.unshift({ side: 'red', fraction: 0.35, growth: 0 }, { side: 'blue', fraction: 0.56, growth: 0 });
  }
  const special = controlGrowth ? growthVariants.map((variant) => ({ ...variant, formation: 'control-growth' })) : [];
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
  if (pieces.some((unit) => unit.position.length && pieces.some((other) => other !== unit && other.activeBonds.length))) {
    special.unshift({ side: 'blue', fraction: 0.68, growth: 1.4, formation: 'position-growth' });
  }
  const componentKinds = new Set(pieces.flatMap((unit) => unit.components.filter((component) =>
    pieces.some((other) => other !== unit && suitedTo(component, other))).map((component) => component.kind)));
  const componentForms = [...componentKinds].map((kind) => ({
    cap: componentKinds.has('extra') ? 'layer-cap' : 'components',
    extra: componentKinds.has('cap') ? 'layer-bonus' : 'components',
    skill: 'skill-grant',
  })[kind]);
  special.unshift(...componentForms.map((formation) => ({ side: 'blue', fraction: 0.68, growth: 1.4, formation })));
  if (pieces.some((unit) => unit.triggers.length && pieces.some((other) => other !== unit && other.gainEffects.length))) {
    special.unshift({ side: 'blue', fraction: 0.68, growth: 1.4, formation: 'gain-trigger' });
  }
  const extras = [
    ['prep-copy', pieces.some((unit) => unit.copy && pieces.some((other) => unit !== other && prepCopyValue(unit, other, focus) > 0))],
    ['row-growth', pieces.some((unit) => unit.rows.length)],
    ['deploy-growth', pieces.some((unit) => unit.deployment.length)],
  ];
  special.unshift(...extras.filter(([, available]) => available)
    .map(([formation]) => ({ side: 'blue', fraction: 0.68, growth: 1.4, formation })));
  // Give specialized formations a turn before spending the generation budget on growth variants.
  if (special.length) variants.splice(2, 0, ...special);
  if (!problem.boss && blockers.length >= 2) {
    const entries = entrancePressure(wave, watch);
    const [main, secondary] = entries;
    const isSmallSingleRoute = entries.length === 1 && pieces.length <= 5;
    const hasTwoEntries = entries.length === 2 && secondary.pressure > 0;
    const entranceVariants = [];
    if (hasTwoEntries || isSmallSingleRoute) {
      const mainEntrance = main.entry;
      const forward = new Map(entries.map(({ entry }) => [entry, entry === mainEntrance ? 0.22 : 0.57]));
      entranceVariants.push({ side: 'red', fraction: 0.24, growth: 0.45, formation: 'entrance-forward',
        mainEntrance, entranceTargets: forward });
      if (hasTwoEntries) {
        const split = new Map(entries.map(({ entry }) => [entry, 0.34]));
        entranceVariants.push({ side: 'blue', fraction: 0.38, growth: 0.45, formation: 'entrance-split',
          mainEntrance, entranceTargets: split });
      }
    }
    variants.splice(2, 0, ...entranceVariants);
  }
  // One defender on the shared route can receive enemies from both ground entrances.
  if (sharedContact && !problem.boss && !raid.size && watch.sharedLength > 0) {
    const entries = new Set(watch.paths.map((path) => path[0]));
    const shared = watch.paths[0].slice(watch.junction[0]);
    const anchor = shared.find((tile) => blockers.some(({ uid }) => contacts.get(uid).includes(tile)));
    if (entries.size > 1 && anchor) {
      variants.splice(2, 0, {
        side: 'blue', fraction: 0.65, growth: 0, formation: 'shared-contact', sharedContact: anchor,
      });
    }
  }
  const candidates = [];
  const seen = new Set();
  const forward = ranged > 0 && !(problem.boss && side === 'blue');
  for (const template of variants) {
    if (problem.boss && template.formation && template.growth > 0) continue;
    const variant = problem.boss ? { ...template, growth: 0 } : template;
    if (side && variant.side !== side) continue;
    if (expired()) break;
    if (variant.formation === 'junction' && candidates.some((row) => row.formation === 'merge')) continue;
    const compact = forward && !variant.entranceTargets && !variant.sharedContact;
    const target = compact
      ? clamp(variant.fraction * (variant.side === 'red' ? 0.62 : 0.56) - 0.08 * rangedPressure - shift, 0.05, 0.43)
      : variant.fraction - shift - 0.12 * rangedPressure;
    const attempts = variant.entranceTargets || variant.sharedContact ? [{ offset: 0 }] : compact
      ? [{ offset: 0, radius: 3 }, { offset: 0, radius: 4 }, { offset: 0.10, radius: 4 },
        { offset: 0.16, radius: 5 }, { offset: 0.27, radius: 5 }, { offset: 0.40, radius: 5 }]
      : [{ offset: 0 }, { offset: variant.side === 'red' ? 0.17 : -0.12 },
        { offset: variant.side === 'red' ? 0.30 : -0.21 }];
    for (const { offset, radius } of attempts) {
      if (expired()) break;
      const lanes = modelFor(problem, pieces, target + offset, 0, variant.entranceTargets, variant.sharedContact);
      if (!lanes.length) break;
      const ranked = beamPlan(bot, pieces, lanes, watch, contactTarget,
        { ...variant, forward: compact, radius, frontlineGrowth: !problem.boss }, hasHeal, rangedPressure, expired);
      if (variant.growth > 0) {
        for (const entry of ranked) entry.value += 0.23 * variant.growth * bot.positionalGainForTraining(m, ps, entry.plan).layers;
        ranked.sort((a, b) => b.value - a.value);
      }
      const found = ranked.find((r) => !seen.has(bot.oracleSigForTraining(r.plan)));
      if (!found && ranked.length && variant.formation && !variant.entranceTargets) {
        const sig = bot.oracleSigForTraining(ranked[0].plan);
        const same = candidates.find((row) => bot.oracleSigForTraining(row.plan) === sig);
        if (same && !same.formation) {
          same.formation = variant.formation;
          break;
        }
      }
      if (!found) continue;
      seen.add(bot.oracleSigForTraining(found.plan));
      const contact = lanes.find((l) => l.tiles[0] === variant.mainEntrance && !l.fly)
        ?? lanes.find((l) => !l.fly) ?? lanes[0];
      candidates.push({ ...found, side: variant.side, growth: variant.growth, formation: variant.formation,
        rangedPressure, forward: compact, radius,
        ...(variant.entranceTargets ? { mainEntrance: variant.mainEntrance } : {}),
        contact: contact.anchor, contactIndex: contact.index, pathLength: contact.tiles.length,
        maxTeamDistance: Math.max(...[...found.plan.values()].map((tile) => gap(contact.point, coords(tile)))) });
      break;
    }
  }
  return candidates;
}
