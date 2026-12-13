import { acceptsDirectHealing, legalPlacements } from './normal_rule_generator.mjs';

const BOND = 'egirShip';
const SKADI = /^chess_char_6_03(?:_[ab])?$/;
const MAX_OPENINGS = 48;
const MAX_CHAIN_OPENINGS = 48;
const CHAIN_BEAM = 6;
const OPENING_MS = 250;
const OPENING_SEED = 29490;
const coords = (tile) => tile.split(',').map(Number);
const keyOf = (unit) => [unit.tileR, unit.tileC].join(',');
const distance = ([r, c], [y, x]) => Math.abs(r - y) + Math.abs(c - x);
const neighbors = ([r, c]) => [[r - 1, c], [r + 1, c], [r, c - 1], [r, c + 1]].map((tile) => tile.join(','));

export function hasEgirOpening(m, ps, problem) {
  const bond = problem?.bonds?.[BOND];
  return m.gd.raw.config?.version?.id === 'act3autochess@V3_1_1'
    && ps.gd.bond(BOND)?.effectId === 'bondeffect_egir' && (bond?.active || bond?.tier > 0);
}

export function compareEgirFront(a, b) {
  if (!a || !b) return 0;
  return a.openWeight - b.openWeight || b.contactPower - a.contactPower || b.contactHold - a.contactHold;
}

function compareEgirOpening(a, b) {
  return compareEgirFront(a, b) || b.skadiLayers - a.skadiLayers || b.layers - a.layers
    || b.fedAttack - a.fedAttack;
}

function compareChainGrowth(a, b) {
  return a.openWeight - b.openWeight || b.layers - a.layers || b.skadiLayers - a.skadiLayers
    || compareEgirFront(a, b);
}

