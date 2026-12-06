/** Offer later interception points on ground routes for the engine's normal-round rehearsal. */
export function retreatPlans(bot, board, m, ps, pieces, baseline) {
  const model = bot.fieldModel(m, ps);
  const routes = model.routes.filter(({ fly }) => !fly).sort((a, b) => b.n - a.n);
  const deploy = ps.deployMap();
  const units = pieces.map((piece) => {
    const record = ps.gd.chess(piece.id);
    const tile = baseline.get(piece.uid);
    const dir = baseline.dirOf(piece.uid);
    const range = bot.rangeRec(ps, record);
    return { uid: piece.uid, tile, dir, placement: board.placeClass(ps, record),
      blocks: board.basePositionClass(record) === 'melee' && (record?.stats?.blockCnt ?? 1) > 0
        && record?.attackKind !== 'none' && deploy.get(tile) === 'melee',
      heal: record?.attackKind === 'heal', dps: bot.effDps(model, record), range,
      cover: tile && new Set(bot.rangeTiles(range, ...board.parseKey(tile), dir)) };
  });
  const at = new Map(units.map((unit) => [unit.tile, unit]));
  const options = [];
  for (const route of routes) {
    const from = route.tiles.findIndex((tile) => at.get(tile)?.blocks);
    if (from < 0) continue;
    const front = at.get(route.tiles[from]);
    for (let i = from + 2; i < route.tiles.length; i++) {
      const contact = route.tiles[i];
      const [cr, cc] = board.parseKey(contact);
      const [pr, pc] = board.parseKey(route.tiles[i - 1]);
      for (const [r, c] of [[cr, cc], [cr + 1, cc], [cr - 1, cc], [cr, cc + 1], [cr, cc - 1]]) {
        const to = board.tileKey(r, c);
        if (to === front.tile || deploy.get(to) !== 'melee' || !board.canPlace(deploy, front.placement, r, c)) continue;
        if (to !== contact && (route.tiles.includes(to) || at.has(to))) continue;
        const occupant = at.get(to);
        if (occupant && (occupant.blocks || !board.canPlace(deploy, occupant.placement, ...board.parseKey(front.tile)))) continue;
        const [rr, rc] = to === contact ? [pr, pc] : [cr, cc];
        const dir = rc > c ? 'RIGHT' : rc < c ? 'LEFT' : rr > r ? 'UP' : rr < r ? 'DOWN' : front.dir;
        if (to !== contact && !bot.rangeTiles(front.range, r, c, dir).includes(contact)) continue;
        const support = units.filter((unit) => unit !== front && unit !== occupant && unit.cover?.has(contact));
        const damage = support.reduce((total, unit) => total + unit.dps, 0);
        const heals = support.filter((unit) => unit.heal && unit.cover.has(to)).length;
        const score = route.n * (damage + 50 * heals) * (to === contact ? 1 : 0.75);
        options.push({ front, to, occupant, dir, depth: i - from, score });
      }
    }
  }
  const ordered = options.sort((a, b) => b.score - a.score || a.depth - b.depth);
  const first = ordered[0];
  if (!first) return [];
  const deeper = ordered.find((choice) => choice.to !== first.to && choice.depth > first.depth)
    ?? ordered.find((choice) => choice.front !== first.front || choice.to !== first.to);
  return [first, deeper].filter(Boolean).map(({ front, to, occupant, dir }) => {
    const plan = new bot.LayoutPlan(baseline);
    plan.dirs = new Map(baseline.dirs);
    plan.set(front.uid, to);
    plan.dirs.set(front.uid, dir);
    if (occupant) plan.set(occupant.uid, front.tile);
    return plan;
  });
}
