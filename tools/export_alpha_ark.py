"""Build the dynamic CPU graph from the verified AlphaArk placement checkpoint."""
import argparse
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import onnx
import onnxruntime as ort
import torch


class PlacementStep(torch.nn.Module):
    """One autoregressive step. Keep greedy decoding outside the graph."""

    def __init__(self, generator, keys):
        super().__init__()
        self.generator = generator
        self.keys = keys

    def forward(self, cur_t, cur_d, geo, xmask, prio, layer_grid, layer_slots, *values):
        from model import LF, masked_logsoftmax

        # lp_step loops over the piece count, which tracing would freeze. The worker
        # runs the same upstream function with its NumPy backend before each step.
        batch = dict(zip(self.keys, values), lpv=layer_grid, lpk=layer_slots)
        with patch.object(LF, "lp_step", lambda *args: (layer_grid, layer_slots)):
            piece, position, legal, remaining = self.generator(batch, cur_t, cur_d, geo)
        legal = (legal & xmask).flatten(2)
        selectable = remaining & legal.any(2)
        priority = selectable & prio
        # ORT CPU doesn't implement boolean Where.
        selectable = priority | (selectable & ~priority.any(1, keepdim=True))
        return (masked_logsoftmax(piece, selectable, 1),
                masked_logsoftmax(position.flatten(2), legal | ~selectable[:, :, None], 2), selectable)


def export(module, inputs, path, layer_table):
    axes = {key: {0: "batch"} for key in inputs}
    for key in ("geo", "layer_grid", "xmask", "prio", "fsl", "fval", "fpcls"):
        axes[key][1] = "pieces"
    for key in ("geo", "layer_grid", "xmask"):
        axes[key][2] = "tile_count"
    for key in ("tiles", "tcls"):
        axes[key][1] = "tile_count"
    module.eval()
    args = tuple(inputs.values())
    with torch.no_grad():
        torch.onnx.export(module, args, path, opset_version=18, dynamo=False,
                          input_names=list(inputs), dynamic_axes=axes)
    # The legacy exporter captures the key/value sequence length of self-attention.
    # Infer that axis from the projected tensors, as already done for queries.
    model = onnx.load(path)
    length = 1 + inputs["sid"].shape[1] + inputs["tiles"].shape[1]
    for node in model.graph.node:
        if node.op_type == "Constant" and "/self_attn/" in node.name:
            tensor = node.attribute[0].t
            if np.array_equal(onnx.numpy_helper.to_array(tensor), [length]):
                tensor.CopyFrom(onnx.numpy_helper.from_array(np.array([-1], np.int64)))
    model.metadata_props.add(key="lptab", value=json.dumps(layer_table, sort_keys=True, separators=(",", ":")))
    onnx.checker.check_model(model)
    onnx.save(model, path)
    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    # Exercise both dynamic axes with nonzero layer features after tracing.
    for name in ("geo", "layer_grid", "xmask", "prio", "fsl", "fval", "fpcls"):
        inputs[name] = inputs[name][:, :-1]
    inputs["layer_grid"].fill_(0.5)
    inputs["layer_slots"].fill_(0.25)
    for name in ("tiles", "tcls"):
        inputs[name] = inputs[name][:, :-2]
    for name in ("geo", "layer_grid", "xmask"):
        inputs[name] = inputs[name][:, :, :-2]
    with torch.no_grad():
        expected = module(*inputs.values())
    actual = session.run(None, {key: value.numpy() for key, value in inputs.items()})
    for result, reference in zip(actual, expected, strict=True):
        np.testing.assert_allclose(result, reference.numpy(), rtol=2e-5, atol=3e-5)


def convert(source, weights, engine):
    os.environ.update(SP_REPO=str(engine.resolve()), ECON_VERSION="act3autochess@V3_1_1",
                      TORCH_FORCE_WEIGHTS_ONLY_LOAD="1", SH_TABLES=str(source / "engine/tables_v3_1_1.json"))
    sys.path.insert(0, str(source / "training/train/gen"))
    import online

    torch.set_num_threads(2)
    torch.backends.mha.set_fastpath_enabled(False)
    generator, checkpoint = online.load_gen(weights / "placement-v0.2.0.pt", "cpu")
    cfg = checkpoint["cfg"]
    batch, slots, pieces, tiles = 2, online.T, 3, 22
    ids = torch.zeros(batch, slots, dtype=torch.long)
    common = dict(sid=ids, sf=torch.zeros(batch, slots, cfg["FS"]), gl=torch.zeros(batch, cfg["FG"]),
                  ecnt=torch.zeros(batch, cfg["FE"]), stage=ids[:, 0])
    mask = torch.ones_like(ids)
    fields = torch.arange(pieces).repeat(batch, 1)
    board = torch.arange(tiles).repeat(batch, 1)
    inputs = dict(**common, smask=mask, bossid=ids[:, 0], kind=ids, pcls=mask, fsl=fields,
                  fval=fields >= 0, fpcls=torch.ones_like(fields), tiles=board,
                  tcls=torch.ones_like(board), route=torch.zeros(batch, online.G + 1, 3, dtype=torch.float16))
    step = dict(cur_t=-mask, cur_d=ids, geo=torch.zeros(batch, pieces, tiles, 4, 7),
                xmask=torch.ones(batch, pieces, tiles, 4, dtype=torch.bool), prio=fields == 0)
    step.update(layer_grid=torch.zeros(batch, pieces, tiles, 4, 2), layer_slots=torch.zeros(batch, slots, 4))
    export(PlacementStep(generator, tuple(inputs)), {**step, **inputs}, weights / "placement.onnx",
           checkpoint["lptab"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("weights", type=Path)
    parser.add_argument("engine", type=Path)
    options = parser.parse_args()
    convert(options.source, options.weights, options.engine)
