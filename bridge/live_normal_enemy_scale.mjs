import { readFileSync } from 'node:fs';

const profile = JSON.parse(readFileSync(new URL('./live_normal_enemy_scale.json', import.meta.url), 'utf8'));

export function applyLiveNormalEnemyScale(gd, round, { ppo20 = false, newsim = false } = {}) {
  if (gd.modeId !== profile.mode || !Number.isInteger(round) || round < 1
    || round === gd.bossRound || round === gd.hiddenRound) return null;

  const earlyNewsim = newsim && (round === 5 || round === 6);
  const band = earlyNewsim ? profile.newsimRound5To6 : profile.rounds.find(({ through }) => round <= through);
  if (!band) return null;
  const hp = band.hp;
  const atk = ppo20 && round >= 11 ? 3.0 : band.atk;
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
  const basis = earlyNewsim ? band.basis : (ppo20 && round >= 11 ? 'PPO20-r11-23005116 handoff' : profile.basis);
  return { hp, atk, basis };
}

const REGULATION_20_V3_1_1 = Object.freeze([
  [1.20, 1.10, 10, 1.00],
  [1.44, 1.21, 15, 1.00],
  [1.44, 1.21, 15, 1.30],
  [1.73, 1.33, 15, 1.30],
  [2.25, 1.33, 15, 1.30],
  [2.70, 1.46, 15, 1.30],
  [3.23, 1.61, 15, 1.30],
  [3.88, 1.77, 15, 1.30],
  [4.85, 1.77, 15, 1.30],
  [6.31, 1.77, 15, 1.30],
  [7.57, 1.95, 25, 1.30],
  [9.84, 1.95, 25, 1.30],
  [10.23, 1.95, 30, 1.30],
  [12.28, 2.14, 30, 1.30],
  [15.96, 2.14, 30, 1.30],
]);

export function applyRegulation20EnemyScale(gd, round) {
  if (gd.modeId !== 'mode_single_20' || gd.raw.config.version?.id !== 'act3autochess@V3_1_1') return null;
  const row = REGULATION_20_V3_1_1[round - 1];
  if (!row) return null;
  const [hpMul, atkMul, aspdAdd, speedMul] = row;
  const scale = { hpMul, atkMul, aspdAdd, speedMul };
  const original = gd.enemyScale.bind(gd);
  gd.enemyScale = requested => {
    const base = original(requested);
    if (requested !== round) return base;
    // A training round marker makes the spawn code replace the explicit table.
    const { solo20Round, ...rest } = base;
    return { ...rest, ...scale };
  };
  return { ...scale, basis: 'Regulation 20 user correction table' };
}
