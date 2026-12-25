"""Trace AlphaArk's two networks into the weightless graphs of assets/alpha-ark.

Run it again only when upstream changes a network's structure; new weights of the same structure load into these graphs.

uv run --no-project --python 3.12 --with torch==2.9.1 --with onnx==1.19.1 --with onnxruntime \
    tools/export_alpha_ark.py <alpha-ark checkout> <weights>
"""
import argparse
import json
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import onnx
import onnxruntime as ort
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.adapters.alpha_assets import ALPHA_WEIGHT, PLACEMENT

OUTPUT = ROOT / "assets/alpha-ark"


class Decision(torch.nn.Module):
    """The logit of each candidate and the state's value, for one state."""

    def __init__(self, net):
        super().__init__()
        self.net = net

    def forward(self, ti, tf, ct, ca, cb, ci, cy, cd, ptr):
        # Training stored the features as float16.
        tf, cd = (x.to(torch.float16).float()[None] for x in (tf, cd))
        ti, ct, ca, cb, ci, cy, ptr = (x.long()[None] for x in (ti, ct, ca, cb, ci, cy, ptr))
        tokens, candidates = (torch.ones_like(x, dtype=torch.bool) for x in (ti[..., 0], ct))
        hidden, kinds = self.net.encode(ti, tf, tokens)
        logits = self.net.logits(hidden, tokens, ct, ca, cb, ci, cy, cd, ptr, candidates)
        return logits[0], self.net.value(hidden, kinds, tokens)[0]


class Placement(torch.nn.Module):
    """One step of the greedy layout: the score of every piece, tile and facing [pieces, tiles * 4], -inf where it may not go."""

    def __init__(self, generator):
        super().__init__()
        self.generator = generator

    def forward(self, cur_t, cur_d, sid, sf, smask, kind, pcls, gl, ecnt, stage, bossid, terrain, route, tiles, tcls,
                fsl, geo, lpv, lpk, xmask, prio):
        import model

        layer = layer_potential(cur_t, cur_d, tiles, fsl, lpv, lpk)
        batch = dict(sid=sid, sf=sf, smask=smask, kind=kind, pcls=pcls, gl=gl, ecnt=ecnt, stage=stage, bossid=bossid,
                     route=route, tiles=tiles, tcls=tcls, fsl=fsl, fval=fsl >= 0, fpcls=pcls[fsl], lpv=lpv, lpk=lpk)
        batch = {key: value[None] for key, value in batch.items()}
        self.generator.ter_tab = terrain.expand(16, -1)  # Core looks up the stage.
        with patch.object(model.LF, "lp_step", lambda *_: layer):
            piece, place, legal, remaining = self.generator(batch, cur_t[None], cur_d[None], geo[None])
        # policy.step_dists: owners of standing summons go first, each step normalised over what may be chosen.
        legal = (legal[0] & (xmask > 0)).flatten(1)
        ready = remaining[0] & legal.any(1)
        first = ready & (prio > 0)
        ready = first | (ready & ~first.any())
        legal = legal & ready[:, None]
        piece = torch.log_softmax(piece[0].masked_fill(~ready, -1e9), 0)
        place = torch.log_softmax(place[0].flatten(1).masked_fill(~legal, -1e9), 1)
        return (piece[:, None] + place).masked_fill(~legal, -torch.inf)


