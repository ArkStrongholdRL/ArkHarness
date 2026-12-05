const CALIBRATION = {
  version: 'act3autochess@V3_1_1',
  modeId: 'mode_single_20',
  round: 14,
  bossId: 'boss_11',
  multiplier: 5.4,
  basis: 'game08 R14: verified opening layout; live timeout with at least 50% boss HP remaining',
};

/** Apply an empirical HP multiplier to the reconstructed match's shared boss pool. */
export function applyLiveBossHp(gd, round, bossId) {
  if (gd.raw.config?.version?.id !== CALIBRATION.version || gd.modeId !== CALIBRATION.modeId
      || round !== CALIBRATION.round || bossId !== CALIBRATION.bossId) return null;
  const original = gd.bossHpMul.bind(gd);
  gd.bossHpMul = (id) => original(id) * (id === bossId ? CALIBRATION.multiplier : 1);
  return { multiplier: CALIBRATION.multiplier, basis: CALIBRATION.basis };
}
