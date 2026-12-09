import { airFacingAlternatives, frontlineDeployment, generate, groundFacingAlternatives, legalPlacements, normalThreats, placedLayerComponents, raidRedeploymentUids, safeNormalTile, unprotectedBackline } from './normal_rule_generator.mjs';

export const NORMAL_RULE_VERSION = 'red-blue-growth-v10';
const BUDGET_MS = 2500;
const CANDIDATE_MS = 900;
const SCREEN_SEED = 29500;
const CONFIRM_SEED = 29510;
const PRESSURES = [1, 1.2, 1.5];
const [, MIDDLE, STRESS] = PRESSURES;
const REHEARSAL_EXPIRED = Symbol('Normal rule rehearsal expired');

const coords = (tile) => tile.split(',').map(Number);

function prepPositionGrowth(bot, m, ps, plan, pieceBonds, layerGainRoom, combatLayers) {
  const board = new Map([...ps.board].filter(([, piece]) => piece.kind === 'chess')
    .map(([, piece]) => [plan.get(piece.uid), piece]).filter(([tile]) => tile));
  const byBond = {};
  const gd = ps.gd;
  for (const [tile, source] of board) {
    const dir = plan.dirOf(source.uid);
    for (const trait of bot.positionTraitsOf(m, ps, gd.chess(source.id))) {
      if (trait.kind !== 'pos' || trait.on !== 'SERVER_PREP_START' || !(trait.n > 0)) continue;
      const [neighbor] = bot.rangeTiles({ rangeGrid: [[0, trait.off]] }, ...coords(tile), dir);
      for (const target of [source, board.get(neighbor)].filter(Boolean)) {
        for (const id of pieceBonds(gd, target, m.rules)) {
          if (!ps.bonds[id]?.active || (gd.regulationLayers && gd.bond(id)?.noStack)) continue;
          const added = byBond[id] ?? 0;
          const beforePrep = (ps.layers[id] ?? 0) + (combatLayers?.[id] ?? 0);
          const gain = layerGainRoom(beforePrep + added, Math.floor(trait.n));
          if (gain > 0) byBond[id] = added + gain;
        }
      }
    }
  }
  return { layers: Object.values(byBond).reduce((sum, add) => sum + add, 0), byBond };
}

export function normalRuleBot(bot, board, deriveSeed, resolveProfile, pieceBonds, layerGainRoom) {
  if (typeof bot.xPlaceProblemForTraining === 'function') return { ...bot, resolveProfile, pieceBonds };
  return {
    ...bot, resolveProfile, pieceBonds,
    xAirflowForTraining: bot.airflowAtkMul,
    oracleSigForTraining: (plan) => JSON.stringify([...plan].sort(([a], [b]) => a - b)
      .map(([uid, tile]) => [uid, tile, plan.dirOf(uid)])),
    // Native previews end at settlement. Credit positional traits of the following preparation separately.
    positionalGainForTraining: (m, ps, plan, combatLayers) =>
      prepPositionGrowth(bot, m, ps, plan, pieceBonds, layerGainRoom, combatLayers),
    xPlaceProblemForTraining(m, ps) {
      const map = m.deployMapFor(ps);
      const model = bot.fieldModel(m, ps);
      const chosen = [];
      const pieces = [];
      for (const [key, piece] of ps.board) {
        if (piece.kind !== 'chess') continue;
        chosen.push(piece);
        const rec0 = ps.gd.chess(piece.id);
        const cls = board.placeClass(ps, rec0);
        const heal = rec0.attackKind === 'heal' || rec0.dmgType === 'heal';
        const ground = !heal && rec0.attackKind !== 'none';
        const legal = [...map.keys()].filter((tile) => {
          if (ps.board.get(tile)?.kind === 'token') return false;
          return ps._legal(piece, ...coords(tile));
        });
        pieces.push({ uid: piece.uid, rec: bot.rangeRec(ps, rec0), rec0, cls, legal, key,
          dir: piece.dir ?? 'RIGHT', heal, ground, air: ground && !!rec0.canHitFly,
          block: board.basePositionClass(rec0) === 'melee' && rec0.attackKind !== 'none' ? rec0.stats?.blockCnt ?? 1 : 0,
          dps: bot.effDps(model, rec0), items: (piece.items ?? []).filter(Boolean).map(({ id }) => id) });
      }
      return { map, model, chosen, pieces, bonds: ps.bonds ?? {} };
    },
    xRehearseForTraining(m, ps, chosen, [plan], [seed]) {
      const projected = new Map([...ps.board].filter(([, piece]) => piece.kind !== 'chess'));
      for (const piece of chosen) projected.set(plan.get(piece.uid), { ...piece, dir: plan.dirOf(piece.uid) });
      const opts = m._normalOpts(ps, { preview: true, board: projected });
      const battle = m.newBattle({ ...opts, seed: deriveSeed(opts.seed, String(seed)) }, { preview: true });
      while (!battle.finished) battle.step();
      const result = battle.result();
      const seat = result?.perPlayer?.[ps.playerId];
      if (!seat || result.synthetic || result.errors) return null;
      const lg = seat.layerGains ?? {};
      return [[{ leaks: (seat.leaked ?? []).filter((leak) => leak && leak.counted !== false).length,
        layers: Object.values(lg).reduce((total, count) => total + count, 0), lg }]];
    },
  };
}