def layer_potential(cur_t, cur_d, tiles, fsl, values, kinds):
    """lpfeat.lp_step for one state, without its loop over the pieces, which tracing would freeze.

    A holder reaches the piece in front (kind 1), behind (2) or all around (3); values[h, p] is what p gains from h.
    """
    from model import NC, DVEC

    row, col = tiles // NC, tiles % NC
    down, right = row[None] - row[:, None], col[None] - col[:, None]  # From a tile (rows) to another (columns).
    ahead = (down[:, None] == DVEC[:, 0, None]) & (right[:, None] == DVEC[:, 1, None])
    behind = (down[:, None] == -DVEC[:, 0, None]) & (right[:, None] == -DVEC[:, 1, None])
    around = (torch.maximum(down.abs(), right.abs()) == 1)[:, None].expand_as(ahead)
    reach = torch.stack([torch.zeros_like(ahead), ahead, behind, around])[kinds].float()  # piece, tile, facing, tile
    placed = cur_t[fsl] >= 0
    at, facing = cur_t[fsl].clamp(min=0), cur_d[fsl].clamp(min=0)
    piece = torch.cumsum(torch.ones_like(fsl), 0) - 1
    standing = ((at[:, None] == torch.cumsum(torch.ones_like(tiles), 0) - 1) & placed[:, None]).float()
    hold = (reach * (values @ standing)[:, None, None]).sum(-1)
    gain = values.T @ (reach[piece, at, facing] * placed[:, None])
    here = torch.stack([hold[piece, at, facing], gain[piece, at]], 1) * placed[:, None]
    best = torch.stack([values.amax(1), values.amax(0)], 1).clamp(min=0)
    slots = torch.zeros(cur_t.shape[0], 4).index_copy(0, fsl, torch.cat([best, here], 1))
    return torch.stack([hold, gain[..., None].expand_as(hold)], -1)[None], slots[None]


def save(module, sample, sizes, axes, outputs, path, tensors, config, length):
    """Export `module` with its parameters left out: `tensors` {name: shape} must be supplied when the graph is loaded.
    `sample(*sizes)` makes the traced inputs; the graph is then compared with the module at other sizes.
    `length` is the number of keys the attention layers were traced with, a size nothing else in the network has."""
    inputs = sample(*sizes)
    module.eval()
    with torch.no_grad():
        for parameter in module.parameters():
            parameter.normal_()  # The exporter merges tensors of equal values.
        torch.onnx.export(module, tuple(inputs.values()), str(path), opset_version=18, dynamo=False, do_constant_folding=False,
                          input_names=list(inputs), output_names=outputs, dynamic_axes=axes)
    model = onnx.load(path)
    for tensor in model.graph.initializer:
        name = tensor.name.split(".", 1)[1]
        if tuple(tensor.dims) != tuple(tensors[name]):
            raise ValueError(f"{name}: {tensor.dims} in the graph, {tensors[name]} in the weights")
        for node in model.graph.node:
            node.input[:] = [name if x == tensor.name else x for x in node.input]
        kept = onnx.TensorProto(name=name, dims=tensor.dims, data_type=tensor.data_type, data_location=onnx.TensorProto.EXTERNAL)
        kept.external_data.add(key="location", value="weights")
        tensor.CopyFrom(kept)
    for node in model.graph.node:
        node.doc_string = ""
        # The exporter freezes the number of keys in attention's reshapes.
        if node.op_type == "Constant" and "attn/" in node.name:
            value = onnx.numpy_helper.to_array(node.attribute[0].t)
            if value.size == 1 and value == length:
                node.attribute[0].t.CopyFrom(onnx.numpy_helper.from_array(np.full_like(value, -1)))
    path.write_bytes(model.SerializeToString())
    # The weights a graph takes and the structure they must have, readable before a session exists.
    names = [tensor.name for tensor in model.graph.initializer]
    weights = {name.split(".", 1)[1]: value.detach().numpy() for name, value in module.named_parameters()}
    options = ort.SessionOptions()
    options.add_external_initializers(names, [ort.OrtValue.ortvalue_from_numpy(weights[name]) for name in names])
    session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
    for other in (sizes, [size + 3 for size in sizes], [size - 2 for size in sizes]):
        inputs = sample(*other)
        with torch.no_grad():
            expected = module(*inputs.values())
        actual = session.run(None, {key: value.numpy() for key, value in inputs.items()})
        for result, reference in zip(actual, expected if isinstance(expected, tuple) else (expected,), strict=True):
            np.testing.assert_allclose(result, reference.numpy(), rtol=1e-3, atol=1e-3)
    path.with_suffix(".json").write_text(json.dumps({"config": config, "tensors": names}) + "\n", encoding="utf-8")
    print(path, path.stat().st_size, "bytes;", len(model.graph.initializer), "tensors")


