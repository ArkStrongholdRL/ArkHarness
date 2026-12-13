/** V37 evaluation uses the same pressure for the R14 leader and shared pool. */
export function applyLiveBossHp(gd, round) {
  if (gd.modeId !== 'mode_single_20' || gd.raw.config.version?.id !== 'act3autochess@V3_1_1'
      || round !== gd.bossRound) return null;
  const pressure = 1.5;
  gd.r14BossPressure = () => pressure;
  gd.bossHpMul = (_id, targetRound) => targetRound == null || targetRound === round ? pressure : 1;
  return { leaderAtkMul: pressure, poolMul: pressure };
}
