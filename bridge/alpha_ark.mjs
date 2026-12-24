// AlphaArk v0.3.2. Use the upstream tokenizer and candidate set on the live shadow seat.
import { fileURLToPath } from 'node:url';
import { existsSync } from 'node:fs';
import { resolve } from 'node:path';

// Equipping 投机骰子 forces an unsupported command draft. Skip acquisition too.
const isDice = item => item?.id?.startsWith('chess_item_5_06');

let model, modelPath;

async function load(E, path) {
  const bundled = new URL('../engines/alpha-ark/', import.meta.url);
  const base = existsSync(bundled) ? bundled : new URL('../.local/alpha-ark/', import.meta.url);
  const root = fileURLToPath(base);
  const REPO = E.enginePath;
  Object.assign(process.env, {
    SP_REPO: REPO, ECON_VERSION: 'act3autochess@V3_1_1', ECON_MODE: 'mode_single_20',
    SH_MAP_FEAT: '1', SH_ITEM_ROW: '1', ECON_MORPHFEAT: '1', ECON_NO_ITEM_SELL: '1',
    ECON_OFFER_WAIT: '1', ECON_OFFER_FEAT: '1', ECON_MERGE_FEAT: '1', ECON_ITEM_DESTROY: '0',
    ECON_DIY: '1', ECON_DIY_TIERS: '5', ECON_DIY_POOL: resolve(root, 'data/pool/diy_pool.json'),
    ECON_POTENTIAL: '1', ECON_CULTIVATE: '6=3,*=0',
  });
  const econ = new URL('training/econ/', base);
  const C = await import(new URL('full/cands.mjs', econ));
  const A = await import(new URL('full/attn/attn.mjs', econ));
  const { makeDiy } = await import(new URL('full/diy.mjs', econ));
  const { scoreLineup } = await import(new URL('score7.mjs', econ));
  const V = C.vocab(E.data);
  return { C, A, V, scoreLineup, net: A.loadAttn(path), tokenize: await A.makeTokenizer({ REPO, C, V }),
    diy: await makeDiy({ REPO, data: E.data }) };
}

function destination(ps, uid, tiles) {
  const piece = ps.find(uid).piece;
  for (const key of Object.keys(tiles)) {
    const [row, col] = key.split(',').map(Number);
    if (!ps.board.has(key) && ps._legal(piece, row, col)) return { area: 'board', row, col };
  }
}