def decision(source, weights):
    sys.path.insert(0, str(source / "training/econ/full/attn"))
    from model import AttnNet, TF, TI

    spec = json.loads(weights.with_name(weights.name + ".json").read_bytes())
    net = AttnNet(**{key: spec[key] for key in ("d", "layers", "heads", "ffn", "dyn")})
    if net.off.tolist() != spec["off"]:
        raise ValueError("The network's input vocabulary differs from the weights'")

    def sample(tokens, candidates):
        index = torch.arange(candidates) % 5
        return dict(ti=torch.randint(0, 5, (tokens, TI)), tf=torch.randn(tokens, TF),
                    **{key: index for key in ("ct", "ca", "cb", "ci", "cy")},
                    cd=torch.randn(candidates, spec["dyn"]), ptr=torch.randint(-1, tokens, (candidates, 2)))

    axes = {key: {0: "tokens" if key in ("ti", "tf") else "candidates"} for key in sample(1, 1)} | {"logits": {0: "candidates"}}
    config = {key: value for key, value in spec.items() if key != "tensors"}
    save(Decision(net), sample, (37, 5), axes, ["logits", "value"], OUTPUT / "decision.onnx", dict(spec["tensors"]), config, 37)


def placement(source, weights):
    sys.path.insert(0, str(source / "training/train/gen"))
    sys.modules.pop("model", None)
    import model

    with weights.open("rb") as file:
        size = int.from_bytes(file.read(16)[8:], "little")
        header = json.loads(file.read(size))
    cfg = header["cfg"]
    with patch.object(model, "terrain_table", lambda: np.zeros((16, model.G + 1), np.int64)):
        generator = model.Generator(**cfg)
    slots = 24

    def sample(pieces, tiles):
        index, order, board = torch.zeros(slots, dtype=torch.int64), torch.arange(pieces), torch.arange(tiles)
        standing = index - 1
        standing[1] = tiles - 1
        return dict(
            cur_t=standing, cur_d=index, sid=index, sf=torch.randn(slots, cfg["FS"]), smask=index + 1, kind=index + 2,
            pcls=index + 1, gl=torch.randn(cfg["FG"]), ecnt=torch.randn(cfg["FE"]), stage=index[0], bossid=index[0],
            terrain=torch.arange(model.G + 1) % cfg["terrain"], route=torch.rand(model.G + 1, 3), tiles=board * 2,
            tcls=board * 0 + 1, fsl=order, geo=torch.randn(pieces, tiles, 4, model.GEO), lpv=torch.rand(pieces, pieces),
            lpk=order % 4, xmask=(torch.rand(pieces, tiles, 4) > 0.2).long(), prio=order * 0)

    axes = {key: {0: "pieces"} for key in ("fsl", "lpk", "prio")} | {key: {0: "tiles"} for key in ("tiles", "tcls")}
    axes |= {key: {0: "pieces", 1: "tiles"} for key in ("geo", "xmask")} | {"lpv": {0: "pieces", 1: "pieces"}, "scores": {0: "pieces", 1: "places"}}
    save(Placement(generator), sample, (5, 22), axes, ["scores"], OUTPUT / "placement.onnx",
         {name: shape for name, shape, _ in header["tensors"]}, cfg, 1 + slots + 22)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path)
    parser.add_argument("weights", type=Path)
    options = parser.parse_args()
    OUTPUT.mkdir(exist_ok=True)
    torch.backends.mha.set_fastpath_enabled(False)
    decision(options.source, options.weights / ALPHA_WEIGHT)
    placement(options.source, options.weights / PLACEMENT)
