import { chooseBoss9Layout } from './boss9.mjs';
import { chooseBoss9Layout as chooseBoss10Layout } from './boss10.mjs';
import { acceptsDirectHealing, generate } from './normal_rule_generator.mjs';

const TALLULAH = 'char_4247_oxi';
const TOCKA_SKILL = 'skchr_tocka_3';
const BOSS9_BUDGET = 8;
export const LIVE_BOSS10_BUDGET = Number(process.env.ARK_HARNESS_BOSS10_BUDGET ?? 32);
const BUDGET_MS = 4500;
const BLUE_GATE_SEEDS = [41501, 41502];

function currentPlan(bot, ps) {
  const plan = new bot.LayoutPlan();
  for (const [tile, piece] of ps.board) {
    if (piece.kind !== 'chess') continue;
    plan.set(piece.uid, tile);
    plan.dirs.set(piece.uid, piece.dir ?? 'RIGHT');
  }
  return plan;
}

function rehearsalInputs(bot, m, ps, chosen, plans, seeds, allowSingle) {
  let candidates = plans;
  if (plans.length === 1 && allowSingle) {
    // The engine needs two distinct plans to construct a rehearsal job.
    // The job is capped at one candidate, so this alternate is never simulated.
    const plan = plans[0];
    const alternate = new bot.LayoutPlan(plan);
    const [uid] = plan.keys();
    alternate.dirs = new Map(plan.dirs);
    alternate.dirs.set(uid, plan.dirOf(uid) === 'RIGHT' ? 'LEFT' : 'RIGHT');
    candidates = [plan, alternate];
  }
  if (candidates.length < 2) return [];
  // Each seed needs fresh input objects, including a fresh mutable shared BOSS pool.
  const budget = m.botRehearsal;
  m.botRehearsal = plans.length;
  try {
    return seeds.map(() => bot.runSteps(bot.createRehearsalSteps(m, ps, chosen, candidates, {
      maxCandidates: plans.length, limits: {},
    })));
  } finally {
    m.botRehearsal = budget;
  }
}

function rehearse(bot, m, ps, chosen, plans, seeds, { sources = [], target, attackers = new Set(), allowSingle }, expired) {
  const jobs = rehearsalInputs(bot, m, ps, chosen, plans, seeds, allowSingle);
  if (!jobs.length) return [];
  const rows = [];
  for (let index = 0; index < plans.length; index++) {
    if (expired()) break;
    const scores = [];
    for (const [i, job] of jobs.entries()) {
      const input = job?.inputs[index];
      if (!input || job.plans[index] !== plans[index]) break;
      const battle = m.newBattle({ ...input, seed: seeds[i] }, { preview: true });
      const damage = new Map();
      let firstBuff = null;
      battle.on('hpChanged', ({ target, delta, credit }) => {
        if (target?.bossPool && delta < 0 && credit?.ownerId === ps.playerId && attackers.has(credit.uid)) {
          damage.set(credit.uid, (damage.get(credit.uid) ?? 0) - delta);
        }
      });
      if (sources.length) {
        const addBuff = battle.addBuff;
        battle.addBuff = function (unit, buff) {
          const applied = addBuff.apply(this, arguments);
          if (unit.uid === target && buff?.key?.startsWith('tocka:s3:atk:') && sources.includes(buff.source?.uid)) {
            firstBuff ??= this.time;
          }
          return applied;
        };
      }
      let ticks = 0;
      while (!battle.finished && ticks < job.cap) {
        if (ticks % 32 === 0 && expired()) return rows;
        battle.step();
        ticks++;
      }
      const result = battle.result();
      const seat = result?.perPlayer?.[ps.playerId];
      if (!seat || result.synthetic || result.errors || !Number.isFinite(result.bossHpLeft)) break;
      scores.push({
        boss: input.boss.poolMax - result.bossHpLeft,
        leaks: seat.leaked.filter(leak => leak.counted !== false).length,
        layers: Object.values(seat.layerGains ?? {}).reduce((sum, value) => sum + value, 0),
        deaths: seat.deaths, seconds: result.time, firstBuff,
        rangedDamage: Object.fromEntries([...attackers].map(uid => [uid, Math.round(damage.get(uid) ?? 0)])),
      });
    }
    rows.push(scores);
  }
  return rows;
}

