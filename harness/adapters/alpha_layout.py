"""AlphaArk CPU placement worker. NumPy port of upstream model.geometry, policy.decode and scorer_ref.rate."""
import json
import sys
from pathlib import Path

import numpy as np
import onnxruntime as ort


def geometry(f, route):
    """Seven generator features for each operator, tile and facing, including custom ranges."""
    grids = [None] * (len(online.CHESS_IDS) + 1 + len(online.EXTRA_RG))
    grids[0] = [[0, 0]]
    for key, index in online.RGI.items():
        grids[index] = C.range_offsets(key)
    for offsets, index in online.EXTRA_RG.items():
        grids[index] = offsets
    tiles = f["tiles"]
    row, col = np.divmod(tiles[:, None, None], C.NC)
    geo = np.empty((len(f["fsl"]), len(tiles), 4, 7), np.float32)
    for values, slot in zip(geo, f["fsl"]):
        offsets = grids[f["rg"][slot]]
        dr, dc = np.asarray(offsets, np.int64).T
        r = row + np.stack((dc, dr, -dc, -dr))
        c = col + np.stack((-dr, dc, dr, -dc))
        valid = (r >= 0) & (r < C.NR) & (c >= 0) & (c < C.NC)
        cells = route[np.where(valid, r * C.NC + c, C.G)].astype(np.float32)
        ground, progress, air = np.moveaxis(cells, -1, 0)
        values[..., 0] = (ground > 0).sum(-1) / 8
        values[..., 1] = ground.sum(-1) / 16
        values[..., 2] = progress.max(-1)
        values[..., 3] = (air > 0).sum(-1) / 8
        values[..., 4] = route[tiles, 0, None] > 0
        values[..., 5] = route[tiles, 1, None]
        values[..., 6] = len(offsets) / 20
    return geo


def inputs(f):
    slots = f["fsl"]
    data = {key: f[key] for key in ("sid", "sf", "smask", "gl", "ecnt", "stage", "bossid", "kind",
                                    "pcls", "fsl", "tiles", "tcls", "prio")}
    route = np.pad(f["route"], ((0, 1), (0, 0))).astype(np.float16)
    xmask = f["xm"] if f["xm"] is not None else np.ones((len(slots), len(f["tiles"]), 4), bool)
    tiles = np.where(f["kind"] == C.K_TOKEN, f["tok"], -1)
    dirs = np.where(f["kind"] == C.K_TOKEN, f["tokd"], 0)
    pinned = slots[f["pinned"]]
    tiles[pinned], dirs[pinned] = f["ys"][pinned], f["ds"][pinned]
    return dict(**data, cur_t=tiles, cur_d=dirs, fval=slots < C.T, fpcls=f["pcls"][slots],
                route=route, geo=geometry(f, route), xmask=xmask)


def batch(data, count):
    return {name: np.repeat(np.asarray(value)[None], count, 0) for name, value in data.items()}


def sample(log_probs, rng):
    cdf = np.exp(log_probs.astype(np.float64)).cumsum(1)
    return (cdf <= rng.random((len(cdf), 1)) * cdf[:, -1:]).sum(1)


def decode(session, data, count, rng=None):
    feed = batch(data, count)
    for _ in data["fsl"]:
        piece, place, selectable = session.run(None, feed)
        rows = np.flatnonzero(selectable.any(1))
        if not rows.size:
            break
        if rng is None:
            joint = piece[rows, :, None] + place[rows]
            index = np.where(selectable[rows, :, None], joint, -np.inf).reshape(len(rows), -1).argmax(1)
            selected, target = divmod(index, place.shape[-1])
        else:
            selected = sample(piece[rows], rng)
            target = sample(place[rows, selected], rng)
        slots = data["fsl"][selected]
        feed["cur_t"][rows, slots], feed["cur_d"][rows, slots] = divmod(target, 4)
    return zip(feed["cur_t"], feed["cur_d"])


def rate(session, state, plans):
    st = C.Fe.encode_state(state)
    feed = batch(dict(sid=st["sid"].astype(np.int64), sf=st["sf"], mask=st["smask"], gl=st["gl"],
                      ecnt=np.log1p(st["ecnt"]), stage=int(st["stage"]), boss=int(st["boss_id"])), len(plans))
    encoded = [C.Fe.encode_cand(st, plan) for plan in plans]
    for key, values in zip(("tile", "dirs", "front", "behind", "geo"), zip(*encoded)):
        feed[key] = np.asarray(values, np.float32 if key == "geo" else np.int64)
    feed["tile"] %= C.G + 1
    normal, _ = session.run(None, feed)
    active = C._active(state)
    pos = np.array([C.prep_positional(state, plan, active) for plan in plans], np.float32)
    return -10 * normal[:, 0] + C.LAM * (20 * normal[:, 1] + 10 * normal[:, 2] + pos)


def generate(state, generator, scorer):
    f, reason = online.feats(state)
    if f is None:
        raise ValueError(reason)
    data = inputs(f)
    candidates = [[[p["uid"], p["at"], p["d"]] for p in state["pieces"] if p["at"]]]
    for count, rng in [(1, None), (16, np.random.default_rng(state["round"]))]:
        for tiles, dirs in decode(generator, data, count, rng):
            plan = online.plan_of(state, f["kind"], f["tiles"], tiles, dirs)
            if plan and not online.plan_legal(state, plan) and plan not in candidates:
                candidates.append(plan)
        if state["boss"]:
            return dict(plan=candidates[-1], candidates=len(candidates))
    scores = rate(scorer, state, candidates)
    best = int(scores.argmax())
    return dict(plan=candidates[best], candidates=len(candidates), score=float(scores[best]))


def main():
    global online, C
    source, weights = map(Path, sys.argv[1:])
    sys.path.insert(0, str(source / "training/train/gen"))
    import online_numpy as online
    C = online.C
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    sessions = [ort.InferenceSession(str(weights / name), options, providers=["CPUExecutionProvider"])
                for name in ("placement.onnx", "scorer.onnx")]
    for line in sys.stdin:
        try:
            result = generate(json.loads(line), *sessions)
            print(json.dumps(result, allow_nan=False), flush=True)
        except Exception as error:
            print(json.dumps({"error": repr(error)}), flush=True)


if __name__ == "__main__":
    main()