function compareRisk(a, b) {
  return a.eliminations - b.eliminations || a.loss - b.loss
    || (a.airLeaks ?? 0) - (b.airLeaks ?? 0) || a.leaks - b.leaks;
}

function compareContact(a, b) {
  return (a.postFrontLeaks ?? 0) - (b.postFrontLeaks ?? 0)
    || (a.worstGroundGateLeaks ?? 0) - (b.worstGroundGateLeaks ?? 0)
    || (a.shellCriticalPeak ?? 0) - (b.shellCriticalPeak ?? 0)
    || (a.shellCriticalHits ?? 0) - (b.shellCriticalHits ?? 0)
    || (a.airDowned ?? 0) - (b.airDowned ?? 0) || (b.airDamage ?? 0) - (a.airDamage ?? 0);
}

function compareRaid(a, b) {
  if (!a.raid || !b.raid) return 0;
  return a.raid.startOnPath - b.raid.startOnPath || a.raid.startInRange - b.raid.startInRange
    || b.raid.landingSlots - a.raid.landingSlots;
}

function firstGuards(problem, plan, blockers) {
  const lanes = new Map();
  const tiles = new Map([...plan].filter(([uid]) => blockers.has(uid)).map(([uid, tile]) => [tile, uid]));
  for (const route of problem.model.routes) {
    if (route.fly || route.n <= 0 || !route.tiles.length) continue;
    const gate = route.tiles[0];
    if (!lanes.has(gate)) lanes.set(gate, new Set());
    const first = route.tiles.find((tile) => tiles.has(tile));
    if (first) lanes.get(gate).add(tiles.get(first));
  }
  return lanes;
}

function observeCombat(battle, ps, { air, fixedAir, shell, critical, gates }) {
  const observed = {};
  const downed = new Set();
  const flying = new Map();
  const gateLeaks = new Map();
  const frontLost = new Set();
  if (air) Object.assign(observed, { airDamage: 0, airDowned: 0 });
  if (gates.size) Object.assign(observed, { worstGroundGateLeaks: 0, postFrontLeaks: 0 });
  if (air || gates.size) {
    battle.on('enemyLeak', ({ enemy }) => {
      if (!enemy.counted && !enemy.isBoss) return;
      if (air) {
        if (!flying.has(enemy.defId)) flying.set(enemy.defId, []);
        flying.get(enemy.defId).push(enemy.isFlying);
      }
      if (enemy.isFlying || !gates.size) return;
      const gate = [Math.round(enemy.spawnY), Math.round(enemy.spawnX)].join(',');
      if (!gates.has(gate)) return;
      const n = (gateLeaks.get(gate) ?? 0) + 1;
      gateLeaks.set(gate, n);
      observed.worstGroundGateLeaks = Math.max(observed.worstGroundGateLeaks, n);
      if (frontLost.has(gate)) observed.postFrontLeaks++;
    });
    battle.on('death', ({ unit, reason }) => {
      if (unit.side !== 'ally' || reason !== 'killed') return;
      if (air && fixedAir.has(unit.uid)) {
        downed.add(unit.uid);
        observed.airDowned = downed.size;
      }
      for (const [gate, guards] of gates) if (guards.has(unit.uid)) frontLost.add(gate);
    });
  }
  if (air) {
    battle.on('damaged', ({ target, source, credit, amount }) => {
      if (target?.isFlying && target.side === 'enemy' && fixedAir.has((credit ?? source)?.uid) && amount > 0) {
        observed.airDamage += amount;
      }
    });
    const result = battle.result;
    battle.result = function (...args) {
      const outcome = result.apply(this, args);
      const leaks = outcome?.perPlayer?.[ps.playerId]?.leaked;
      if (this.finished && leaks && observed.airLeaks === undefined) {
        const counts = new Map();
        observed.airLeaks = leaks.filter((leak) => {
          if (leak.counted === false) return false;
          const key = leak.enemyKey;
          const index = counts.get(key) ?? 0;
          counts.set(key, index + 1);
          return flying.get(key)?.[index] ?? ps.gd.enemy(key)?.isFlyEnemy;
        }).length;
      }
      return outcome;
    };
  }
  if (shell) {
    Object.assign(observed, { shellCriticalPeak: 0, shellCriticalHits: 0 });
    const fx = battle.fx;
    battle.fx = function (kind, data) {
      if (kind === 'bombard' && data?.kind === 'emppnt') {
        const count = this.allyUnits.filter((u) => u.alive && critical.has(u.uid)
          && Math.hypot(u.x - data.x, u.y - data.y) <= data.r).length;
        observed.shellCriticalPeak = Math.max(observed.shellCriticalPeak, count);
        observed.shellCriticalHits += count;
      }
      return fx.apply(this, arguments);
    };
  }
  return observed;
}

