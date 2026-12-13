import { groundGatePaths, observeGroundGateLeaks, recoverGroundGateLayout } from './ground_gate_recovery.mjs';

const directions = ['RIGHT', 'UP', 'DOWN', 'LEFT'];
const screenSeeds = [29600, 29610, 29620, 29630];
const lateWavePressure = 1.02;

export function initialFixedRosterPlan(bot, m, ps, problem, allowed) {
  const placement = bot.normalTrainingPlacement(m, ps, problem.chosen, ps.deployCap);
  const dependents = new Map();
  for (const [tile, piece] of ps.board) {
    if (piece.kind !== 'token') continue;
    const owned = dependents.get(piece.ownerUid) ?? [];
    owned.push([tile.split(',').map(Number), piece]);
    dependents.set(piece.ownerUid, owned);
  }
  const options = new Map(problem.chosen.map((piece) => [piece.uid,
    [...placement.legal.get(piece.uid)].filter(tile => !allowed || allowed.has(tile)).sort().flatMap((tile) => {
      const dir = directions.find((dir) => (dependents.get(piece.uid) ?? []).every(([point, token]) =>
        ps._legal(token, ...point, { key: tile, piece, dir })));
      return dir ? [{ tile, dir }] : [];
    }),
  ]));
  const owners = new Map();
  const plan = new bot.LayoutPlan();
  const assignments = new Map();
  function put(uid, visited) {
    for (const option of options.get(uid)) {
      if (visited.has(option.tile)) continue;
      visited.add(option.tile);
      const other = owners.get(option.tile);
      if (other !== undefined && !put(other, visited)) continue;
      owners.set(option.tile, uid);
      assignments.set(uid, option);
      return true;
    }
    return false;
  }
  const ordered = [...options.keys()].sort((a, b) => options.get(a).length - options.get(b).length || a - b);
  if (ordered.some((uid) => !put(uid, new Set()))) return null;
  for (const [uid, { tile, dir }] of assignments) {
    plan.set(uid, tile);
    plan.dirs.set(uid, dir);
  }
  return placement.board(plan) ? plan : null;
}

function compareRisk(a, b) {
  return Number(a.defeated) - Number(b.defeated) || a.lp - b.lp || a.leaks - b.leaks;
}

function combinedRisk(rows) {
  return rows.reduce((sum, row) => ({
    defeated: sum.defeated + Number(row.defeated),
    lp: sum.lp + row.lp,
    leaks: sum.leaks + row.leaks,
  }), { defeated: 0, lp: 0, leaks: 0 });
}

function compareWorstRisk(a, b) {
  const worst = rows => rows.reduce((loss, row) => compareRisk(row, loss) > 0 ? row : loss);
  return compareRisk(worst(a), worst(b)) || compareRisk(combinedRisk(a), combinedRisk(b));
}

function compareGrowth(a, b) {
  const value = (rows, key) => rows.reduce((total, row) => total + (row[key] ?? 0), 0);
  return value(b, 'main') - value(a, 'main') || value(b, 'total') - value(a, 'total');
}

/**
 * Rehearse legal alternatives for the deployed roster against the announced wave.
 * Each alternative must preserve the reference's survival on all confirmation seeds.
 */