export function egirOpeningPlanner(bot, m, ps, problem, raid, prepEndLayers) {
  const byUid = new Map(problem.pieces.map((piece) => [piece.uid, piece]));
  const members = new Set(problem.chosen.filter((piece) => bot.pieceBonds(ps.gd, piece, ps.m?.rules).includes(BOND))
    .map(({ uid }) => uid));
  const skadi = new Set(problem.chosen.filter(({ id }) => SKADI.test(id)).map(({ uid }) => uid));
  const routes = problem.model.routes.filter((route) => !route.fly && route.n > 0 && route.tiles.length);
  const totalGround = routes.reduce((sum, route) => sum + route.n, 0);
  const weightAt = new Map();
  for (const route of routes) {
    route.tiles.forEach((tile) => weightAt.set(tile, (weightAt.get(tile) ?? 0) + route.n));
  }
  const placement = bot.normalTrainingPlacement(m, ps, problem.chosen);
  const originalNewBattle = m.newBattle;
  const cache = new Map();
  const options = new Map([...legalPlacements(m, ps, problem)].map(([uid, placements]) => [uid,
    placements.map((option) => ({ ...option,
      front: bot.rangeTiles({ rangeGrid: [[0, 1]] }, ...option.point, option.dir)[0],
      cover: new Set(bot.rangeTiles(byUid.get(uid).rec, ...option.point, option.dir)),
    })),
  ]));
  const actors = problem.pieces.filter(({ uid, ground, heal }) => members.has(uid) && ground && !heal && !raid.has(uid));

  function edit(plan, updates) {
    const copy = new bot.LayoutPlan(plan);
    for (const [uid] of plan) copy.dirs.set(uid, plan.dirOf(uid));
    for (const [uid, { tile, dir }] of updates) {
      copy.set(uid, tile);
      copy.dirs.set(uid, dir);
    }
    return copy;
  }

  function opening(plan) {
    const sig = bot.oracleSigForTraining(plan);
    if (cache.has(sig)) return cache.get(sig);
    const result = simulate(plan);
    cache.set(sig, result);
    return result;
  }

  function simulate(plan) {
    const board = placement.board(plan);
    if (!board) return null;
    const player = Object.create(ps);
    player.layers = { ...ps.layers };
    for (const [id, n] of Object.entries(prepEndLayers(plan))) player.layers[id] = (player.layers[id] ?? 0) + n;
    const opts = m._normalOpts(player, { preview: true, board });
    const battle = originalNewBattle.call(m, { ...opts, seed: OPENING_SEED }, { preview: true });
    const marks = [];
    const revives = [];
    const fx = battle.fx;
    battle.fx = function (kind, data) {
      if (data?.src === 'bond:egirShip') {
        if (kind === 'devour') marks.push([data.from, data.id]);
        if (kind === 'revive' && data.key === 'respawn') revives.push(data.id);
      }
      return fx.call(this, kind, data);
    };
    let layers = 0;
    let skadiLayers = 0;
    const addLayers = battle.addLayers;
    battle.addLayers = function (pid, id, n, reason, meta) {
      const applied = addLayers.call(this, pid, id, n, reason, meta);
      if (pid === ps.playerId && id === BOND) {
        if (reason === 'bond') layers += applied;
        if (reason === 'garrison' && skadi.has(meta?.source?.uid)) skadiLayers += applied;
      }
      return applied;
    };
    battle.start();
    if (battle.errorCount) return null;

    const operators = battle.allyUnits.filter((u) => u.ownerId === ps.playerId && u.kind === 'op');
    const units = new Map(operators.map((u) => [u.id, u]));
    const standing = operators.filter((u) => u.alive && u.deployed);
    const blockers = new Map(standing.filter((u) => u.s.blockCnt > 0 && !raid.has(u.uid))
      .map((u) => [keyOf(u), u]));
    const fronts = routes.map(({ tiles, n }) => {
      const index = tiles.findIndex((tile) => blockers.has(tile));
      const guard = index >= 0 ? blockers.get(tiles[index]) : null;
      return {
        guard, tile: tiles[index], weight: n / totalGround,
        approach: tiles.slice(0, guard ? index + 1 : tiles.length),
        contact: guard ? tiles.slice(Math.max(0, index - 2), index + 1) : [],
      };
    });
    const down = operators.filter((u) => !u.alive || !u.deployed);
    const fed = standing.flatMap((u) => {
      const mods = u.buffs.find(({ key }) => key === 'bond:egir:devour')?.mods;
      return mods ? [{ uid: u.uid, attack: mods.atkFinal ?? 0, block: mods.blockCnt ?? 0 }] : [];
    });
    const fedAttack = fed.reduce((sum, { uid, attack }) => {
      const piece = byUid.get(uid);
      if (!piece?.ground || piece.heal || raid.has(uid)) return sum;
      const range = new Set(bot.rangeTiles(piece.rec, ...coords(plan.get(uid)), plan.dirOf(uid)));
      return sum + attack * fronts.filter(({ approach }) => approach.some((tile) => range.has(tile))).length;
    }, 0);
    const ranges = standing.flatMap((u) => {
      const piece = byUid.get(u.uid);
      if (!piece || raid.has(u.uid)) return [];
      return [{ unit: u, piece, range: new Set(bot.rangeTiles(piece.rec, u.tileR, u.tileC, u.dir)) }];
    });
    const contactPower = fronts.reduce((sum, { tile, contact, weight }) => sum + weight * ranges.reduce(
      (power, { unit, piece, range }) => {
        if (!piece.ground || piece.heal || !contact.length) return power;
        const cover = Number(range.has(tile)) + 0.5 * contact.filter((point) => range.has(point)).length / contact.length;
        return power + cover * unit.s.atk / Math.max(0.25, unit.s.bat) * unit.s.aspd / 100;
      }, 0), 0);
    const contactHold = fronts.reduce((sum, { guard, tile, weight }) => {
      if (!guard) return sum;
      const heal = acceptsDirectHealing(byUid.get(guard.uid)?.rec0, bot.resolveProfile)
        && ranges.some(({ piece, range }) => piece.heal && range.has(tile));
      return sum + weight * Math.sqrt(Math.max(0, guard.hp)) * (1 + 0.25 * guard.s.blockCnt + 0.25 * Number(heal));
    }, 0);
    const healTargets = operators.flatMap((unit) => {
      const piece = byUid.get(unit.uid);
      const returning = !unit.deployed && unit.base.respawnTime <= 45;
      if (unit.s.blockCnt <= 0 || raid.has(unit.uid) || piece?.heal || (!unit.deployed && !returning)
        || !acceptsDirectHealing(piece?.rec0, bot.resolveProfile)) return [];
      const tile = keyOf(unit);
      const exposure = fronts.reduce((sum, { tile: contact, guard, approach, weight }) => {
        if (!guard) return sum;
        if (guard === unit) return sum + weight;
        const gap = distance(coords(tile), coords(contact));
        if (gap <= 1 || approach.slice(-3).includes(tile)) return sum + 0.35 * weight;
        return sum;
      }, 0);
      const missing = 1 - unit.hp / unit.s.maxHp;
      const need = exposure * (returning ? 0.5 : 1 + Math.max(0, missing)) * Math.sqrt(unit.s.blockCnt);
      return need > 0 ? [{ uid: unit.uid, tile, need }] : [];
    });
    return {
      healTargets,
      openWeight: Math.round(1000 * fronts.reduce((sum, { guard, weight }) => sum + (!guard ? weight : 0), 0)),
      contactPower: Math.round(contactPower), contactHold: Math.round(contactHold),
      openLanes: fronts.filter(({ guard }) => !guard).length,
      frontBlock: fronts.reduce((sum, { guard }) => sum + (guard?.s.blockCnt ?? 0), 0),
      frontHp: Math.round(fronts.reduce((sum, { guard }) => sum + (guard?.hp ?? 0), 0)),
      lostRoles: down.filter(({ uid }) => {
        const p = byUid.get(uid);
        return p?.block > 0 || p?.heal || p?.air || skadi.has(uid);
      }).length,
      down: down.map(({ uid }) => uid),
      revives: revives.map((id) => units.get(id)?.uid).filter((uid) => uid != null),
      marks: marks.flatMap(([from, to]) => units.has(from) && units.has(to)
        ? [{ from: units.get(from).uid, to: units.get(to).uid }] : []),
      fed, fedAttack, skadiLayers, layers,
    };
  }

  // Consider turns even when the rotated attack grid is unchanged. Devour still reads the facing.
  function variants(plan) {
    const occupied = new Set(plan.values());
    const involved = new Set([...members, ...skadi]);
    const front = (tile, dir) => bot.rangeTiles({ rangeGrid: [[0, 1]] }, ...coords(tile), dir)[0];
    const turns = [];
    const swaps = [];
    for (const uid of involved) {
      const tile = plan.get(uid);
      const dir = plan.dirOf(uid);
      const next = members.has(uid) ? front(tile, dir) : null;
      for (const option of options.get(uid)) {
        if (option.tile !== tile || option.dir === dir) continue;
        const target = members.has(uid) ? front(tile, option.dir) : null;
        if (skadi.has(uid) || target !== next && (occupied.has(target) || occupied.has(next))) {
          turns.push(edit(plan, [[uid, option]]));
        }
      }
    }
    const markedTiles = new Set([...members].map((uid) => front(plan.get(uid), plan.dirOf(uid))));
    const entries = [...plan];
    for (const [index, [uid, tile]] of entries.entries()) {
      for (const [other, otherTile] of entries.slice(index + 1)) {
        if (!involved.has(uid) && !involved.has(other) && !markedTiles.has(tile) && !markedTiles.has(otherTile)) continue;
        const a = options.get(uid).find((o) => o.tile === otherTile && o.dir === plan.dirOf(uid));
        const b = options.get(other).find((o) => o.tile === tile && o.dir === plan.dirOf(other));
        if (a && b) swaps.push(edit(plan, [[uid, a], [other, b]]));
      }
    }
    return [...turns, ...swaps];
  }

  // Build links around a live lane rather than turning a single member of an otherwise unchanged formation.
  function chainShapes() {
    const grouped = new Map();
    for (const route of routes) {
      const entry = route.tiles[0];
      const row = grouped.get(entry) ?? { weight: 0, paths: [] };
      row.weight += route.n;
      row.paths.push(route);
      grouped.set(entry, row);
    }
    const primary = [...grouped.entries()].sort(([a, x], [b, y]) => y.weight - x.weight || a.localeCompare(b))[0];
    if (!primary) return [];
    const [entry, { paths }] = primary;
    const { tiles } = paths.reduce((best, route) => route.n > best.n ? route : best);
    const viable = [];
    const seen = new Set();
    for (const fraction of [0.40, 0.55, 0.28]) {
      const mid = Math.max(1, Math.min(tiles.length - 2, Math.round(fraction * (tiles.length - 1))));
      const [food, contact, rear] = tiles.slice(mid - 1, mid + 2);
      if (!rear || distance(coords(food), coords(contact)) !== 1 || seen.has(contact)) continue;
      seen.add(contact);
      const upstream = new Set(tiles.slice(0, mid + 1));
      const sides = neighbors(coords(contact)).filter((tile) => tile !== rear && !upstream.has(tile));
      const relays = [rear, ...sides].filter((tile) => distance(coords(tile), coords(contact)) === 1);
      for (const relay of relays) {
        const sideSlots = neighbors(coords(relay)).filter((tile) => !upstream.has(tile));
        const base = { entry, contact, links: [[contact, food], [relay, contact], [food, null]] };
        viable.push(base);
        for (const tile of sideSlots) {
          const bend = [...base.links, [tile, relay]];
          viable.push({ ...base, links: bend });
          const [r, c] = coords(tile);
          const [rr, rc] = coords(relay);
          const continuation = [2 * r - rr, 2 * c - rc].join(',');
          if (!upstream.has(continuation) && continuation !== contact) {
            const chain = [...bend, [continuation, tile]];
            viable.push({ ...base, links: chain });
            if (actors.length >= 5) {
              for (const branch of sideSlots) {
                if (branch !== tile && branch !== continuation) {
                  viable.push({ ...base, links: [...chain, [branch, relay]] });
                }
              }
            }
          }
        }
        const tip = tiles[mid - 2];
        if (tip && distance(coords(tip), coords(food)) === 1) {
          viable.push({ ...base, links: [[contact, food], [relay, contact], [food, tip], [tip, null]] });
        }
      }
    }
    return viable;
  }

  function completeChain(base, state, contact, chainTiles) {
    const taken = new Set(chainTiles);
    const altered = new Map(state.picks);
    const displaced = [...base].filter(([uid, tile]) => !altered.has(uid) && taken.has(tile));
    const freeHomes = new Set([...altered.keys()].map((uid) => base.get(uid)).filter((tile) => !taken.has(tile)));
    for (const [uid, tile] of base) {
      if (!altered.has(uid) && !taken.has(tile)) taken.add(tile);
    }
    const positionScore = (uid, option) => {
      const piece = byUid.get(uid);
      return 2 * Number(freeHomes.has(option.tile)) + 3 * Number(option.cover.has(contact))
        + (piece.block > 0 ? 3 * (weightAt.get(option.tile) ?? 0) / totalGround : 0)
        - 0.35 * distance(option.point, coords(base.get(uid)));
    };
    const domains = displaced.map(([uid]) => {
      const ranked = options.get(uid).filter(({ tile }) => !taken.has(tile))
        .map((option) => ({ option, score: positionScore(uid, option) })).sort((a, b) => b.score - a.score);
      const unique = new Set();
      return [uid, ranked.flatMap(({ option }) => {
        if (unique.has(option.tile)) return [];
        unique.add(option.tile);
        return [option];
      }).slice(0, displaced.length)];
    });
    domains.sort((a, b) => a[1].length - b[1].length);
    function fill(index) {
      if (index === domains.length) return true;
      const [uid, placements] = domains[index];
      for (const option of placements) {
        if (taken.has(option.tile)) continue;
        taken.add(option.tile);
        altered.set(uid, option);
        if (fill(index + 1)) return true;
        altered.delete(uid);
        taken.delete(option.tile);
      }
      return false;
    }
    if (!fill(0)) return null;
    for (const [uid, tile] of base) {
      if (altered.has(uid) || members.has(uid) || !byUid.get(uid).heal) continue;
      const placements = options.get(uid).filter((option) => option.tile === tile);
      const current = placements.find(({ dir }) => dir === base.dirOf(uid));
      const cover = (option) => chainTiles.reduce((count, slot) => count + Number(option.cover.has(slot)), 0);
      const better = placements.find((option) => current && cover(option) > cover(current));
      if (better) altered.set(uid, better);
    }
    return edit(base, altered);
  }

  function chainCandidates(bases) {
    if (actors.length < 2 || !totalGround || !bases.length) return [];
    const shapes = chainShapes();
    const byTile = new Map();
    for (const [uid, placements] of options) {
      for (const option of placements) {
        if (!byTile.has(option.tile)) byTile.set(option.tile, []);
        byTile.get(option.tile).push([uid, option]);
      }
    }
    const actorIds = new Set(actors.map(({ uid }) => uid));
    const proposed = [];
    const optionsFor = shapes.map((shape) => shape.links.map(([tile, front]) => (byTile.get(tile) ?? [])
      .filter(([uid, option]) => front === null || actorIds.has(uid) && option.front === front)));
    for (const base of bases) {
      for (const [index, shape] of shapes.entries()) {
        const contact = coords(shape.contact);
        let beam = [{ picks: new Map(), score: 0 }];
        for (const [i, choices] of optionsFor[index].entries()) {
          const tail = shape.links[i][1] === null;
          const next = [];
          for (const state of beam) {
            for (const [uid, option] of choices) {
              if (state.picks.has(uid) || i === 0 && byUid.get(uid).block <= 0) continue;
              const piece = byUid.get(uid);
              const strength = Math.sqrt(Math.max(0, piece.dps)) / 8;
              const hp = Math.sqrt(Math.max(0, piece.rec0?.stats?.maxHp ?? 0)) / 60;
              const shift = distance(option.point, coords(base.plan.get(uid)));
              const coverage = Number(option.cover.has(shape.contact)) + Number(option.cover.has(shape.links[2][0]));
              const tier = piece.rec0?.tier ?? 1;
              const role = tail
                ? (piece.heal ? -8 : 1.5 * Number(!members.has(uid)) + 0.35 * piece.block - 0.25 * tier - 0.25 * strength)
                : 0.7 * strength + (i === 0 ? 0.8 * piece.block + 0.5 * coverage + hp : 0.3 * coverage);
              next.push({ picks: new Map([...state.picks, [uid, option]]), score: state.score + role - 0.25 * shift });
            }
          }
          next.sort((a, b) => b.score - a.score);
          const assignments = new Set();
          beam = next.filter(({ picks }) => {
            const key = [...picks.keys()].join(',');
            if (assignments.has(key)) return false;
            assignments.add(key);
            return true;
          }).slice(0, CHAIN_BEAM);
          if (!beam.length) break;
        }
        const pressure = (weightAt.get(shape.contact) ?? 0) / totalGround;
        for (const state of beam.slice(0, 2)) {
          const plan = completeChain(base.plan, state, shape.contact, shape.links.map(([tile]) => tile));
          if (!plan) continue;
          proposed.push({ ...base, plan, contact: shape.contact, mainEntrance: shape.entry,
            maxTeamDistance: Math.max(...[...plan.values()].map((tile) => distance(contact, coords(tile)))),
            prior: state.score / shape.links.length + 2 * pressure + 0.15 * shape.links.length,
            links: shape.links.length, shape: shape.links.map(([tile]) => tile).join('/') });
        }
      }
    }
    proposed.sort((a, b) => b.prior - a.prior);
    const seen = new Set();
    const byContact = new Map();
    const rehearsed = [];
    const maxLinks = Math.max(0, ...proposed.map(({ links }) => links));
    const pools = [proposed.filter(({ links }) => links === maxLinks), proposed];
    for (const [index, pool] of pools.entries()) {
      const limit = Math.ceil(MAX_CHAIN_OPENINGS * (index + 1) / pools.length);
      for (const row of pool) {
        const key = bot.oracleSigForTraining(row.plan);
        const group = row.shape;
        if (seen.has(key) || (byContact.get(group) ?? 0) >= 3) continue;
        seen.add(key);
        byContact.set(group, (byContact.get(group) ?? 0) + 1);
        const egir = opening(row.plan);
        if (egir?.marks.length) rehearsed.push({ ...row, egir });
        if (seen.size >= limit) break;
      }
    }
    const [front] = rehearsed.slice().sort((a, b) => compareEgirOpening(a.egir, b.egir));
    if (!front) return [];
    const [hold] = rehearsed.filter((row) => row !== front).sort((a, b) => a.egir.openWeight - b.egir.openWeight
      || b.egir.contactHold - a.egir.contactHold || compareEgirOpening(a.egir, b.egir));
    const [growth] = rehearsed.filter((row) => row !== front && row !== hold)
      .sort((a, b) => compareChainGrowth(a.egir, b.egir));
    const [branches] = rehearsed.filter((row) => row.links >= 5 && row !== front && row !== hold && row !== growth)
      .sort((a, b) => compareChainGrowth(a.egir, b.egir));
    return [{ ...front, formation: 'egir-chain-front' }, ...(hold ? [{ ...hold, formation: 'egir-chain-hold' }] : []),
      ...(growth ? [{ ...growth, formation: 'egir-chain-growth' }] : []),
      ...(branches ? [{ ...branches, formation: 'egir-chain-branch' }] : [])];
  }

  function signature(result) {
    const ordered = (values) => values.slice().sort((a, b) => a - b);
    return JSON.stringify([result.marks, result.fed.slice().sort((a, b) => a.uid - b.uid),
      result.layers, result.skadiLayers, ordered(result.down), ordered(result.revives)]);
  }

  function supportCandidates(bases) {
    const healers = problem.pieces.filter(({ uid, heal }) => heal && !raid.has(uid));
    if (!healers.length || !totalGround) return [];
    const developed = [];
    for (const base of bases) {
      const initial = opening(base.plan);
      if (!initial?.marks.length || !initial.healTargets.length) continue;
      const locked = new Set(initial.marks.flatMap(({ from, to }) => [from, to]));
      const occupied = new Set(base.plan.values());
      const expected = signature(initial);
      const proposals = [];
      for (const { uid } of healers) {
        if (locked.has(uid) || initial.down.includes(uid)) continue;
        const own = base.plan.get(uid);
        const current = options.get(uid).find(({ tile, dir }) => tile === own && dir === base.plan.dirOf(uid));
        if (!current) continue;
        const coveredNeed = (option) => initial.healTargets.reduce((sum, { tile, need }) =>
          sum + (option.cover.has(tile) ? need : 0), 0);
        const existing = coveredNeed(current);
        for (const option of options.get(uid)) {
          if (occupied.has(option.tile) && option.tile !== own || option === current) continue;
          const gain = coveredNeed(option) - existing;
          if (gain <= 0) continue;
          const exposed = (weightAt.get(option.tile) ?? 0) / totalGround;
          proposals.push({ uid, option, score: gain - 0.25 * exposed - 0.02 * distance(option.point, current.point) });
        }
      }
      proposals.sort((a, b) => b.score - a.score);
      const contact = initial.healTargets.slice().sort((a, b) => b.need - a.need)[0];
      const origin = coords(contact.tile);
      const sectors = new Set();
      let count = 0;
      for (const { uid, option, score } of proposals.slice(0, 12)) {
        const sector = option.point.map((value, index) => Math.sign(value - origin[index])).join(',');
        if (sectors.has(sector)) continue;
        const plan = edit(base.plan, [[uid, option]]);
        const result = opening(plan);
        if (!result || signature(result) !== expected) continue;
        developed.push({ ...base, plan, egir: result, formation: 'egir-chain-heal', healGain: score });
        sectors.add(sector);
        if (++count === 3) break;
      }
    }
    return developed.sort((a, b) => a.egir.openWeight - b.egir.openWeight
      || b.healGain - a.healGain || b.egir.layers - a.egir.layers).slice(0, 3);
  }

  function candidates(bases) {
    const until = performance.now() + OPENING_MS;
    const ranked = bases.map(() => []);
    const lists = bases.map((base) => variants(base.plan));
    const seen = new Set(bases.map(({ plan }) => bot.oracleSigForTraining(plan)));
    const count = Math.max(...lists.map((list) => list.length), 0);
    for (let i = 0; i < count && cache.size < MAX_OPENINGS && performance.now() < until; i++) {
      for (const [index, base] of bases.entries()) {
        const plan = lists[index][i];
        if (!plan || cache.size >= MAX_OPENINGS || performance.now() >= until) continue;
        const sig = bot.oracleSigForTraining(plan);
        if (seen.has(sig)) continue;
        seen.add(sig);
        const result = opening(plan);
        if (!result) continue;
        const original = opening(base.plan);
        if (!original || compareEgirOpening(result, original) >= 0) continue;
        ranked[index].push({ ...base, plan, formation: 'egir-opening', egir: result });
      }
    }
    return ranked.flatMap((rows) => rows.sort((a, b) => compareEgirOpening(a.egir, b.egir)).slice(0, 1));
  }

  return { opening, candidates, chainCandidates, supportCandidates };
}