function chooseLiveBlueGate(E, m, ps, { wave, template, calibratedTiles, facings = {}, expired }) {
  const bot = E.ruleBot;
  const reply = (status, fields = {}) => ({ ok: true, source: 'blue-gate', status, template, ...fields });
  const base = bot.xPlaceProblemForTraining(m, ps);
  if (!base?.pieces.length || !base.model.routes.some(route => route.tiles.length)) return reply('unsupported');
  const allowed = new Set(calibratedTiles.map(tile => tile.join(',')));
  const problem = {
    ...base,
    boss: true,
    facings: new Map(base.chosen.filter(piece => facings[piece.uid]).map(piece => [piece.uid, facings[piece.uid]])),
    pieces: base.pieces.map(piece => ({ ...piece, legal: piece.legal.filter(tile => allowed.has(tile)) })),
  };
  const field = m.deployFieldOf(ps);
  const candidates = generate(bot, m, ps, problem, expired, undefined, undefined, {
    wave, side: 'blue', stageTile: (row, col) => E.board.fieldTile(field, row, col),
  });
  if (!candidates.length) return reply('no_feasible_layout');
  const plans = candidates.map(candidate => candidate.plan);
  const scores = typeof E.bot.createRehearsalSteps === 'function'
    ? rehearse(bot, m, ps, problem.chosen, plans, BLUE_GATE_SEEDS, { allowSingle: true }, expired)
    : E.bot.xRehearseForTraining?.(m, ps, problem.chosen, plans, BLUE_GATE_SEEDS) ?? [];
  const ranked = candidates.flatMap(({ plan, contact }, index) => {
    const rows = scores[index];
    if (rows?.length !== BLUE_GATE_SEEDS.length || rows.some(row => !row ||
      !Number.isFinite(row.boss) || !Number.isFinite(row.leaks) || !Number.isFinite(row.layers))) return [];
    const mean = key => rows.reduce((sum, row) => sum + row[key], 0) / rows.length;
    return [{ plan, contact, boss: mean('boss'), leaks: mean('leaks'), layers: mean('layers') }];
  });
  ranked.sort((a, b) => b.boss - a.boss || a.leaks - b.leaks || b.layers - a.layers);
  const counts = { candidates: candidates.length, scored: ranked.length };
  if (!ranked.length) return reply('rehearsal_unavailable', counts);
  const { plan, ...report } = ranked[0];
  const board = [...plan].map(([uid, tile]) => ({ uid, to: E.board.parseKey(tile), dir: plan.dirOf(uid) }));
  return reply('selected', { ...report, ...counts, board });
}

function stationaryLeaderBody(E, m, ps, wave) {
  const spawn = wave.spawns.find(entry => entry.tag === 'boss');
  const route = wave.routes[spawn?.routeIndex];
  const hitArea = E.normHitArea(ps.gd.enemy(spawn?.enemyKey)?.hitArea);
  if (!hitArea || !route?.start || !route.end || route.motion !== 'WALK' || route.checkpoints?.length
    || !route.start.every((value, i) => value === route.end[i])
    || !route.steps?.length || route.steps.some(step => step.t !== 'wait')) return null;
  const [y, col] = route.start;
  const field = m.deployFieldOf(ps);
  const x = field === 'bossR' && col <= E.board.BOSS_MIRROR_COL / 2 ? E.board.BOSS_MIRROR_COL - col : col;
  const tiles = E.bodyKeys({ x, y, hitArea, side: 'enemy' }).map(key =>
    E.board.boardTileOf(field, Math.floor(key / E.simCols), key % E.simCols).join(','));
  return tiles.length ? { tiles: new Set(tiles), strike: null } : null;
}

