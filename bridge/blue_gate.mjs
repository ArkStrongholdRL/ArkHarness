const SEEDS = [41501, 41502];

export function chooseBlueGateLayout(bot, m, ps, generate, fieldTile, {
  problem = bot.xPlaceProblemForTraining(m, ps), wave = m.bossGroupOf(ps)?.wave, expired = () => false,
} = {}) {
  if (!wave || !problem?.pieces.length || !problem.model.routes.some(route => route.tiles.length)) {
    return { status: 'unsupported' };
  }
  const field = m.deployFieldOf(ps);
  const candidates = generate(bot, m, ps, problem, expired, undefined, undefined, {
    wave,
    side: 'blue',
    stageTile: (r, c) => fieldTile(field, r, c),
  });
  if (!candidates.length) return { status: 'no_feasible_layout' };
  if (candidates.some(candidate => candidate.side !== 'blue')) {
    throw new Error('Blue-gate selector requires the side-aware Harness rule generator');
  }
  const scores = bot.xRehearseForTraining(m, ps, problem.chosen,
    candidates.map(candidate => candidate.plan), SEEDS) ?? [];
  const ranked = candidates.flatMap((candidate, index) => {
    const rows = scores[index];
    if (rows?.length !== SEEDS.length || rows.some(row => !row ||
      !Number.isFinite(row.boss) || !Number.isFinite(row.leaks))) return [];
    const mean = key => rows.reduce((sum, row) => sum + row[key], 0) / rows.length;
    return [{ plan: candidate.plan, contact: candidate.contact, boss: mean('boss'),
      lpLoss: rows.reduce((sum, row) => sum + Math.min(ps.lp, m.gd.lpCapPerRound, row.lpc ?? row.leaks), 0) / rows.length,
      leaks: mean('leaks') }];
  });
  ranked.sort((a, b) => b.boss - a.boss || a.leaks - b.leaks);
  const counts = { candidates: candidates.length, scored: ranked.length };
  if (!ranked.length) return { status: 'rehearsal_unavailable', ...counts };
  return { status: 'selected', chosen: problem.chosen, ...ranked[0], ...counts };
}

export function settleBlueGateLayout(bot, m, ps, { chosen, plan }) {
  bot.applyPlanForPicker(m, ps, chosen, plan);
  const settled = bot.xCurrentPlanForTraining(ps);
  if (settled.size !== plan.size || [...plan].some(([uid, tile]) =>
    settled.get(uid) !== tile || settled.dirOf(uid) !== plan.dirOf(uid))) return { moved: true };
  return null;
}