export function searchFixedRosterLayout({ bot, m, ps, problem, rules, initialPlan, rehearse, createRng, egir, recovery }) {
  const placement = bot.normalTrainingPlacement(m, ps, problem.chosen, ps.deployCap);
  const initial = { plan: initialPlan, family: egir ? 'egir' : 'red-blue' };
  const seen = new Set([bot.oracleSigForTraining(initialPlan)]);
  const candidates = [];
  const cache = new Map();
  const protectBossLp = m.round + 1 === m.gd.bossRound;
  const allowed = recovery?.calibrated && new Set(recovery.calibrated.map(tile => tile.join(',')));
  let battles = 0;
  function offer(plan, family) {
    if (!plan || (allowed && [...plan.values()].some(tile => !allowed.has(tile))) || !placement.board(plan)) return;
    const key = bot.oracleSigForTraining(plan);
    if (seen.has(key)) return;
    seen.add(key);
    candidates.push({ plan, family });
  }
  function trial({ plan }, seed, pressure = 1) {
    const key = bot.oracleSigForTraining(plan) + '/' + seed + '/' + pressure;
    if (!cache.has(key)) {
      battles++;
      cache.set(key, rehearse(plan, seed, pressure));
    }
    return cache.get(key);
  }
  const raid = rules.raidRedeploymentUids(bot, m, ps, problem);
  if (egir) {
    const planner = egir.createPlanner(bot, m, ps, problem, raid, egir.prepEndLayers);
    const bases = [{ plan: initialPlan, side: 'current' }, ...rules.generate(bot, m, ps, problem, () => false, raid)
      .filter(({ formation }) => !formation)].filter(({ plan }) => placement.board(plan));
    const openings = planner.candidates(bases);
    const chains = planner.chainCandidates(bases);
    for (const { plan, formation } of [...openings, ...chains, ...planner.supportCandidates([...chains, ...openings, ...bases])]) {
      offer(plan, formation);
    }
  } else {
    const focus = ps._upperPrimary ?? ps._botSelf?.plan?.bonds?.[0]?.id;
    const pool = bot.candidatePoolForTraining(m, ps, { K: 5, tmpl: 5, edits: 2, max: 12 });
    for (const [index, plan] of (pool?.cands ?? []).entries()) offer(plan, pool.src?.[index] ?? 'native');
    for (const { plan, formation } of rules.relationAlternatives(bot, m, ps, problem, initialPlan, raid, focus)) {
      offer(plan, formation);
    }
    for (const plan of rules.groundFacingAlternatives(bot, m, ps, problem, initialPlan, raid, focus)) {
      offer(plan, 'ground-facing');
    }
    const air = problem.model.routes.filter((route) => route.fly && route.n > 0 && route.tiles.length);
    if (air.length) {
      for (const plan of rules.airFacingAlternatives(bot, m, ps, problem, initialPlan, raid, air)) {
        offer(plan, 'air-facing');
      }
    }
  }
  const firstSeed = screenSeeds[0];
  const incumbent = trial(initial, firstSeed);
  if (!incumbent) return { ...initial, candidates: 0, battles };
  const screen = (rows) => rows.flatMap((candidate) => {
    const score = trial(candidate, firstSeed);
    if (!score || compareRisk(score, incumbent) > 0) return [];
    const safety = protectBossLp ? trial(candidate, firstSeed, lateWavePressure) : null;
    return !protectBossLp || safety ? [{ ...candidate, score, safety }] : [];
  });
  const ranked = screen(candidates);
  const order = (a, b) => compareRisk(a.score, b.score)
    || (protectBossLp ? compareRisk(a.safety, b.safety) : 0) || compareGrowth([a.score], [b.score]);
  ranked.sort(order);
  if (!egir) {
    const rng = createRng(29601);
    const neighbors = candidates.length;
    for (const { plan } of [initial, ...ranked.slice(0, 2)]) {
      for (let i = 0; i < 2; i++) {
        offer(bot.xPerturbForTraining(m, ps, problem.chosen, plan, rng), 'local-edit');
      }
    }
    ranked.push(...screen(candidates.slice(neighbors)));
    ranked.sort(order);
  }
  const reference = screenSeeds.map((seed) => trial(initial, seed));
  if (!reference.every(Boolean)) return { ...initial, candidates: candidates.length, battles };
  const baseSafety = protectBossLp ? screenSeeds.map(seed => trial(initial, seed, lateWavePressure)) : [];
  const checkSafety = protectBossLp && baseSafety.every(Boolean);
  let selected = { ...initial, scores: reference, safety: baseSafety };
  for (const candidate of ranked.slice(0, 4)) {
    const scores = [];
    for (const [index, seed] of screenSeeds.entries()) {
      const score = trial(candidate, seed);
      if (!score || compareRisk(score, reference[index]) > 0) break;
      scores.push(score);
    }
    if (scores.length !== screenSeeds.length) continue;
    const nativeRisk = protectBossLp ? compareWorstRisk(scores, selected.scores)
      : compareRisk(combinedRisk(scores), combinedRisk(selected.scores));
    if (nativeRisk > 0) continue;
    if (checkSafety) {
      const safety = screenSeeds.map(seed => trial(candidate, seed, lateWavePressure));
      if (!safety.every(Boolean)) continue;
      const difference = nativeRisk || compareWorstRisk(safety, selected.safety);
      if (difference < 0 || (difference === 0 && compareGrowth(scores, selected.scores) < 0)) {
        selected = { ...candidate, scores, safety };
      }
      continue;
    }
    const difference = nativeRisk;
    if (difference > 0 || (difference === 0 && compareGrowth(scores, selected.scores) >= 0)) continue;
    const stressBase = trial(initial, firstSeed, 1.5);
    const stress = trial(candidate, firstSeed, 1.5);
    if (stress && stressBase && compareRisk(stress, stressBase) <= 0) selected = { ...candidate, scores };
  }
  const preserveSafety = checkSafety ? (candidate) => {
    const native = screenSeeds.map(seed => trial(candidate, seed));
    if (!native.every(Boolean) || native.some((row, i) => compareRisk(row, reference[i]) > 0)) return false;
    const safety = screenSeeds.map(seed => trial(candidate, seed, lateWavePressure));
    return safety.every(Boolean) && compareWorstRisk(safety, selected.safety) <= 0;
  } : undefined;
  const final = recovery ? recoverGroundGateLayout({ bot, m, ps, problem, rules, placement, raid,
    selected, trial, seeds: screenSeeds, accept: preserveSafety,
    pressure: checkSafety ? lateWavePressure : 1.5, ...recovery }) : selected;
  // All finalists already have a cached native trial for every screen seed.
  const losses = screenSeeds.map(seed => trial(final, seed)?.lp ?? null);
  const lateSafety = checkSafety ? {
    pressure: lateWavePressure,
    nativeLpLoss: losses,
    pressureLpLoss: screenSeeds.map(seed => trial(final, seed, lateWavePressure)?.lp ?? null),
  } : undefined;
  return { plan: final.plan, family: final.family, recovery: final.recovery,
    lpLoss: losses.every(Number.isFinite) ? losses.reduce((a, b) => a + b, 0) / losses.length : null,
    candidates: candidates.length + (final.gateCandidates ?? 0), battles, lateSafety };
}