function averageScores(rows) {
  return Object.fromEntries(Object.keys(rows[0]).map((key) => [
    key, rows.reduce((sum, row) => sum + (row[key] ?? 0), 0) / rows.length,
  ]));
}

function calibratedProblem(problem, calibratedTiles) {
  if (!calibratedTiles || !problem?.pieces) return problem;
  const allowed = new Set(calibratedTiles.map(([r, c]) => r + ',' + c));
  return { ...problem, pieces: problem.pieces.map((p) => ({
    ...p, legal: p.legal.filter((tile) => allowed.has(tile)),
  })) };
}

export function hardSafeProjectedBoard(bot, m, ps, problem = bot.xPlaceProblemForTraining(m, ps),
  calibratedTiles, raid = raidRedeploymentUids(bot, m, ps, problem)) {
  if (!problem?.pieces) return true;
  if (!problem.pieces.every((p) => p.key && safeNormalTile(m.stageId, coords(p.key)))) return false;
  const board = new bot.LayoutPlan(problem.pieces.map((p) => [p.uid, p.key]));
  for (const p of problem.pieces) board.dirs.set(p.uid, p.dir);
  const { placed, capacity } = frontlineDeployment(bot, m, ps, calibratedProblem(problem, calibratedTiles), board, raid);
  return placed === capacity && unprotectedBackline(bot, m, ps, problem, board, raid).length === 0;
}

export function chooseNormalRuleLayout(bot, m, ps, calibratedTiles, direct) {
  const cap = process.env.ARK_PLACE_CAP;
  process.env.ARK_PLACE_CAP = 'ps';
  try { return choose(bot, m, ps, calibratedTiles, direct); }
  finally {
    if (cap === undefined) delete process.env.ARK_PLACE_CAP;
    else process.env.ARK_PLACE_CAP = cap;
  }
}

function safeDirectPlan(bot, m, ps, input, board, raid) {
  if (!input?.pieces.length || !Array.isArray(board) || board.length !== input.pieces.length) return null;
  const placements = legalPlacements(m, ps, input);
  const plan = new bot.LayoutPlan();
  const occupied = new Set();
  for (const row of board) {
    if (!row || !Array.isArray(row.to) || row.to.length !== 2 || !row.to.every(Number.isInteger)) return null;
    const { uid, dir } = row;
    const tile = row.to.join(',');
    if (plan.has(uid) || occupied.has(tile)
      || !placements.get(uid)?.some((option) => option.tile === tile && option.dir === dir)) return null;
    plan.set(uid, tile);
    plan.dirs.set(uid, dir);
    occupied.add(tile);
  }
  const fielded = [...ps.board.values()].filter(({ kind }) => kind === 'chess');
  if (fielded.length !== plan.size || !fielded.every(({ uid }) => plan.has(uid))) return null;
  const projected = bot.normalTrainingPlacement(m, ps, input.chosen).board(plan);
  if (!projected || projected.size !== ps.board.size) return null;
  const { placed, capacity } = frontlineDeployment(bot, m, ps, input, plan, raid);
  return placed === capacity && unprotectedBackline(bot, m, ps, input, plan, raid, false).length === 0 ? plan : null;
}

