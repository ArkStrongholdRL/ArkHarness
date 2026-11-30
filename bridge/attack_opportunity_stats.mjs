// Diagnostic counters for HP removed by fielded chess during rehearsal.
export function trackAttackOpportunities(battle, realUid = new Map()) {
  const stats = new Map();
  battle.on('hpChanged', ({ credit, target, dmg, hpRemoved }) => {
    if (credit?.kind !== 'op' || credit.side !== 'ally' || target.side !== 'enemy') return;
    const uid = realUid.get(credit.uid) ?? credit.uid;
    const row = stats.get(uid) ?? {
      uid, hits: 0, damage: 0, skillHits: 0, skillDamage: 0,
      leaderSkillHits: 0, leaderSkillDamage: 0,
    };
    row.hits++;
    row.damage += hpRemoved;
    if (credit.skill?.active || dmg?.isSkill) {
      row.skillHits++;
      row.skillDamage += hpRemoved;
      row.firstSkillHit ??= battle.time;
      row.lastSkillHit = battle.time;
      if (target.bossPool) {
        row.leaderSkillHits++;
        row.leaderSkillDamage += hpRemoved;
      }
    }
    stats.set(uid, row);
  });
  return stats;
}

export function capRehearsalTime(battle, seconds) {
  if (!(seconds > 0)) return;
  const step = battle.step;
  battle.step = function (...args) {
    const result = step.apply(this, args);
    if (!this.finished && this.time >= seconds) this.forceEnd('timeout');
    return result;
  };
}

/** One record per counted leaker. Block intervals and HP removal come from live simulation events. */
export function trackLeakContacts(battle, radiusSq) {
  const units = new Map();
  const leaked = [];
  const get = (enemy) => {
    if (!units.has(enemy.id)) units.set(enemy.id, { hits: {}, damage: 0 });
    return units.get(enemy.id);
  };
  const point = (unit) => [Math.round(unit.y), Math.round(unit.x)];
  battle.on('blocked', ({ blocker, enemy }) => {
    if (!enemy.counted) return;
    get(enemy).block = { entity: blocker.id, uid: blocker.uid ?? null, id: blocker.defId, tile: point(blocker), start: battle.time, hits: {} };
  });
  battle.on('hpChanged', ({ credit, target, hpRemoved }) => {
    if (target?.side !== 'enemy' || !target.counted || credit?.side !== 'ally' || !(hpRemoved > 0)) return;
    const row = get(target);
    const key = credit.uid ?? credit.defId;
    const add = (hits) => {
      const by = hits[key] ??= { hits: 0, damage: 0, skillHits: 0 };
      by.hits++;
      by.damage += hpRemoved;
      by.last = battle.time;
      if (credit.skill?.active) by.skillHits++;
    };
    add(row.hits);
    row.damage += hpRemoved;
    if (target.blockedBy && row.block && row.block.end === undefined) add(row.block.hits);
  });

  const release = battle._stealthSwitch;
  battle._stealthSwitch = function (enemy, ...args) {
    const block = units.get(enemy?.id)?.block;
    if (block && !enemy.blockedBy && block.end === undefined) {
      const old = this.allyUnits.find((ally) => ally.id === block.entity);
      const flags = enemy.s.flags;
      block.end = this.time;
      block.reason = old && !old.alive ? old.removeReason ?? 'blocker-removed'
        : old?.s.flags.noBlock ? 'blocker-disabled'
        : flags.unblockable || flags.levitate || flags.fear || flags.sleep ? 'enemy-status'
        : 'released';
    }
    return release.call(this, enemy, ...args);
  };

  const allowed = battle._blockerFor;
  battle._blockerFor = function (ally, enemy, weight, fly = enemy.isFlying) {
    const result = allowed.call(this, ally, enemy, weight, fly);
    if (result || !enemy.counted || !ally.alive || !ally.deployed || ally.hidden) return result;
    const s = ally.s;
    if (s.blockCnt <= 0 || s.flags.noBlock || s.flags.sleep || s.flags.noNewBlock) return result;
    if (fly ? !(s.flags.blockFly || ally.profile?.blockFly)
      : (!ally.ground || s.flags.liftoff || this.grid.tile(ally.tileR, ally.tileC).pass !== 'ALL')) return result;
    const scale = fly ? 1 + (s.blockRadiusScale || 0) : 1;
    const radius = ally.kind === 'device' ? radiusSq.device : fly ? radiusSq.fly * scale * scale : radiusSq.ground;
    if ((enemy.x - ally.x) ** 2 + (enemy.y - ally.y) ** 2 >= radius) return result;
    const used = ally.blocking.reduce((sum, target) => sum + (target.blockWeight ?? 1), 0);
    if (used + weight > s.blockCnt) {
      const row = get(enemy);
      row.capacity = { uid: ally.uid ?? null, id: ally.defId, tile: point(ally),
        time: this.time, used, cap: s.blockCnt, weight };
    }
    return result;
  };

  const record = battle._recordLeak;
  battle._recordLeak = function (enemy, timeout) {
    if (enemy.counted) {
      const row = get(enemy);
      const block = row.block && { ...row.block };
      if (block && block.end === undefined) {
        block.end = this.time;
        block.reason = enemy.blockedBy ? 'still-held' : 'release-unobserved';
      }
      leaked.push({ id: enemy.defId, start: [Math.round(enemy.spawnY), Math.round(enemy.spawnX)], end: point(enemy),
        fly: enemy.isFlying, time: this.time, timeout: !!timeout,
        hp: enemy.hp, maxHp: enemy.s.maxHp, hits: row.hits, damage: row.damage, block, capacity: row.capacity });
    }
    return record.call(this, enemy, timeout);
  };
  return leaked;
}
