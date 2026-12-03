import { chooseBoss9Layout } from './boss9.mjs';
import { acceptsDirectHealing } from './normal_rule_generator.mjs';

const TALLULAH = 'char_4247_oxi';
const TOCKA_SKILL = 'skchr_tocka_3';
const BUDGET = 8;
const BUDGET_MS = 4500;

function currentPlan(bot, ps) {
  const plan = new bot.LayoutPlan();
  for (const [tile, piece] of ps.board) {
    if (piece.kind !== 'chess') continue;
    plan.set(piece.uid, tile);
    plan.dirs.set(piece.uid, piece.dir ?? 'RIGHT');
  }
  return plan;
}

function rehearse(bot, m, ps, chosen, plans, seeds, { sources, target, attackers }, expired) {
  if (plans.length < 2) return [];
  // Each seed needs fresh input objects, including a fresh mutable shared BOSS pool.
  m.botRehearsal = plans.length;
  const jobs = seeds.map(() => bot.runSteps(bot.createRehearsalSteps(m, ps, chosen, plans, {
    maxCandidates: plans.length, limits: {},
  })));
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
        deaths: seat.deaths, seconds: result.time, firstBuff,
        rangedDamage: Object.fromEntries([...attackers].map(uid => [uid, Math.round(damage.get(uid) ?? 0)])),
      });
    }
    rows.push(scores);
  }
  return rows;
}

export function chooseLiveBoss9(E, m, ps, { template, calibratedTiles }) {
  const started = performance.now();
  const bot = E.ruleBot;
  const wave = m.bossGroupOf?.(ps)?.wave ?? m.bossWaves?.[0]?.wave;
  const reply = (status, fields = {}) => ({ ok: true, source: 'boss9', status, ...fields });
  if (!wave || wave.templateId !== template) return reply('template_mismatch');
  if (!bot.fieldModel(m, ps, true).lead) return reply('not_giant_boss');
  if (typeof bot.xPlaceProblemForTraining !== 'function') return reply('engine_layout_unavailable');
  const problem = bot.xPlaceProblemForTraining(m, ps);
  const target = problem.pieces.find(piece => piece.rec0.charId === TALLULAH)?.uid;
  const sources = target == null ? [] : problem.pieces.filter(piece => piece.rec0.skill?.skillId === TOCKA_SKILL)
    .map(piece => piece.uid);
  const attackers = new Set(problem.pieces.filter(piece => !piece.heal && piece.dps > 0 &&
    (piece.cls === 'ranged' || piece.rec0.position === 'RANGED')).map(piece => piece.uid));
  const rules = {
    budget: BUDGET,
    allowedTiles: new Set(calibratedTiles.map(tile => tile.join(','))),
    needsHealing: piece => acceptsDirectHealing(piece.rec0, bot.resolveProfile),
    coverage: sources.length ? [{ sources, target }] : [],
    allowSingle: true,
  };
  const native = typeof E.bot.createRehearsalSteps === 'function';
  const adapter = {
    ...bot,
    xCurrentPlanForTraining: () => currentPlan(bot, ps),
    xRehearseForTraining: native
      ? (m, ps, chosen, plans, seeds) => rehearse(bot, m, ps, chosen, plans, seeds, {
        sources, target, attackers,
      }, () => performance.now() - started >= BUDGET_MS)
      : bot.xRehearseForTraining,
  };
  const result = chooseBoss9Layout(adapter, m, ps, rules);
  if (result.status !== 'selected') return reply(result.status, { details: result.details, candidates: result.candidates });
  const { chosen, plan, status, ...report } = result;
  const board = [...plan].map(([uid, key]) => ({ uid, to: key.split(',').map(Number), dir: plan.dirOf(uid) }));
  return reply(status, { ...report, board, template });
}