export function chooseLiveLeaderLayout(E, m, ps, { template, calibratedTiles, facings }, boss9Only = false) {
  const started = performance.now();
  const expired = () => performance.now() - started >= BUDGET_MS;
  const bot = E.ruleBot;
  const wave = m.bossGroupOf?.(ps)?.wave ?? m.bossWaves?.[0]?.wave;
  const reply = (status, fields = {}) => ({ ok: true, source: 'boss9', status, ...fields });
  if (!wave || wave.templateId !== template) return reply('template_mismatch');
  const bodyModel = bot.fieldModel(m, ps, true);
  const lead = bodyModel.lead ?? stationaryLeaderBody(E, m, ps, wave);
  if (!lead) {
    return boss9Only ? reply('not_giant_boss') :
      chooseLiveBlueGate(E, m, ps, { wave, template, calibratedTiles, facings, expired });
  }
  if (typeof bot.xPlaceProblemForTraining !== 'function') return reply('engine_layout_unavailable');
  const problem = bot.xPlaceProblemForTraining(m, ps);
  const target = problem.pieces.find(piece => piece.rec0.charId === TALLULAH)?.uid;
  const sources = target == null ? [] : problem.pieces.filter(piece => piece.rec0.skill?.skillId === TOCKA_SKILL)
    .map(piece => piece.uid);
  const attackers = new Set(problem.pieces.filter(piece => !piece.heal && piece.dps > 0 &&
    (piece.cls === 'ranged' || piece.rec0.position === 'RANGED')).map(piece => piece.uid));
  const rules = {
    budget: BOSS9_BUDGET,
    allowedTiles: new Set(calibratedTiles.map(tile => tile.join(','))),
    needsHealing: piece => acceptsDirectHealing(piece.rec0, bot.resolveProfile),
    coverage: sources.length ? [{ sources, target }] : [],
    allowSingle: true,
  };
  const native = typeof E.bot.createRehearsalSteps === 'function';
  const adapter = {
    ...bot,
    fieldModel: (match, seat, body) => body ? { ...bodyModel, lead } : bot.fieldModel(match, seat),
    xCurrentPlanForTraining: () => currentPlan(bot, ps),
    xRehearseForTraining: native
      ? (m, ps, chosen, plans, seeds) => rehearse(bot, m, ps, chosen, plans, seeds, {
        sources, target, attackers,
      }, expired)
      : bot.xRehearseForTraining,
  };
  let rule = 'boss10';
  const boss10 = {
    ...adapter,
    normalTrainingPlacement(match, seat, chosen, cap) {
      const placement = bot.normalTrainingPlacement(match, seat, chosen, cap);
      const legal = new Map([...placement.legal].map(([uid, tiles]) => [
        uid, new Set([...tiles].filter(tile => rules.allowedTiles.has(tile))),
      ]));
      return { ...placement, legal, board: plan => [...plan].every(([, tile]) =>
        rules.allowedTiles.has(tile)) ? placement.board(plan) : null };
    },
    xRehearseForTraining(match, seat, chosen, plans, seeds, salt, options) {
      const rows = [];
      for (const plan of plans) {
        if (expired()) break;
        const group = [plan];
        const scored = bot.xRehearseForTraining(match, seat, chosen, group, seeds, salt, options);
        rows.push(...(scored ?? group.map(() => null)));
      }
      return rows;
    },
  };
  let result = chooseBoss10Layout(boss10, m, ps, { budget: LIVE_BOSS10_BUDGET });
  if (result.status !== 'selected' && !expired()) {
    rule = 'boss9';
    result = chooseBoss9Layout(adapter, m, ps, rules);
  }
  if (result.status !== 'selected') return reply(result.status, { rule, details: result.details, candidates: result.candidates });
  const { chosen, plan, status, ...report } = result;
  const board = [...plan].map(([uid, key]) => ({ uid, to: key.split(',').map(Number), dir: plan.dirOf(uid) }));
  return reply(status, { rule, ...report, board, template });
}
