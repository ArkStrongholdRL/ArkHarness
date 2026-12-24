"""AlphaArk CPU placement worker. NumPy port of upstream model.geometry, greedy policy.decode."""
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


def generate(state, generator):
    f, reason = online.feats(state)
    if f is None:
        raise ValueError(reason)
    feed = {key: np.asarray(value)[None] for key, value in inputs(f).items()}
    tiles, dirs = feed["cur_t"], feed["cur_d"]
    # Use the same per-step layer potentials as the upstream Torch generator.
    lf = online.LF
    for _ in f["fsl"]:
        feed["layer_grid"], feed["layer_slots"] = lf.lp_step(
            lf.NX, f["lpv"][None], f["lpk"][None], feed["fsl"], feed["fval"],
            feed["tiles"], tiles, dirs, *lf.slot_lut_np(feed["tiles"], tiles))
        piece, place, selectable = generator.run(None, feed)
        if not selectable.any():
            break
        joint = np.where(selectable[:, :, None], piece[:, :, None] + place, -np.inf)
        selected, target = divmod(joint.argmax(), place.shape[-1])
        slot = f["fsl"][selected]
        tiles[0, slot], dirs[0, slot] = divmod(target, 4)

    start = [[p["uid"], p["at"], p["d"]] for p in state["pieces"] if p["at"]]
    plan = online.plan_of(state, f["kind"], f["tiles"], tiles[0], dirs[0])
    if not plan or online.plan_legal(state, plan):
        return dict(plan=start, candidates=1)
    return dict(plan=plan, candidates=1 + (plan != start))


def main():
    global online, C
    source, weights = map(Path, sys.argv[1:])
    sys.path.insert(0, str(source / "training/train/gen"))
    import online_numpy as online
    C = online.C
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    generator = ort.InferenceSession(str(weights / "placement.onnx"), options, providers=["CPUExecutionProvider"])
    online.LPTAB = json.loads(generator.get_modelmeta().custom_metadata_map["lptab"])
    for line in sys.stdin:
        try:
            result = generate(json.loads(line), generator)
            print(json.dumps(result, allow_nan=False), flush=True)
        except Exception as error:
            print(json.dumps({"error": repr(error)}), flush=True)


if __name__ == "__main__":
    main()
