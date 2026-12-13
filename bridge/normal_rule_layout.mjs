import { airFacingAlternatives, deploymentLayerLinks, extraLayerLinks, frontlineDeployment, generate, groundFacingAlternatives, rearControlGrowthCount, hasSkillGrant, heavyLaneCoverage, legalPlacements, normalThreats, placedLayerComponents, positionalSwapAlternatives, positionLayerLinks, prepGainLinks, raidRedeploymentUids, relationAlternatives, safeNormalTile, traitFacingAlternative, unprotectedBackline } from './normal_rule_generator.mjs';
import { compareEgirFront, egirOpeningPlanner, hasEgirOpening } from './normal_rule_egir.mjs';

export const NORMAL_RULE_VERSION = 'red-blue-growth-v37';
const BUDGET_MS = 2500;
const RELATION_REHEARSAL_MS = 650;
const GENERATION_WORK = 3;
const REHEARSAL_WORK = 15;
const REHEARSAL_TICKS_PER_WORK = 16;
const CANDIDATE_MS = 900;
const SCREEN_SEED = 29500;
const CONFIRM_SEED = 29510;
const PRESSURES = [1, 1.2, 1.5];
const [BASE, , STRESS] = PRESSURES;
const CONTROL_PROBE = 'withoutGroundControl';
const GROUND_CONTROL = new Set(['bind', 'stun', 'sleep', 'levitate', 'freeze', 'fear']);
const REHEARSAL_EXPIRED = Symbol('Normal rule rehearsal expired');
const EGIR_CHAINS = new Set(['egir-chain-front', 'egir-chain-hold', 'egir-chain-growth', 'egir-chain-branch', 'egir-chain-heal']);
const ENTRANCE_FORMATIONS = new Set(['entrance-forward', 'entrance-split', 'shared-contact']);
const GROWTH_FORMATIONS = ['gain-trigger', 'skill-grant', 'prep-copy', 'layer-cap', 'layer-bonus',
  'components', 'position-growth', 'row-growth', 'deploy-growth'];

const coords = (tile) => tile.split(',').map(Number);

function addPrepCredit(ps, byBond, layerGainRoom, combatLayers, id, amount) {
  const added = byBond[id] ?? 0;
  const beforePrep = (ps.layers[id] ?? 0) + (combatLayers?.[id] ?? 0);
  const gain = layerGainRoom(beforePrep + added, Math.floor(amount));
  if (gain > 0) byBond[id] = added + gain;
}

function addTriggeredGrowth(ps, byBond, layerGainRoom, combatLayers, gainLinks) {
  for (const { triggers } of gainLinks ?? []) {
    for (const { bond, amount } of triggers) {
      if (bond) addPrepCredit(ps, byBond, layerGainRoom, combatLayers, bond, amount);
    }
  }
}

const totalCredit = (values) => Object.values(values).reduce((sum, gain) => sum + gain, 0);

function projectPosition(ps, layerGainRoom, links, event, previousLayers) {
  const byBond = {};
  for (const { eventType, recipients } of links) {
    if (eventType !== event) continue;
    for (const { bonds, amount } of recipients) {
      for (const id of bonds) addPrepCredit(ps, byBond, layerGainRoom, previousLayers, id, amount);
    }
  }
  return byBond;
}

function projectPrep(ps, layerGainRoom, combatLayers, gainLinks, positionLinks, projectedFin) {
  const fin = projectedFin ?? projectPosition(ps, layerGainRoom, positionLinks, 'SERVER_PREP_FIN');
  const beforeStart = { ...combatLayers };
  for (const [id, n] of Object.entries(fin)) beforeStart[id] = (beforeStart[id] ?? 0) + n;
  const start = projectPosition(ps, layerGainRoom, positionLinks, 'SERVER_PREP_START', beforeStart);
  addTriggeredGrowth(ps, start, layerGainRoom, beforeStart, gainLinks);
  const byBond = { ...fin };
  for (const [id, n] of Object.entries(start)) byBond[id] = (byBond[id] ?? 0) + n;
  return { layers: totalCredit(byBond), fin: totalCredit(fin), start: totalCredit(start), byBond };
}

function equippedSkill(ps, record) {
  const field = ps.fieldRecord?.(record) ?? record;
  const { skillIndex } = ps.loadoutFor?.(record) ?? {};
  return field.skills?.find((entry) => entry.index === skillIndex) ?? field.skill;
}

