// Effective preview multipliers for the recorded V3_1_1 solo regulation 20 R14 fights.
const CALIBRATION = new Map([
  ['boss_6', { multiplier: 1.6, basis: 'games 26/33/37 R14: fixed-board timeout replay' }],
  ['boss_7', { multiplier: 1.25, basis: 'game29 R14: fixed-board timeout replay' }],
  ['boss_11', { multiplier: 5.4, basis: 'game08 R14: verified opening layout; live timeout with at least 50% boss HP remaining' }],
  ['boss_13', { multiplier: 2.2, basis: 'games 22/23/24 R14: fixed-board replay with two clears and one timeout' }],
]);

/** Apply an empirical HP multiplier to the reconstructed match's shared boss pool. */
export function applyLiveBossHp(gd, round, bossId) {
  if (gd.raw.config?.version?.id !== 'act3autochess@V3_1_1' || gd.modeId !== 'mode_single_20'
      || round !== 14) return null;
  const calibration = CALIBRATION.get(bossId);
  if (!calibration) return null;
  const original = gd.bossHpMul.bind(gd);
  gd.bossHpMul = (id) => original(id) * (id === bossId ? calibration.multiplier : 1);
  return calibration;
}