export async function predict(E, { m, ps }, req) {
  if (modelPath !== req.path) {
    model = await load(E, req.path);
    modelPath = req.path;
  }
  const { C, A, V, net, tokenize, diy, scoreLineup } = model;
  const { phase, state, stats } = req;
  const { shop, deployTiles } = state.self;
  // Screen slots already include all discounts. Use the same final prices for
  // candidate generation and tokenization, without running onPrice a second time.
  const prices = new Map();
  ps.shop.slots.forEach((slot, i) => {
    const price = shop.slots?.[i]?.price;
    if (slot && Number.isInteger(price) && price >= 0) prices.set(slot, price);
  });
  const priceOf = ps.priceOf.bind(ps);
  ps.priceOf = slot => prices.get(slot) ?? priceOf(slot);
  if (Number.isFinite(shop.upgradePrice)) ps.shop.upgradePrice = shop.upgradePrice;
  if (Number.isFinite(shop.refreshPrice)) ps.shop.refreshPrice = shop.refreshPrice;
  if (phase === 'offer') {
    ps.offers = [{ slots: shop.rewardOffer.slots.map(s => s ?? { sold: true }) }];
  }
  if (phase === 'diy') ps.lp = m.gd.startLp(req.alphaBand ?? 'band_bonus');
  const ctx = C.context(m, ps);
  let candidates, score = null;
  if (phase === 'diy') {
    const off = new Set([...(m.disabledBonds || []), ...(m.staticInactiveBonds || [])]);
    candidates = diy.candidates(m, ps, V, { tier: 5, picks: [], usedOwned: new Set(), off,
      limits: m.gd.diyBringLimits || {} });
  } else if (phase === 'card') {
    const cards = state.match.sp.cards;
    const available = cards.flatMap((c, i) => c && !c.soldOut && !isDice(c) ? [i] : []);
    candidates = C.enumerate(m, ps, ctx, phase, { cards, available,
      killChance: card => m.wave ? E.bot.bountyKillChance(m, ps, card) : 0.5 });
  } else {
    const wave = m.wave || m.bossGroupOf?.(ps)?.wave;
    const enemies = (wave?.spawns || []).reduce((n, sp) => n + (sp.count || 1), 0);
    score = scoreLineup(ps.gd, ps, { round: m.round, enemies, bossId: m.bossId, breakdown: false });
    candidates = C.enumerate(m, ps, ctx, phase, {
      frozeThisPrep: req.frozen, fielded: new Set(req.fielded), benched: new Set(req.benched),
    }).filter(({ act }) => {
      switch (act.kind) {
        case 'link': case 'skipOffer': return false;
        case 'buy': {
          const slot = ps.shop.slots[act.idx];
          // The client checks capacity before merging the purchased copy.
          return prices.has(slot) && !isDice(slot) && ps.handSlot(slot.kind) >= 0;
        }
        case 'offer': return !isDice(ps.offers[0].slots[act.idx]);
        case 'level': return Number.isFinite(shop.upgradePrice);
        case 'equip': {
          const piece = ps.find(act.item).piece;
          if (isDice(piece)) return false;
          // A free recruit still needs a hand slot, even if it would merge.
          // The beacon removes its target first, but the pager leaves it in place.
          if (ps.handSlot('chess') >= 0) return true;
          const item = ps.gd.item(piece.id);
          switch (item.buffs?.[0]?.key) {
            case 'use_equip_spe_goods_first_bond': return false;
            case 'equip_tier_recr_gift': return ps.find(act.target)?.area === 'hand';
            default: return true;
          }
        }
        case 'sell': {
          const loc = ps.find(act.uid);
          return loc?.piece.kind === 'chess' && ['hand', 'board'].includes(loc.area);
        }
        case 'field':
          act.to = destination(ps, act.uid, deployTiles);
          return !!act.to;
        case 'bench':
          act.to = { area: 'hand', idx: C.freeHandIdx(ps) };
          return act.to.idx >= 0;
        default: return true;
      }
    });
  }
  if (!candidates.length) throw new Error('AlphaArk: no executable ' + phase + ' candidate');
  const { ti, tf, ptr } = tokenize(m, ps, ctx, stats, phase, score, candidates);
  const { logits, value } = A.forward(net, ti, tf, ptr, candidates);
  if (!Number.isFinite(value) || !logits.every(Number.isFinite)) throw new Error('AlphaArk: non-finite output');
  if (phase === 'diy') return { value };
  const max = Math.max(...logits);
  const probability = 1 / Array.from(logits).reduce((sum, x) => sum + Math.exp(x - max), 0);
  return { value, probability, action: candidates[logits.indexOf(max)].act, count: candidates.length };
}

// Translate the simulated seat into the upstream generator's raw feature schema.
export function placementState({ m, ps }, tiles) {
  const gd = ps.gd;
  const boss = [gd.bossRound, gd.hiddenRound].includes(m.round);
  const hidden = boss && m.round === gd.hiddenRound && m.round !== gd.bossRound;
  const wave = boss ? m.bossGroupOf(ps)?.wave : m.wave;
  const enemies = {};
  for (const spawn of wave?.spawns ?? []) {
    const key = spawn.key ?? spawn.enemyKey;
    if (key) enemies[key] = (enemies[key] ?? 0) + (spawn.count ?? 1);
  }
  const pieces = [];
  function add(p, at) {
    const item = { uid: p.uid, id: p.id, at, d: p.dir || 'RIGHT' };
    if (p.kind === 'chess') {
      Object.assign(item, { e: Number(gd.isGolden(p.id)), t: gd.tierOf(p.id), it: p.items.map(i => i.id) });
      const rec = gd.chess(p.id);
      if (rec.diyFor) item.rec = { bonds: rec.bonds, position: rec.position,
        canHitFly: rec.canHitFly, rangeGrid: rec.rangeGrid };
    } else item.kind = p.kind;
    pieces.push(item);
  }
  for (const [at, p] of ps.board) add(p, at);
  for (const p of ps.hand) if (p?.kind === 'chess') add(p, null);
  const bonds = {};
  for (const [id, b] of Object.entries(ps.bonds)) {
    if (b && (b.count || b.layers)) bonds[id] = [b.count, b.tier, b.layers || 0];
  }
  return {
    pieces, bonds, boss, hidden, round: m.round, stage: m.stageId, bossId: hidden ? m.hiddenBossId : m.bossId,
    band: ps.bandId, lp: ps.lp, lvl: ps.shop.level, cap: ps.deployCap, actLayers: ps.activatedLayers(),
    layers: ps.layers, P: null, deployMap: [...ps.deployMap()].filter(([key]) => Object.hasOwn(tiles, key)),
    wave: { id: wave?.templateId, enemies, routes: (wave?.routes ?? []).map(r => r &&
      ({ m: r.motion, s: r.start, e: r.end, c: r.checkpoints })) },
  };
}