/** Evaluate the same fixed-roster teacher used for the normal student labels. */
export function chooseFixedNormalLayout({ bot, m, ps, policy, rules, egirRules, calibrated, fork, createRng, deriveSeed }) {
  const original = ps.board;
  const problem = bot.xPlaceProblemForTraining(m, ps);
  const version = policy.NORMAL_RULE_VERSION;
  const source = 'fixed-roster';
  if (!problem?.chosen.length) return { source, version, board: [], candidates: 0 };
  const placement = bot.normalTrainingPlacement(m, ps, problem.chosen, ps.deployCap);
  const allowed = new Set(calibrated.map(tile => tile.join(',')));
  const neutral = initialFixedRosterPlan(bot, m, ps, problem, allowed);
  if (!neutral || !placement.board(neutral)) return { source, version, reason: 'invalid_fixed_roster' };
  try {
    ps.board = placement.board(neutral);
    ps.recompute();
    const report = policy.chooseNormalRuleLayout(bot, m, ps, calibrated, undefined, { fixedWork: true });
    const initialPlan = report.board ? new bot.LayoutPlan(report.board.map(({ uid, to }) => [uid, to.join(',')])) : neutral;
    if (report.board) initialPlan.dirs = new Map(report.board.map(({ uid, dir }) => [uid, dir]));
    const initialBoard = placement.board(initialPlan);
    if (!initialBoard) return { source, version, reason: 'invalid_rule_placement' };
    ps.board = initialBoard;
    ps.recompute();
    const input = bot.xPlaceProblemForTraining(m, ps);
    const paths = groundGatePaths(input);
    const raid = rules.raidRedeploymentUids(bot, m, ps, input);
    const blockers = new Set(input.pieces.filter(piece => piece.block > 0 && !raid.has(piece.uid)).map(piece => piece.uid));
    const layers = { ...ps.layers };
    const focus = ps._upperPrimary ?? ps._botSelf?.plan?.bonds?.[0]?.id;
    const options = new Map();
    function prepare(plan) {
      const key = bot.oracleSigForTraining(plan);
      if (options.has(key)) return options.get(key);
      const shadow = fork();
      try {
        const board = bot.normalTrainingPlacement(shadow.m, shadow.ps,
          [...shadow.ps.board.values()].filter(piece => piece.kind === 'chess'), shadow.ps.deployCap).board(plan);
        if (!board) return null;
        shadow.ps.board = board;
        shadow.ps.recompute();
        shadow.ps.ready = true;
        shadow.ps.resolveTemp();
        shadow.m.dispatch(shadow.ps, 'onPrepEnd', { round: m.round });
        shadow.ps.endPrep();
        const prep = Object.fromEntries(Object.entries(shadow.ps.layers)
          .map(([id, n]) => [id, n - (layers[id] ?? 0)]).filter(([, n]) => n));
        const prepared = { prep, opts: shadow.m._normalOpts(shadow.ps, { preview: true }) };
        options.set(key, prepared);
        return prepared;
      } finally { shadow.m.dispose(); }
    }
    function rehearse(plan, seed, pressure) {
      const prepared = prepare(plan);
      if (!prepared) return null;
      const { prep, opts } = prepared;
      const spawns = pressure === 1 ? opts.spawns : opts.spawns.map(spawn => ({ ...spawn,
        mods: { ...spawn.mods, hpMul: (spawn.mods?.hpMul ?? 1) * pressure, atkMul: (spawn.mods?.atkMul ?? 1) * pressure },
      }));
      const battle = m.newBattle({ ...opts, spawns, seed: deriveSeed(opts.seed, String(seed)) }, { preview: true });
      const groundGates = paths.size >= 2 ? observeGroundGateLeaks(battle, paths, plan, blockers) : undefined;
      while (!battle.finished) battle.step();
      const result = battle.result();
      const outcome = result.perPlayer[ps.playerId];
      if (!outcome || result.synthetic || result.errors) return null;
      const leaks = (outcome.leaked ?? []).filter(leak => leak.counted !== false).length;
      const lp = Math.min(ps.lp, m.gd.lpCapPerRound, leaks);
      const gained = outcome.layerGains ?? {};
      const sum = values => Object.values(values).reduce((total, value) => total + value, 0);
      return { leaks, lp, groundGates, defeated: lp >= ps.lp, main: (prep[focus] ?? 0) + (gained[focus] ?? 0),
        total: sum(prep) + sum(gained) };
    }
    const egir = egirRules.hasEgirOpening(m, ps, input) ? { createPlanner: egirRules.egirOpeningPlanner,
      prepEndLayers: plan => prepare(plan)?.prep ?? {} } : undefined;
    const selected = searchFixedRosterLayout({ bot, m, ps, problem: input, rules, initialPlan, rehearse, createRng, egir,
      recovery: { paths, calibrated } });
    return { ...report, source, version, lpLoss: selected.lpLoss ?? null,
      candidates: selected.candidates, rehearsals: selected.battles,
      candidateSource: selected.family, gateRecovery: selected.recovery, lateSafety: selected.lateSafety,
      board: [...selected.plan].map(([uid, tile]) =>
        ({ uid, to: tile.split(',').map(Number), dir: selected.plan.dirOf(uid) })) };
  } finally {
    ps.board = original;
    ps.recompute();
  }
}

