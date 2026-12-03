const DIRECTIONS = { UP: [1, 0], RIGHT: [0, 1], DOWN: [-1, 0], LEFT: [0, -1] };

export function cannonBlastTiles(m, board) {
  const tiles = new Set();
  for (const device of m.stage?.devices || []) {
    const offset = DIRECTIONS[device.dir];
    if (device.key !== 'trap_196_cnnon' || device.active === false || !offset || !device.cannon?.distance) continue;
    const [row, col] = device.pos.map((value, axis) => value + offset[axis] * device.cannon.distance);
    if (!board.inField(row, col)) continue;
    for (let dr = -1; dr <= 1; dr++) for (let dc = -1; dc <= 1; dc++) tiles.add(board.tileKey(row + dr, col + dc));
  }
  return tiles;
}

export function cannonCoverPlan(bot, board, m, ps, lineup, baseline, blast) {
  const model = bot.fieldModel(m, ps);
  const deploy = ps.deployMap();
  const plan = new bot.LayoutPlan(baseline);
  plan.dirs = new Map(baseline.dirs);
  const occupied = new Set(plan.values());
  let moved = false;
  for (const piece of lineup) {
    const origin = plan.get(piece.uid);
    const record = ps.gd.chess(piece.id);
    if (!blast.has(origin) || board.basePositionClass(record) !== 'ranged') continue;
    const [fromRow, fromCol] = board.parseKey(origin);
    const range = bot.rangeRec(ps, record);
    const heals = record.attackKind === 'heal' || record.dmgType === 'heal';
    let best;
    for (const [row, col] of board.legalTiles(deploy, board.placeClass(ps, record))) {
      const tile = board.tileKey(row, col);
      if (occupied.has(tile) || blast.has(tile)) continue;
      for (const dir of bot.PLAN_DIRS) {
        const covered = new Set(bot.rangeTiles(range, row, col, dir));
        const coverage = heals ? [...occupied].filter((key) => key !== origin && covered.has(key)).length
          : model.routes.reduce((total, route) => total + route.n * route.tiles.filter((key) => covered.has(key)).length, 0);
        const distance = Math.abs(row - fromRow) + Math.abs(col - fromCol);
        if (coverage > 0 && (!best || coverage > best.coverage || (coverage === best.coverage && distance < best.distance))) {
          best = { tile, dir, coverage, distance };
        }
      }
    }
    if (!best) continue;
    occupied.delete(origin);
    occupied.add(best.tile);
    plan.set(piece.uid, best.tile);
    plan.dirs.set(piece.uid, best.dir);
    moved = true;
  }
  return moved ? plan : null;
}