export function normalRuleBot(bot, board, deriveSeed, resolveProfile, pieceBonds, layerGainRoom) {
  if (typeof bot.xPlaceProblemForTraining === 'function') {
    return {
      ...bot, resolveProfile, pieceBonds, layerGainRoom,
      xPlaceProblemForTraining(m, ps) {
        const problem = bot.xPlaceProblemForTraining(m, ps);
        if (!problem) return problem;
        const pieces = problem.pieces.map((piece) => ({ ...piece, skill: equippedSkill(ps, piece.rec0) }));
        return { ...problem, pieces };
      },
      positionalGainForTraining(m, ps, plan, combatLayers, gainLinks, positionLinks = [], fin) {
        if (!gainLinks?.length && !positionLinks.length) return bot.positionalGainForTraining(m, ps, plan);
        const positionIds = new Set(positionLinks.map(({ garrisonId, copyId }) => copyId ?? garrisonId));
        const player = Object.create(ps);
        const gd = Object.create(ps.gd);
        // Use one cap-aware calculation for direct positional grants and one- or two-tile retriggers.
        gd.garrison = (id) => {
          if (positionIds.has(id)) return null;
          const trait = ps.gd.garrison(id);
          const { effectKey, eventType, bbStr } = trait ?? {};
          if (eventType === 'SERVER_PREP_START' && effectKey === 'SERVER_TRIGGER_ANOTHER'
              && bbStr?.scope === 'front' && (bbStr.event ?? 'SERVER_GAIN') === 'SERVER_GAIN') return null;
          return trait;
        };
        player.gd = gd;
        const base = bot.positionalGainForTraining(m, player, plan);
        const projected = projectPrep(ps, layerGainRoom, combatLayers, gainLinks, positionLinks, fin);
        const byBond = { ...base.byBond };
        for (const [id, n] of Object.entries(projected.byBond)) byBond[id] = (byBond[id] ?? 0) + n;
        return { ...base, byBond, layers: base.layers + projected.layers,
          fin: (base.fin ?? 0) + projected.fin, start: (base.start ?? 0) + projected.start };
      },
    };
  }
  return {
    ...bot, resolveProfile, pieceBonds, layerGainRoom,
    xAirflowForTraining: bot.airflowAtkMul,
    oracleSigForTraining: (plan) => JSON.stringify([...plan].sort(([a], [b]) => a - b)
      .map(([uid, tile]) => [uid, tile, plan.dirOf(uid)])),
    positionalGainForTraining: (m, ps, plan, combatLayers, gainLinks, positionLinks = [], fin) =>
      projectPrep(ps, layerGainRoom, combatLayers, gainLinks, positionLinks, fin),
    xPlaceProblemForTraining(m, ps) {
      const map = m.deployMapFor(ps);
      const model = bot.fieldModel(m, ps);
      const chosen = [];
      const pieces = [];
      for (const [key, piece] of ps.board) {
        if (piece.kind !== 'chess') continue;
        chosen.push(piece);
        const rec0 = ps.gd.chess(piece.id);
        const skill = equippedSkill(ps, rec0);
        const cls = board.placeClass(ps, rec0);
        const heal = rec0.attackKind === 'heal' || rec0.dmgType === 'heal';
        const ground = !heal && rec0.attackKind !== 'none';
        const legal = [...map.keys()].filter((tile) => {
          if (ps.board.get(tile)?.kind === 'token') return false;
          return ps._legal(piece, ...coords(tile));
        });
        pieces.push({ uid: piece.uid, rec: bot.rangeRec(ps, rec0), rec0, skill, cls, legal, key,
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
    || (a.airDowned ?? 0) - (b.airDowned ?? 0);
}

function compareConfirmedRisk(a, b, screeningPressure, pressureOrder) {
  const baseline = compareRisk(a.checks[screeningPressure], b.checks[screeningPressure]);
  if (baseline) return baseline;
  for (const pressure of pressureOrder) {
    if (pressure === screeningPressure) continue;
    const result = compareRisk(a.checks[pressure], b.checks[pressure]);
    if (result) return result;
  }
  return 0;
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
    battle.on('hpChanged', ({ target, source, credit, delta }) => {
      if (target?.isFlying && target.side === 'enemy' && delta < 0 && fixedAir.has((credit ?? source)?.uid)) {
        observed.airDamage -= delta;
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

export function chooseNormalRuleLayout(bot, m, ps, calibratedTiles, direct, { fixedWork = false } = {}) {
  const cap = process.env.ARK_PLACE_CAP;
  process.env.ARK_PLACE_CAP = 'ps';
  try { return choose(bot, m, ps, calibratedTiles, direct, fixedWork); }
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

function choose(bot, m, ps, calibratedTiles, direct, fixedWork) {
  const started = performance.now();
  const wallTime = () => performance.now() - started;
  // Use generation checkpoints and simulated ticks for reproducible searches on the evaluation workers.
  let work = 0;
  const usedBudget = fixedWork ? () => work : wallTime;
  const budgetKey = fixedWork ? 'workBudget' : 'budgetMs';
  let deadline = BUDGET_MS;
  const expired = () => usedBudget() >= deadline;
  const problem = bot.xPlaceProblemForTraining(m, ps);
  const input = calibratedProblem(problem, calibratedTiles);
  const raid = raidRedeploymentUids(bot, m, ps, input);
  const egirActive = hasEgirOpening(m, ps, input);
  if (direct && !egirActive) {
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
    return { ...report, ms: Math.round(wallTime()) };
  }
  const fallbackAllowed = hardSafeProjectedBoard(bot, m, ps, input, undefined, raid);
  const calibratedAbyss = m.gd.modeId === 'mode_multi_abyss'
    && m.gd.raw.config.version?.id === 'act3autochess@V3_1_1';
  const bands = calibratedAbyss ? [STRESS] : PRESSURES;
  const screeningPressure = calibratedAbyss ? STRESS : BASE;
  const report = { source: 'sidecar', version: NORMAL_RULE_VERSION, [budgetKey]: BUDGET_MS, fallbackAllowed,
    ...(raid.size ? { raidRedeployUids: [...raid] } : {}),
    candidates: 0, screened: 0, completed: 0, pressure: { survival: STRESS, bands, growth: screeningPressure } };
  const finish = () => ({ ...report, ms: Math.round(wallTime()) });
  if (!problem?.pieces.length || !problem.model.routes?.length) {
    report.reason = 'No fielded roster or enemy paths';
    return finish();
  }
  const active = Object.entries(problem.bonds).filter(([, b]) => b.active || b.tier > 0).map(([id]) => id);
  const planned = ps._upperPrimary ?? ps._botSelf?.plan?.bonds?.[0]?.id;
  const focus = active.includes(planned) ? planned : null;
  const threats = normalThreats(m, ps, problem);
  const probeControl = threats.heavyEntries.size > 0;
  const laneCoverage = new Map();
  function heavyCoverage(plan) {
    if (!laneCoverage.has(plan)) laneCoverage.set(plan, heavyLaneCoverage(bot, input, plan, raid, threats.heavyEntries));
    return laneCoverage.get(plan);
  }
  const sharedContact = !egirActive && ps.gd.raw.config?.version?.id === 'act3autochess@V3_1_1';
  const options = generate(bot, m, ps, input, () => {
    if (fixedWork) work += GENERATION_WORK;
    return usedBudget() >= CANDIDATE_MS - (egirActive ? 250 : 0);
  }, raid, threats, { sharedContact });
  const egirRevives = egirActive && input.bonds.egirShip.tier >= 2;
  let egir;
  let egirCandidates = [];
  let egirCurrent;
  let egirGeneral = [];
  let egirChains = [];
  let egirSupport = [];
  if (egirActive && options.length) {
    egir = egirOpeningPlanner(bot, m, ps, input, raid, (plan) => projectPosition(ps, bot.layerGainRoom,
      positionLayerLinks(bot, m, ps, input, plan), 'SERVER_PREP_FIN'));
    if (fallbackAllowed) {
      const current = safeDirectPlan(bot, m, ps, input,
        input.pieces.map(({ uid, key, dir }) => ({ uid, to: key && coords(key), dir })), raid);
      if (current) egirCurrent = { side: 'current', plan: current };
    }
    const bases = ['red', 'blue'].map((side) => options.find((row) => row.side === side && !row.formation));
    const entranceBases = options.filter(({ formation }) => ENTRANCE_FORMATIONS.has(formation));
    egirCandidates = egir.candidates([...bases, egirCurrent].filter(Boolean));
    egirChains = egir.chainCandidates([...entranceBases, ...bases, egirCurrent].filter(Boolean));
    egirSupport = egir.supportCandidates([...egirChains, ...egirCandidates, ...entranceBases, ...bases].filter(Boolean));
    report.egirChainCount = egirChains.length;
    report.egirSupportCount = egirSupport.length;
    if (egirRevives) {
      egirGeneral = bases.filter(Boolean).flatMap((base) =>
        groundFacingAlternatives(bot, m, ps, input, base.plan, raid, focus).slice(0, 1)
          .map((plan) => ({ ...base, plan, groundFacing: true })));
    }
    report.egirCandidateCount = egirCandidates.length;
    options.push(...egirCandidates, ...egirChains, ...egirSupport, ...egirGeneral);
  }
  const entranceOptions = options.filter(({ formation }) => ENTRANCE_FORMATIONS.has(formation));
  const observeCasts = !egirActive && hasSkillGrant(ps, input);
  const rearControls = !egirActive && active.length > 0 ? rearControlGrowthCount(ps, input) : 0;
  const observeControl = rearControls > 0;
  const rebuildCannonContact = rearControls >= 2 && m.stageId.endsWith('_m10');
  const killCredit = !egirActive && active.includes('siracusaShip');
  const refineRelations = !egirActive && (observeCasts || observeControl || killCredit
    || input.pieces.filter(({ uid, block }) => block > 0 && !raid.has(uid)).length >= 2);
  report.entranceCandidates = entranceOptions.length;
  report.candidates = options.length;
  report.families = [...new Set(options.map((row) => row.side))];
  report.formations = [...new Set(options.map((row) => row.formation).filter(Boolean))];
  const formationOrder = report.formations.slice();
  for (const formation of GROWTH_FORMATIONS.slice().reverse()) {
    const index = formationOrder.indexOf(formation);
    if (index > 0) formationOrder.unshift(formationOrder.splice(index, 1)[0]);
  }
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
  let multiplier = screeningPressure;
  let withoutGroundControl = false;
  let groundControls = 0;
  let preview;
  let skillCasts;
  let controlEntries;
  const relations = new Map();
  let gates = new Map();
  const previousNormalOpts = m._normalOpts;
  const ownNormalOpts = Object.hasOwn(m, '_normalOpts');
  const prepLinks = new Map();
  function linksFor(plan) {
    if (!prepLinks.has(plan)) {
      const position = positionLayerLinks(bot, m, ps, input, plan);
      const fin = projectPosition(ps, bot.layerGainRoom, position, 'SERVER_PREP_FIN');
      prepLinks.set(plan, { position, fin, gains: prepGainLinks(bot, m, ps, input, plan) });
    }
    return prepLinks.get(plan);
  }
  const evaluate = (plan, seed, pressure) => {
    if (expired()) return null;
    groundControls = 0;
    withoutGroundControl = pressure === CONTROL_PROBE;
    multiplier = withoutGroundControl ? screeningPressure : pressure;
    preview = undefined;
    skillCasts = observeCasts && pressure === screeningPressure ? new Map() : undefined;
    controlEntries = observeControl && pressure === screeningPressure && seed === SCREEN_SEED ? new Map() : undefined;
    gates = threats.heavy ? firstGuards(problem, plan, blockers) : new Map();
    const { gains, position, fin } = linksFor(plan);
    if (Object.keys(fin).length) {
      const player = Object.create(ps);
      player.layers = { ...ps.layers };
      for (const [id, n] of Object.entries(fin)) player.layers[id] = (player.layers[id] ?? 0) + n;
      m._normalOpts = function (seat, ...args) {
        return previousNormalOpts.call(this, seat === ps ? player : seat, ...args);
      };
    }
    let row;
    try {
      row = bot.xRehearseForTraining(m, ps, problem.chosen, [plan], [seed])?.[0]?.[0];
    } catch (error) {
      if (error === REHEARSAL_EXPIRED) return null;
      throw error;
    } finally {
      if (m._normalOpts !== previousNormalOpts) {
        if (ownNormalOpts) m._normalOpts = previousNormalOpts;
        else delete m._normalOpts;
      }
    }
    if (!row || expired()) return null;
    const cap = m.gd.lpCapPerRound;
    const loss = Math.min(cap, row.leaks);
    const prep = bot.positionalGainForTraining(m, ps, plan, row.lg, gains, position, fin);
    const prepResources = gains.reduce((count, { triggers }) => count + triggers.reduce(
      (sum, gain) => sum + (gain.bond ? 0 : gain.amount), 0), 0);
    const score = {
      eliminations: Number(loss >= ps.lp), loss: Math.min(ps.lp, loss), leaks: row.leaks,
      ...(refineRelations ? { siracusaGrowth: row.lg?.siracusaShip ?? 0 } : {}),
      ...preview, ...(probeControl ? { groundControls } : {}), growth: prep.layers + row.layers, prepResources,
      activeGrowth: prep.layers + active.reduce((sum, id) => sum + (row.lg?.[id] ?? 0), 0),
      focusGrowth: focus ? (prep.byBond?.[focus] ?? 0) + (row.lg?.[focus] ?? 0) : 0,
    };
    if (refineRelations) {
      if (!relations.has(plan)) relations.set(plan, new Map());
      relations.get(plan).set(pressure + '/' + seed, { score, skillCasts, controlEntries });
    }
    return score;
  };
  m.newBattle = function (opts, ...args) {
    const spawns = (opts.spawns ?? []).map((spawn) => ({
      ...spawn, mods: { ...spawn.mods, hpMul: (spawn.mods?.hpMul ?? 1) * multiplier,
        atkMul: (spawn.mods?.atkMul ?? 1) * multiplier },
    }));
    if (fixedWork) work += REHEARSAL_WORK;
    const battle = previousBattle.call(this, { ...opts, spawns }, ...args);
    if (skillCasts) {
      const counts = skillCasts;
      battle.on('skillStart', ({ unit }) => {
        if (unit.kind === 'op' && unit.ownerId === ps.playerId) counts.set(unit.uid, (counts.get(unit.uid) ?? 0) + 1);
      });
    }
    if (controlEntries) {
      const entries = controlEntries;
      battle.on('statusApplied', ({ target, status, entered }) => {
        if (!target || !entered || (status !== 'sleep' && status !== 'stun')) return;
        if (target.side !== 'enemy' && !(target.side === 'ally' && target.kind === 'op')) return;
        const tile = target.side === 'ally' ? [target.tileR, target.tileC] : [Math.round(target.y), Math.round(target.x)];
        if (!tile.every(Number.isFinite)) return;
        const key = tile.join(',');
        entries.set(key, (entries.get(key) ?? 0) + 1);
      });
    }
    if (probeControl) {
      const onHeavyLane = ({ source, target, status }) => source?.side === 'ally' && target?.side === 'enemy'
        && target.motion !== 'FLY' && GROUND_CONTROL.has(status)
        && threats.heavyEntries.has(`${Math.round(target.spawnY)},${Math.round(target.spawnX)}`);
      if (withoutGroundControl) {
        battle.on('beforeStatus', (event) => { if (onHeavyLane(event)) event.cancel = true; });
      } else {
        battle.on('statusApplied', (event) => { if (onHeavyLane(event)) groundControls++; });
      }
    }
    if (airRoutes.length || threats.shell || gates.size) {
      preview = observeCombat(battle, ps, { air: airRoutes.length > 0, fixedAir, shell: threats.shell, critical, gates });
    }
    const step = battle.step;
    let ticks = 0;
    battle.step = function (...stepArgs) {
      if (++ticks % REHEARSAL_TICKS_PER_WORK === 0) {
        if (fixedWork) work++;
        if (expired()) throw REHEARSAL_EXPIRED;
      }
      return step.apply(this, stepArgs);
    };
    return battle;
  };
  try {
    const screened = [];
    const baseline = options.find((row) => !row.formation) ?? options[0];
    const facing = traitFacingAlternative(bot, m, ps, input, baseline.plan, raid, focus);
    let currentFacing;
    if (fallbackAllowed && input.pieces.some((p) => p.rec0?.garrisonIds?.some((id) => {
      const trait = ps.gd.garrison(id);
      return trait?.eventType === 'IN_BATTLE' && trait.desc?.includes('身前一格') && trait.bbStr?.give_garrison_id;
    }))) {
      const placements = legalPlacements(m, ps, input);
      if (input.pieces.every(({ uid, key, dir }) => placements.get(uid).some((opt) => opt.tile === key && opt.dir === dir))) {
        const current = new bot.LayoutPlan(input.pieces.map(({ uid, key }) => [uid, key]));
        for (const { uid, dir } of input.pieces) current.dirs.set(uid, dir);
        currentFacing = traitFacingAlternative(bot, m, ps, input, current, raid, focus);
      }
    }
    // Ignore floating-point summation differences between otherwise equal HP totals.
    const airDamageUnits = (row) => Math.round((row.risk.airDamage ?? 0) * 1e6);
    const compareAirDamage = (a, b) => airDamageUnits(b) - airDamageUnits(a);
    const growthFormation = facing || currentFacing || GROWTH_FORMATIONS.some((formation) => formationOrder.includes(formation));
    const compareReviveRisk = (a, b) => {
      if (!egirRevives || !a.worst || !b.worst) return 0;
      const risk = compareRisk(a.worst, b.worst);
      if (risk) return risk;
      const left = egir.opening(a.plan);
      const right = egir.opening(b.plan);
      if (!left || !right) return 0;
      return left.openWeight - right.openWeight;
    };
    const rank = (a, b) => compareReviveRisk(a, b) || compareRisk(a.risk, b.risk) || compareContact(a.risk, b.risk)
      || (egir && focus === 'egirShip' ? b.growth.focusGrowth - a.growth.focusGrowth : 0)
      || (egir ? compareEgirFront(egir.opening(a.plan), egir.opening(b.plan)) : 0)
      || (!growthFormation && !egir ? compareAirDamage(a, b) : 0) || compareRaid(a, b) || b.growth.focusGrowth - a.growth.focusGrowth
      || b.growth.activeGrowth - a.growth.activeGrowth || b.growth.growth - a.growth.growth
      || b.growth.prepResources - a.growth.prepResources
      || compareAirDamage(a, b);
    const facingRow = facing ? { ...baseline, plan: facing, traitFacing: true } : null;
    const currentRow = currentFacing ? { side: 'current', plan: currentFacing, traitFacing: true } : null;
    const ordinaryQueue = [baseline, currentRow, facingRow, ...entranceOptions,
      ...formationOrder.map((f) => options.find((row) => row.formation === f)), ...options];
    const egirBlue = egir && options.find((row) => row.side === 'blue' && !row.formation);
    const egirSkillGrant = egir && options.find((row) => row.formation === 'skill-grant');
    const egirGrowth = egir ? ['blue', 'red'].map((side) => options.find((row) =>
      row.side === side && !row.formation && row.growth > 0)) : [];
    const queue = egir ? [baseline, ...egirGrowth, ...egirSupport, ...entranceOptions, egirSkillGrant, egirBlue, ...egirChains, egirCurrent,
      ...egirCandidates, ...egirGeneral, ...ordinaryQueue] : ordinaryQueue;
    const screenedPlans = new Set();

    const screenStart = usedBudget();
    for (const row of queue) {
      if (!row) continue;
      const signature = bot.oracleSigForTraining(row.plan);
      if (screenedPlans.has(signature)) continue;
      screenedPlans.add(signature);
      const risk = evaluate(row.plan, SCREEN_SEED, screeningPressure);
      if (risk) screened.push({ ...row, risk, growth: risk, checks: { [screeningPressure]: risk } });
      if (expired() || (egir ? screened.length >= 12 || screened.length >= 8 && usedBudget() >= BUDGET_MS * 0.47
        : screened.length >= 2 + report.formations.length && usedBudget() >= BUDGET_MS * 0.47)) break;
    }
    screened.sort(rank);
    const avgBattleCost = (usedBudget() - screenStart) / Math.max(1, screened.length);
    if (airRoutes.length && fixedAir.size && screened.length && usedBudget() < BUDGET_MS * 0.52) {
      const base = screened[0];
      const seen = new Set(screenedPlans);
      report.airScreened = 0;
      for (const plan of airFacingAlternatives(bot, m, ps, input, base.plan, raid, airRoutes)) {
        if (usedBudget() + avgBattleCost >= BUDGET_MS * 0.58) break;
        const key = bot.oracleSigForTraining(plan);
        if (seen.has(key)) continue;
        seen.add(key);
        const risk = evaluate(plan, SCREEN_SEED, screeningPressure);
        if (!risk) continue;
        screened.push({ ...base, plan, risk, growth: risk, checks: { [screeningPressure]: risk }, airFacing: true });
        report.airScreened++;
      }
      screened.sort(rank);
    }
    report.entranceScreened = screened.filter(({ formation }) => ENTRANCE_FORMATIONS.has(formation)).length;
    report.screened = screened.length;
    if (!screened.length) {
      report.reason = 'No rule layout completed rehearsal within the time budget';
      return finish();
    }
    const size = Math.min(screened.length, egir ? 5 : 4,
      Math.max(2, Math.floor((BUDGET_MS - usedBudget() - 90) / (2 * Math.max(1, avgBattleCost)))));
    const baselineScreened = screened.find((row) => row.plan === baseline.plan);
    let supported;
    if (probeControl) {
      let best = -Infinity;
      for (const row of screened) {
        if (compareRisk(row.risk, screened[0].risk) !== 0) continue;
        const cover = heavyCoverage(row.plan);
        if (!cover.length) continue;
        const weakest = Math.min(...cover.map(({ score }) => score));
        if (weakest > best) { best = weakest; supported = row; }
      }
    }
    const entranceFinalist = screened.find((row) => ENTRANCE_FORMATIONS.has(row.formation)
      && compareRisk(row.risk, screened[0].risk) === 0);
    const egirChainFinalist = egir && screened.find((row) => EGIR_CHAINS.has(row.formation));
    const egirOrdinaryFinalists = egir ? screened.filter((row) => !EGIR_CHAINS.has(row.formation)).slice(0, 2) : [];
    const egirSkillFinalist = egirSkillGrant && screened.find((row) => row.plan === egirSkillGrant.plan);
    const egirBlueFinalist = egirBlue && screened.find((row) => row.plan === egirBlue.plan);
    const otherSide = screened[0].side === 'blue' ? 'red' : 'blue';
    const otherSideScreened = screened.find((row) => row.side === otherSide && !row.formation)
      ?? screened.find((row) => row.side === otherSide);
    const shortlist = [...new Set([
      screened[0], egirChainFinalist, ...egirOrdinaryFinalists, egirBlueFinalist, egirSkillFinalist,
      screened.find((row) => row.formation === 'egir-opening' && compareRisk(row.risk, screened[0].risk) === 0),
      supported, otherSideScreened, entranceFinalist, baselineScreened, ...formationOrder.map((f) => screened.find((row) => row.formation === f)),
      screened[0].airFacing ? screened.find((row) => !row.airFacing) : screened.find((row) => row.side !== screened[0].side),
      ...screened,
    ].filter(Boolean))].slice(0, size);
    const egirSeeds = [SCREEN_SEED];
    if (egir) {
      // Every finalist gets the same seeds. Finish the base wave before spending time on pressure bands.
      const pooled = shortlist.map(({ risk }) => [risk]);
      for (const seed of [CONFIRM_SEED, 29520]) {
        if (usedBudget() + avgBattleCost * shortlist.length >= BUDGET_MS - 50) break;
        const trials = shortlist.map(({ plan }) => evaluate(plan, seed, screeningPressure));
        if (!trials.every(Boolean)) break;
        egirSeeds.push(seed);
        trials.forEach((risk, index) => pooled[index].push(risk));
      }
      for (const [index, row] of shortlist.entries()) {
        const trials = pooled[index];
        row.worst = trials.reduce((worst, trial) => compareRisk(trial, worst) > 0 ? trial : worst);
        row.risk = row.growth = row.checks[screeningPressure] = averageScores(trials);
      }
    }
    const shared = [screeningPressure];
    // Compare only bands completed by every candidate, and rehearse the stress band before intermediate bands.
    const usedGroundControl = shortlist.some(({ risk }) => risk.groundControls > 0);
    const pressureTrials = usedGroundControl ? [CONTROL_PROBE, STRESS] : bands.slice().sort((a, b) => b - a);
    for (const band of pressureTrials) {
      if (band === screeningPressure) continue;
      const risks = shortlist.map((row) => evaluate(row.plan, SCREEN_SEED, band));
      if (!risks.every(Boolean)) break;
      shared.push(band);
      shortlist.forEach((row, i) => { row.checks[band] = risks[i]; });
    }
    const pressureOrder = [screeningPressure, ...shared.filter((band) => band !== screeningPressure)];
    const stressCompared = shared.includes(STRESS);
    const rankConfirmed = (a, b) => compareReviveRisk(a, b)
      || compareConfirmedRisk(a, b, screeningPressure, pressureOrder)
      || (stressCompared || egir ? rank(a, b) : compareContact(a.risk, b.risk)
        || compareRaid(a, b) || Number(b === baselineScreened) - Number(a === baselineScreened));
    shortlist.sort(rankConfirmed);
    const finalists = shortlist.slice(0, 2);
    report.confirmSeeds = egirSeeds.length;
    if (!egir && stressCompared && finalists.length === 2
      && usedBudget() + avgBattleCost * shared.length * finalists.length + 60 < BUDGET_MS) {
      const rechecked = finalists.map((row) => shared.map((band) => evaluate(row.plan, CONFIRM_SEED, band)));
      if (rechecked.every((trial) => trial.every(Boolean))) {
        report.confirmSeeds = 2;
        finalists.forEach((row, i) => {
          shared.forEach((band, j) => {
            row.checks[band] = averageScores([row.checks[band], rechecked[i][j]]);
          });
          row.risk = row.checks[screeningPressure];
          row.growth = row.checks[screeningPressure];
        });
        finalists.sort(rankConfirmed);
      }
    }
    if (egir) report.egirChainScreened = screened.filter(({ formation }) => EGIR_CHAINS.has(formation)).length;
    report.entranceShortlisted = shortlist.filter(({ formation }) => ENTRANCE_FORMATIONS.has(formation)).length;
    report.completed = shortlist.length;
    report.pressure.tested = shared.filter((band) => typeof band === 'number').sort((a, b) => a - b);
    report.pressure.usedForChoice = pressureOrder;
    report.comparedFormations = [...new Set(shortlist.map((row) => row.formation).filter(Boolean))];
    let selected = finalists[0];
    const groundBase = EGIR_CHAINS.has(selected.formation)
      ? shortlist.find((row) => !EGIR_CHAINS.has(row.formation)) : selected;
    const groundBases = groundBase
      ? [groundBase, shortlist.find((row) => row.side !== groundBase.side && !EGIR_CHAINS.has(row.formation))].filter(Boolean)
      : [];
    const seeds = egir ? egirSeeds
      : report.confirmSeeds === 2 ? [SCREEN_SEED, CONFIRM_SEED] : [SCREEN_SEED];
    const groundTrials = egir ? seeds.length + shared.length - 1 : seeds.length * shared.length;
    if (groundBase && usedBudget() + avgBattleCost * groundTrials + 30 < BUDGET_MS) {
      const seen = new Set(shortlist.map(({ plan }) => bot.oracleSigForTraining(plan)));
      const alternatives = groundBases.map((base) => groundFacingAlternatives(bot, m, ps, input, base.plan, raid, focus)
        .map((plan) => ({ base, plan })));
      const swaps = positionalSwapAlternatives(bot, m, ps, input, groundBase.plan, raid).flatMap((plan) => {
        const base = groundBase;
        const turned = groundFacingAlternatives(bot, m, ps, input, plan, raid, focus)[0];
        return [{ base, plan, swap: true }, ...(turned ? [{ base, plan: turned, swap: true }] : [])];
      });
      const proposed = [alternatives[0]?.[0], ...swaps, alternatives[1]?.[0], ...alternatives.flatMap((plans) => plans.slice(1))]
        .filter(Boolean);
      report.groundFacingScreened = 0;
      for (const { base, plan, swap } of proposed) {
        if (usedBudget() + avgBattleCost * groundTrials + 30 >= BUDGET_MS) break;
        const key = bot.oracleSigForTraining(plan);
        if (seen.has(key)) continue;
        seen.add(key);
        const checks = {};
        let worst;
        for (const band of shared) {
          const bandSeeds = egir && band !== screeningPressure ? [SCREEN_SEED] : seeds;
          const rows = bandSeeds.map((seed) => evaluate(plan, seed, band));
          if (!rows.every(Boolean)) break;
          checks[band] = averageScores(rows);
          if (egirRevives && band === screeningPressure) {
            worst = rows.reduce((highest, trial) => compareRisk(trial, highest) > 0 ? trial : highest);
          }
        }
        if (Object.keys(checks).length !== shared.length) break;
        report.groundFacingScreened++;
        const variant = { ...base, plan, checks, ...(worst ? { worst } : {}), risk: checks[screeningPressure],
          growth: checks[screeningPressure], groundFacing: true, ...(swap ? { positionalSwap: true } : {}) };
        if (rankConfirmed(variant, selected) < 0) selected = variant;
      }
    }
    if (observeCasts || killCredit) {
      deadline += RELATION_REHEARSAL_MS;
      report[budgetKey] = deadline;
    }
    if (refineRelations && usedBudget() + 2 * avgBattleCost + 50 < deadline) {
      const original = selected;
      const observations = relations.get(original.plan)?.get(screeningPressure + '/' + SCREEN_SEED);
      const proposals = relationAlternatives(bot, m, ps, input, original.plan, raid, focus, observations?.skillCasts);
      report.relationCandidates = [...new Set(proposals.map(({ formation }) => formation))];
      report.relationScreened = 0;
      const paired = [SCREEN_SEED, CONFIRM_SEED];
      const existing = (plan, seed, band) => relations.get(plan)?.get(band + '/' + seed)?.score;
      const comparison = (plan, seed, band) => existing(plan, seed, band) ?? evaluate(plan, seed, band);
      const growthValue = (score) => focus ? score.focusGrowth : score.activeGrowth;
      let best;
      let baselineTrials;
      for (const { formation, plan, grants, priority } of proposals) {
        if (usedBudget() + avgBattleCost + 35 >= deadline) break;
        const first = comparison(plan, SCREEN_SEED, screeningPressure);
        if (!first) break;
        report.relationScreened++;
        if (!observations || compareRisk(first, observations.score) > 0) continue;
        baselineTrials ??= paired.map((seed) => comparison(original.plan, seed, screeningPressure));
        if (!baselineTrials.every(Boolean)) break;
        if (usedBudget() + avgBattleCost + 35 >= deadline) break;
        const confirm = comparison(plan, CONFIRM_SEED, screeningPressure);
        if (!confirm || compareRisk(confirm, baselineTrials[1]) > 0) continue;
        const risk = averageScores([first, confirm]);
        const baselineRisk = averageScores(baselineTrials);
        const difference = compareRisk(risk, baselineRisk);
        const growth = growthValue(risk) - growthValue(baselineRisk);
        const creditedKills = risk.siracusaGrowth - baselineRisk.siracusaGrowth;
        const betterGrowth = growth > 0 || formation === 'kill-credit' && creditedKills > 0;
        const comparePressure = formation === 'front-order' || formation === 'front-group';
        if (difference >= 0 && !betterGrowth && !comparePressure) continue;
        const checks = { [screeningPressure]: risk };
        let pressureImproved = false;
        for (const band of shared) {
          if (band === screeningPressure) continue;
          if (usedBudget() + avgBattleCost + 35 >= deadline) break;
          const old = comparison(original.plan, SCREEN_SEED, band);
          const next = comparison(plan, SCREEN_SEED, band);
          if (!old || !next) break;
          const difference = compareRisk(next, old);
          if (difference > 0) break;
          if (difference < 0) pressureImproved = true;
          checks[band] = next;
        }
        if (Object.keys(checks).length !== shared.length
          || (difference >= 0 && !betterGrowth && !pressureImproved)) continue;
        const candidate = { ...original, plan, formation, risk, growth: risk, checks, grants, priority };
        if (!best || (compareConfirmedRisk(candidate, best, screeningPressure, pressureOrder)
          || growthValue(best.risk) - growthValue(risk) || best.risk.siracusaGrowth - risk.siracusaGrowth) < 0) {
          best = candidate;
        }
      }
      if (best) {
        selected = best;
        report.relationSelected = best.formation;
        report.relationConfirmSeeds = paired.length;
        if (best.grants) report.skillAssignments = best.grants;
        if (best.priority) report.prioritySkillRecipient = true;
      }
    }
    if (observeControl || (observeCasts && active.length > 0)) {
      const original = selected;
      const observations = relations.get(original.plan)?.get(screeningPressure + '/' + SCREEN_SEED);
      const focused = (plan, prior = observations) => relationAlternatives(bot, m, ps, input, plan, raid, focus,
        prior?.skillCasts, { focusedGrowth: true, controlEntries: prior?.controlEntries, pairControls: rebuildCannonContact });
      const proposals = focused(original.plan);
      const grant = proposals.find(({ formation }) => formation === 'skill-recipient');
      const joint = grant && focused(grant.plan).find(({ formation }) => formation === 'control-recipient');
      if (joint) proposals.splice(2, 0, { ...joint, grants: grant.grants, formation: 'skill-and-control-recipient' });
      const pair = proposals.findIndex(({ formation }) => formation === 'control-pair');
      if (pair > 3) proposals.splice(3, 0, ...proposals.splice(pair, 1));

      // Reassign growth links around another viable contact, as a different front changes both casts and disables.
      const contacts = (plan) => [...firstGuards(problem, plan, blockers)].map(([gate, ids]) =>
        gate + ':' + [...ids].map((uid) => uid + '@' + plan.get(uid)).sort().join(',')).join('|');
      const contact = contacts(original.plan);
      const neighbor = rebuildCannonContact && observations && screened.find((row) => compareRisk(row.risk, observations.score) <= 0
        && contacts(row.plan) !== contact);
      if (neighbor && (observeCasts || observeControl)) {
        const prior = relations.get(neighbor.plan)?.get(screeningPressure + '/' + SCREEN_SEED);
        const variants = focused(neighbor.plan, prior);
        for (const type of ['skill-recipient', 'control-recipient', 'control-pair']) {
          const variant = variants.find(({ formation }) => formation === type);
          if (variant) proposals.splice(4, 0, { ...variant, formation: 'contact-' + type });
        }
      }
      if (rebuildCannonContact) {
        const expanded = relationAlternatives(bot, m, ps, input, original.plan, raid, focus, observations?.skillCasts,
          { focusedGrowth: true, controlEntries: observations?.controlEntries, pairControls: true, allowCannonContact: true });
        const carries = expanded.filter(({ formation, plan }) =>
          formation.startsWith('control-') && [...plan.values()].some((tile) => !safeNormalTile(m.stageId, coords(tile))));
        proposals.unshift(...carries.map((row) => ({ ...row, formation: 'cannon-' + row.formation })));
      }
      if (proposals.length) {
        // Reserve a bounded pass after the ordinary selection. Only evaluate gains on matched survival checks.
        deadline = Math.max(deadline, usedBudget() + (rebuildCannonContact ? 3200 : 1550));
        report[budgetKey] = deadline;
        report.focusGrowthCandidates = proposals.length;
        const byPlacement = new Map();
        const read = (plan, seed, band) => {
          const key = band + '/' + seed;
          const known = relations.get(plan)?.get(key)?.score;
          if (!rebuildCannonContact) return known ?? evaluate(plan, seed, band);
          const placement = bot.oracleSigForTraining(plan);
          if (!byPlacement.has(placement)) byPlacement.set(placement, new Map());
          const checks = byPlacement.get(placement);
          if (!checks.has(key)) checks.set(key, known ?? evaluate(plan, seed, band));
          return checks.get(key);
        };
        const trials = [SCREEN_SEED, CONFIRM_SEED, 29520, 29530];
        const reference = trials.map((seed) => read(original.plan, seed, screeningPressure));
        const seen = new Set([bot.oracleSigForTraining(original.plan)]);
        if (reference.every(Boolean)) {
          const baseline = averageScores(reference);
          let bestGrowth = baseline;
          for (const proposal of proposals) {
            if (expired()) break;
            const signature = bot.oracleSigForTraining(proposal.plan);
            if (seen.has(signature)) continue;
            seen.add(signature);
            const scores = [];
            for (const [index, seed] of trials.entries()) {
              const score = read(proposal.plan, seed, screeningPressure);
              if (!score || compareRisk(score, reference[index]) > 0) break;
              scores.push(score);
            }
            if (scores.length !== trials.length) continue;
            const risk = averageScores(scores);
            if (risk.activeGrowth < baseline.activeGrowth) continue;
            const expanded = proposal.formation.startsWith('cannon-');
            const betterGrowth = risk.focusGrowth > bestGrowth.focusGrowth
              || risk.focusGrowth === bestGrowth.focusGrowth && risk.activeGrowth > bestGrowth.activeGrowth;
            if (!betterGrowth && !(expanded && compareRisk(risk, bestGrowth) < 0
                && risk.activeGrowth > bestGrowth.activeGrowth)) continue;
            const checks = { [screeningPressure]: risk };
            const comparisonBands = expanded ? [...new Set([screeningPressure, STRESS, ...shared])] : shared;
            for (const band of comparisonBands) {
              if (band === screeningPressure) continue;
              const before = read(original.plan, SCREEN_SEED, band);
              const after = read(proposal.plan, SCREEN_SEED, band);
              if (!before || !after || compareRisk(after, before) > 0) break;
              checks[band] = after;
            }
            if (Object.keys(checks).length !== comparisonBands.length) continue;
            bestGrowth = risk;
            selected = { ...original, ...proposal, risk, growth: risk, checks };
            report.focusGrowthSelected = proposal.formation;
            report.focusGrowthAdded = risk.focusGrowth - baseline.focusGrowth;
            report.activeGrowthAdded = risk.activeGrowth - baseline.activeGrowth;
            if (proposal.grants) report.skillAssignments = proposal.grants;
          }
        }
      }
    }
    if (observeControl && observeCasts) {
      const original = selected;
      const observations = relations.get(original.plan)?.get(screeningPressure + '/' + SCREEN_SEED);
      const proposals = relationAlternatives(bot, m, ps, input, original.plan, raid, focus, observations?.skillCasts,
        { focusedGrowth: true, controlEntries: observations?.controlEntries, joinGrants: true });
      report.sharedGrowthCandidates = proposals.length;
      if (proposals.length) {
        deadline = Math.max(deadline, usedBudget() + 2500);
        report[budgetKey] = deadline;
        const read = (plan, waveSeed, band) => relations.get(plan)?.get(band + '/' + waveSeed)?.score
          ?? evaluate(plan, waveSeed, band);
        const waveSeeds = [SCREEN_SEED, CONFIRM_SEED, 29520, 29530];
        const reference = waveSeeds.map((waveSeed) => read(original.plan, waveSeed, screeningPressure));
        if (reference.every(Boolean)) {
          let best = averageScores(reference);
          for (const proposal of proposals) {
            const scores = [];
            for (const [index, waveSeed] of waveSeeds.entries()) {
              const risk = read(proposal.plan, waveSeed, screeningPressure);
              if (!risk || compareRisk(risk, reference[index]) > 0) break;
              scores.push(risk);
            }
            if (scores.length !== waveSeeds.length) continue;
            const risk = averageScores(scores);
            if (risk.focusGrowth < best.focusGrowth || risk.activeGrowth <= best.activeGrowth) continue;
            const checks = { [screeningPressure]: risk };
            const comparisonBands = [...new Set([screeningPressure, STRESS, ...shared])];
            for (const band of comparisonBands.slice(1)) {
              const before = read(original.plan, SCREEN_SEED, band);
              const after = read(proposal.plan, SCREEN_SEED, band);
              if (!before || !after || compareRisk(after, before) > 0) break;
              checks[band] = after;
            }
            if (Object.keys(checks).length !== comparisonBands.length) continue;
            best = risk;
            selected = { ...original, ...proposal, risk, growth: risk, checks };
            report.sharedGrowthSelected = true;
          }
        }
      }
    }
    const { gains: gainLinks, position, fin } = linksFor(selected.plan);
    const prep = bot.positionalGainForTraining(m, ps, selected.plan, undefined, gainLinks, position, fin);
    const componentLinks = placedLayerComponents(bot, m, ps, input, selected.plan);
    const extraLinks = extraLayerLinks(bot, m, ps, input, selected.plan);
    const deploymentLinks = deploymentLayerLinks(bot, m, ps, input, selected.plan);
    Object.assign(report, {
      source: 'normal-rule', candidateSource: selected.side,
      forward: selected.forward, contact: selected.contact, teamRadius: selected.maxTeamDistance,
      ...(selected.formation ? { formation: selected.formation } : {}),
      ...(selected.mainEntrance ? { mainEntrance: selected.mainEntrance } : {}),
      ...(componentLinks.length ? { componentLinks } : {}),
      ...(extraLinks.length ? { extraLayerLinks: extraLinks } : {}),
      ...(gainLinks.length ? { prepGainLinks: gainLinks } : {}),
      ...(position.length ? { positionLayerLinks: position } : {}),
      ...(deploymentLinks.length ? { deploymentLayerLinks: deploymentLinks } : {}),
      ...(egir ? { egirOpening: egir.opening(selected.plan) } : {}),
      ...(selected.traitFacing ? { traitFacing: true } : {}),
      ...(selected.raid ? { raidSpace: selected.raid } : {}),
      ...(selected.airFacing ? { airFacing: true } : {}),
      ...(selected.groundFacing ? { groundFacing: true } : {}),
      ...(selected.positionalSwap ? { positionalSwap: true } : {}),
      prepGrowth: prep.layers,
      ...(prep.byBond ? { prepGrowthByBond: prep.byBond } : {}),
      frontline: frontlineDeployment(bot, m, ps, input, selected.plan, raid),
      stress: selected.checks[STRESS], growth: selected.checks[screeningPressure],
      lpLoss: selected.checks[screeningPressure].loss,
      ...(probeControl ? { heavyLanes: heavyCoverage(selected.plan) } : {}),
      ...(selected.checks[CONTROL_PROBE] ? { controlProbe: selected.checks[CONTROL_PROBE] } : {}),
      survival: Object.fromEntries(Object.entries(selected.checks).filter(([band]) => band !== CONTROL_PROBE)),
      ...(focus ? { focus } : {}),
      board: [...selected.plan].map(([uid, tile]) => ({ uid, to: coords(tile), dir: selected.plan.dirOf(uid) })),
    });
    return finish();
  } finally { m.newBattle = previousBattle; }
}
