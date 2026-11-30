import { readFileSync } from 'node:fs';

const profile = JSON.parse(readFileSync(new URL('./live_normal_enemy_scale.json', import.meta.url), 'utf8'));

export function applyLiveNormalEnemyScale(gd, round) {
  if (gd.modeId !== profile.mode || !Number.isInteger(round) || round < 1
    || round === gd.bossRound || round === gd.hiddenRound) return null;

  const band = profile.rounds.find(({ through }) => round <= through);
  if (!band) return null;
  const { hp, atk } = band;
  if (![hp, atk].every((value) => Number.isFinite(value) && value > 0)) {
    throw new Error(`Invalid live enemy scale for round ${round}`);
  }
  const original = gd.enemyScale.bind(gd);
  gd.enemyScale = (requestedRound) => {
    const base = original(requestedRound);
    return requestedRound === round
      ? { ...base, hpMul: base.hpMul * hp, atkMul: base.atkMul * atk }
      : base;
  };
  return { hp, atk, basis: profile.basis };
}