function choose(bot, m, ps, calibratedTiles, direct) {
  const started = performance.now();
  const elapsed = () => performance.now() - started;
  const expired = () => elapsed() >= BUDGET_MS;
  const problem = bot.xPlaceProblemForTraining(m, ps);
  const input = calibratedProblem(problem, calibratedTiles);
  const raid = raidRedeploymentUids(bot, m, ps, input);
  if (direct) {
    const fallbackAllowed = !!(input && safeDirectPlan(bot, m, ps, input,
      input.pieces.map(({ uid, key, dir }) => ({ uid, to: key && coords(key), dir })), raid));
    const report = { source: 'direct-student', version: NORMAL_RULE_VERSION, model: direct.model,
      completed: 0, fallbackAllowed, ...(raid.size ? { raidRedeployUids: [...raid] } : {}) };
    try {
      const candidate = input?.pieces.length ? direct.choose(bot, m, ps, input) : null;
      const board = Array.isArray(candidate) ? candidate : candidate?.board;
      const plan = safeDirectPlan(bot, m, ps, input, board, raid);
      if (plan) {
        report.board = [...plan].map(([uid, tile]) => ({ uid, to: coords(tile), dir: plan.dirOf(uid) }));
        if (candidate.redBlueFocus) report.redBlueFocus = candidate.redBlueFocus;
        if (candidate.engagementMode) report.engagementMode = candidate.engagementMode;
      } else {
        report.reason = candidate?.fallback ?? 'No executable direct layout on calibrated tiles';
      }
    } catch (error) {
      report.reason = error.message;
    }
    return { ...report, ms: Math.round(elapsed()) };
  }
  const fallbackAllowed = hardSafeProjectedBoard(bot, m, ps, input, undefined, raid);
  const report = { source: 'sidecar', version: NORMAL_RULE_VERSION, budgetMs: BUDGET_MS, fallbackAllowed,
    ...(raid.size ? { raidRedeployUids: [...raid] } : {}),
    candidates: 0, screened: 0, completed: 0, pressure: { survival: STRESS, bands: PRESSURES, growth: MIDDLE } };
  const finish = () => ({ ...report, ms: Math.round(elapsed()) });
  if (!problem?.pieces.length || !problem.model.routes?.length) {
    report.reason = 'No fielded roster or enemy paths';
    return finish();
  }
  const active = Object.entries(problem.bonds).filter(([, b]) => b.active || b.tier > 0).map(([id]) => id);
  const planned = ps._botSelf?.plan?.bonds?.[0]?.id;
  const focus = active.includes(planned) ? planned : null;
  const threats = normalThreats(m, ps, problem);
  const options = generate(bot, m, ps, input, () => elapsed() >= CANDIDATE_MS, raid, threats);
  report.candidates = options.length;
  report.families = [...new Set(options.map((row) => row.side))];
  report.formations = [...new Set(options.map((row) => row.formation).filter(Boolean))];
  const formationOrder = report.formations.slice();
  const componentIndex = formationOrder.indexOf('components');
  if (componentIndex > 0) formationOrder.unshift(formationOrder.splice(componentIndex, 1)[0]);
  if (!options.length) {
    report.reason = 'No rule-compliant layout on calibrated tiles';
    return finish();
  }

  const airRoutes = problem.model.routes.filter((route) => route.fly && route.n > 0 && route.tiles.length);
  const fixedAir = new Set(problem.pieces.filter((p) => p.air && !p.heal && p.dps > 0 && !raid.has(p.uid))
    .map((p) => p.uid));
  const blockers = new Set(problem.pieces.filter((p) => p.block > 0 && !raid.has(p.uid)).map((p) => p.uid));
  const critical = new Set([...fixedAir, ...blockers, ...problem.pieces.filter((p) => p.heal && !raid.has(p.uid)).map((p) => p.uid)]);
  const previousBattle = m.newBattle;
  let multiplier = MIDDLE;
  let preview;
  let gates = new Map();
  const evaluate = (plan, seed, pressure) => {
    if (expired()) return null;
    multiplier = pressure;
    preview = undefined;
    gates = threats.heavy ? firstGuards(problem, plan, blockers) : new Map();
    let row;
    try {
      row = bot.xRehearseForTraining(m, ps, problem.chosen, [plan], [seed])?.[0]?.[0];
    } catch (error) {
      if (error === REHEARSAL_EXPIRED) return null;
      throw error;
    }
    if (!row || expired()) return null;
    const cap = m.gd.lpCapPerRound;
    const loss = Math.min(cap, row.leaks);
    const prep = bot.positionalGainForTraining(m, ps, plan, row.lg);
    return {
      eliminations: Number(loss >= ps.lp), loss: Math.min(ps.lp, loss), leaks: row.leaks,
      ...preview, growth: prep.layers + row.layers,
      activeGrowth: prep.layers + active.reduce((sum, id) => sum + (row.lg?.[id] ?? 0), 0),
      focusGrowth: focus ? (prep.byBond?.[focus] ?? 0) + (row.lg?.[focus] ?? 0) : 0,
    };
  };
  m.newBattle = function (opts, ...args) {
    const spawns = (opts.spawns ?? []).map((spawn) => ({
      ...spawn, mods: { ...spawn.mods, hpMul: (spawn.mods?.hpMul ?? 1) * multiplier,
        atkMul: (spawn.mods?.atkMul ?? 1) * multiplier },
    }));
    const battle = previousBattle.call(this, { ...opts, spawns }, ...args);
    if (airRoutes.length || threats.shell || gates.size) {
      preview = observeCombat(battle, ps, { air: airRoutes.length > 0, fixedAir, shell: threats.shell, critical, gates });
    }
    const step = battle.step;
    let ticks = 0;
    battle.step = function (...stepArgs) {
      if (++ticks % 16 === 0 && expired()) throw REHEARSAL_EXPIRED;
      return step.apply(this, stepArgs);
    };
    return battle;
  };
  try {
    const screened = [];
    const rank = (a, b) => compareRisk(a.risk, b.risk) || compareContact(a.risk, b.risk)
      || compareRaid(a, b) || b.growth.focusGrowth - a.growth.focusGrowth
      || b.growth.activeGrowth - a.growth.activeGrowth || b.growth.growth - a.growth.growth;
    const queue = [...new Set([
      options.find((row) => !row.formation), ...formationOrder.map((f) => options.find((row) => row.formation === f)),
      ...options,
    ].filter(Boolean))];
    const screenStart = elapsed();
    for (const row of queue) {
      const risk = evaluate(row.plan, SCREEN_SEED, MIDDLE);
      if (risk) screened.push({ ...row, risk, growth: risk, checks: { [MIDDLE]: risk } });
      if (expired() || screened.length >= 2 + report.formations.length && elapsed() >= BUDGET_MS * 0.47) break;
    }
    screened.sort(rank);
    const avgBattleMs = (elapsed() - screenStart) / Math.max(1, screened.length);
    if (airRoutes.length && fixedAir.size && screened.length && elapsed() < BUDGET_MS * 0.52) {
      const base = screened[0];
      const seen = new Set(options.map((row) => bot.oracleSigForTraining(row.plan)));
      report.airScreened = 0;
      for (const plan of airFacingAlternatives(bot, m, ps, input, base.plan, raid, airRoutes)) {
        if (elapsed() + avgBattleMs >= BUDGET_MS * 0.58) break;
        const key = bot.oracleSigForTraining(plan);
        if (seen.has(key)) continue;
        seen.add(key);
        const risk = evaluate(plan, SCREEN_SEED, MIDDLE);
        if (!risk) continue;
        screened.push({ ...base, plan, risk, growth: risk, checks: { [MIDDLE]: risk }, airFacing: true });
        report.airScreened++;
      }
      screened.sort(rank);
    }
    report.screened = screened.length;
    if (!screened.length) {
      report.reason = 'No rule layout completed rehearsal within the time budget';
      return finish();
    }
    const size = Math.min(screened.length, 4, Math.max(2, Math.floor((BUDGET_MS - elapsed() - 90) / (2 * Math.max(1, avgBattleMs)))));
    const shortlist = [...new Set([
      screened[0], ...formationOrder.map((f) => screened.find((row) => row.formation === f)),
      screened[0].airFacing ? screened.find((row) => !row.airFacing) : screened.find((row) => row.side !== screened[0].side),
      ...screened,
    ].filter(Boolean))].slice(0, size);
    const shared = [MIDDLE];
    // Use only pressure bands completed by every finalist.
    for (const band of [PRESSURES[0], STRESS]) {
      const risks = shortlist.map((row) => evaluate(row.plan, SCREEN_SEED, band));
      if (!risks.every(Boolean)) break;
      shared.push(band);
      shortlist.forEach((row, i) => { row.checks[band] = risks[i]; });
    }
    for (const row of shortlist) row.risk = averageScores(shared.map((band) => row.checks[band]));
    shortlist.sort(rank);
    const finalists = shortlist.slice(0, 2);
    report.confirmSeeds = 1;
    if (shared.length === PRESSURES.length && finalists.length === 2
      && elapsed() + avgBattleMs * PRESSURES.length * finalists.length + 60 < BUDGET_MS) {
      const rechecked = finalists.map((row) => PRESSURES.map((band) => evaluate(row.plan, CONFIRM_SEED, band)));
      if (rechecked.every((trial) => trial.every(Boolean))) {
        report.confirmSeeds = 2;
        finalists.forEach((row, i) => {
          PRESSURES.forEach((band, j) => {
            row.checks[band] = averageScores([row.checks[band], rechecked[i][j]]);
          });
          row.risk = averageScores(PRESSURES.map((band) => row.checks[band]));
          row.growth = row.checks[MIDDLE];
        });
        finalists.sort(rank);
      }
    }
    report.completed = shortlist.length;
    report.pressure.tested = shared.slice().sort((a, b) => a - b);
    report.comparedFormations = [...new Set(shortlist.map((row) => row.formation).filter(Boolean))];
    let selected = finalists[0];
    const groundBase = selected;
    const seeds = report.confirmSeeds === 2 ? [SCREEN_SEED, CONFIRM_SEED] : [SCREEN_SEED];
    const groundTrials = seeds.length * shared.length;
    if (elapsed() + avgBattleMs * groundTrials + 30 < BUDGET_MS) {
      const seen = new Set(options.map(({ plan }) => bot.oracleSigForTraining(plan)));
      report.groundFacingScreened = 0;
      for (const plan of groundFacingAlternatives(bot, m, ps, input, groundBase.plan, raid, focus)) {
        if (elapsed() + avgBattleMs * groundTrials + 30 >= BUDGET_MS) break;
        const key = bot.oracleSigForTraining(plan);
        if (seen.has(key)) continue;
        seen.add(key);
        const checks = {};
        for (const band of shared) {
          const rows = seeds.map((seed) => evaluate(plan, seed, band));
          if (!rows.every(Boolean)) break;
          checks[band] = averageScores(rows);
        }
        if (Object.keys(checks).length !== shared.length) break;
        report.groundFacingScreened++;
        const variant = { ...groundBase, plan, checks, risk: averageScores(Object.values(checks)),
          growth: checks[MIDDLE], groundFacing: true };
        if (rank(variant, selected) < 0) selected = variant;
      }
    }
    const prep = bot.positionalGainForTraining(m, ps, selected.plan);
    const componentLinks = placedLayerComponents(bot, m, ps, input, selected.plan);
    Object.assign(report, {
      source: 'normal-rule', candidateSource: selected.side,
      forward: selected.forward, contact: selected.contact, teamRadius: selected.maxTeamDistance,
      ...(selected.formation ? { formation: selected.formation } : {}),
      ...(componentLinks.length ? { componentLinks } : {}),
      ...(selected.raid ? { raidSpace: selected.raid } : {}),
      ...(selected.airFacing ? { airFacing: true } : {}),
      ...(selected.groundFacing ? { groundFacing: true } : {}),
      prepGrowth: prep.layers,
      ...(prep.byBond ? { prepGrowthByBond: prep.byBond } : {}),
      frontline: frontlineDeployment(bot, m, ps, input, selected.plan, raid),
      stress: selected.checks[STRESS], growth: selected.checks[MIDDLE],
      survival: selected.checks,
      ...(focus ? { focus } : {}),
      board: [...selected.plan].map(([uid, tile]) => ({ uid, to: coords(tile), dir: selected.plan.dirOf(uid) })),
    });
    return finish();
  } finally { m.newBattle = previousBattle; }
}