export function searchFixedBossRosterLayout({ bot, m, ps, problem, initialPlan, rehearse, createRng }) {
  const placement = bot.normalTrainingPlacement(m, ps, problem.chosen, ps.deployCap);
  const candidates = new Map();
  function offer(plan, family) {
    if (!plan || !placement.board(plan)) return;
    const key = bot.oracleSigForTraining(plan);
    if (!candidates.has(key)) candidates.set(key, { plan, family });
  }
  offer(initialPlan, 'native');
  const pool = bot.candidatePoolForTraining(m, ps, { K: 6, tmpl: 4, edits: 4, max: 14 });
  for (const [index, plan] of (pool?.cands ?? []).entries()) offer(plan, pool.src?.[index] ?? 'native');
  const rng = createRng(30501);
  for (const { plan } of [...candidates.values()].slice(0, 3)) {
    for (let i = 0; i < 2; i++) offer(bot.xPerturbForTraining(m, ps, problem.chosen, plan, rng), 'local-edit');
  }
  const compare = (a, b) => Number(b.cleared) - Number(a.cleared) || a.lp - b.lp || a.leaks - b.leaks
    || (!a.cleared && !b.cleared ? b.damage - a.damage : 0);
  const ranked = [...candidates.values()].flatMap((candidate) => {
    const score = rehearse(candidate.plan, 30500);
    return score ? [{ ...candidate, score }] : [];
  }).sort((a, b) => compare(a.score, b.score) || compareGrowth([a.score], [b.score]));
  const seeds = [30510, 30520, 30530];
  const reference = seeds.map((seed) => rehearse(initialPlan, seed));
  if (!reference.every(Boolean)) return { plan: initialPlan, family: 'native', candidates: candidates.size };
  for (const candidate of ranked.slice(0, 4)) {
    const scores = seeds.map((seed) => rehearse(candidate.plan, seed));
    if (scores.every((score, index) => score && compare(score, reference[index]) <= 0)
        && (scores.some((score, index) => compare(score, reference[index]) < 0) || compareGrowth(scores, reference) < 0)) {
      return { plan: candidate.plan, family: candidate.family, candidates: candidates.size };
    }
  }
  return { plan: initialPlan, family: 'native', candidates: candidates.size };
}
