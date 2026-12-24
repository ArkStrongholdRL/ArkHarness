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

// Rounds 1 to 15 as HP, attack, attack speed bonus and move speed. The AlphaArk adapter reads the same rows.
const REGULATION_20_V3_1_1 = profile.regulation20;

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
