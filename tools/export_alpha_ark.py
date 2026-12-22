"""Build the two dynamic CPU graphs from verified AlphaArk v0.3.0 checkpoints."""
import argparse
import os
import sys
from pathlib import Path

import numpy as np
import onnx
import onnxruntime as ort
import torch


class PlacementStep(torch.nn.Module):
    """One autoregressive step. Keep the sampling loop outside the graph."""

    def __init__(self, generator, keys):
        super().__init__()
        self.generator = generator
        self.keys = keys

    def forward(self, cur_t, cur_d, geo, xmask, prio, *values):
        from model import masked_logsoftmax

        piece, position, legal, remaining = self.generator(dict(zip(self.keys, values)), cur_t, cur_d, geo)
        legal = (legal & xmask).flatten(2)
        selectable = remaining & legal.any(2)
        priority = selectable & prio
        # ORT CPU doesn't implement boolean Where.
        selectable = priority | (selectable & ~priority.any(1, keepdim=True))
        return (masked_logsoftmax(piece, selectable, 1),
                masked_logsoftmax(position.flatten(2), legal | ~selectable[:, :, None], 2), selectable)


def export(module, inputs, path):
    axes = {key: {0: "batch"} for key in inputs}
    if isinstance(module, PlacementStep):
        for key in ("geo", "xmask", "prio", "fsl", "fval", "fpcls"):
            axes[key][1] = "pieces"
        for key in ("geo", "xmask"):
            axes[key][2] = "tile_count"
        for key in ("tiles", "tcls"):
            axes[key][1] = "tile_count"
    module.eval()
    args = tuple(inputs.values())
    with torch.no_grad():
        expected = module(*args)
        torch.onnx.export(module, args, path, opset_version=18, dynamo=False,
                          input_names=list(inputs), dynamic_axes=axes)
    if isinstance(module, PlacementStep):
        # The legacy exporter captures the key/value sequence length of self-attention.
        # Infer that axis from the projected tensors, as already done for queries.
        model = onnx.load(path)
        length = 1 + inputs["sid"].shape[1] + inputs["tiles"].shape[1]
        for node in model.graph.node:
            if node.op_type == "Constant" and "/self_attn/" in node.name:
                tensor = node.attribute[0].t
                if np.array_equal(onnx.numpy_helper.to_array(tensor), [length]):
                    tensor.CopyFrom(onnx.numpy_helper.from_array(np.array([-1], np.int64)))
        onnx.checker.check_model(model)
        onnx.save(model, path)
    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    if isinstance(module, PlacementStep):
        # Exercise a second map width on every export, independent of the example used for tracing.
        for name in ("tiles", "tcls"):
            inputs[name] = inputs[name][:, :-2]
        for name in ("geo", "xmask"):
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
    import scorer_ref as sr

    torch.set_num_threads(2)
    torch.backends.mha.set_fastpath_enabled(False)
    generator, _ = online.load_gen(weights / "placement-v0.1.0.pt", "cpu")
    scorer = sr.load_scorer(weights / "placement-scorer-v0.1.0.pt", "cpu")
    batch, slots, pieces, tiles = 2, online.T, 3, 22
    ids = torch.zeros(batch, slots, dtype=torch.long)
    common = dict(sid=ids, sf=torch.zeros(batch, slots, sr.FS), gl=torch.zeros(batch, sr.FG),
                  ecnt=torch.zeros(batch, sr.FE), stage=ids[:, 0])
    mask = torch.ones_like(ids)
    fields = torch.arange(pieces).repeat(batch, 1)
    board = torch.arange(tiles).repeat(batch, 1)
    inputs = dict(**common, smask=mask, bossid=ids[:, 0], kind=ids, pcls=mask, fsl=fields,
                  fval=fields >= 0, fpcls=torch.ones_like(fields), tiles=board,
                  tcls=torch.ones_like(board), route=torch.zeros(batch, online.G + 1, 3, dtype=torch.float16))
    step = dict(cur_t=-mask, cur_d=ids, geo=torch.zeros(batch, pieces, tiles, 4, 7),
                xmask=torch.ones(batch, pieces, tiles, 4, dtype=torch.bool), prio=fields == 0)
    export(PlacementStep(generator, tuple(inputs)), {**step, **inputs}, weights / "placement.onnx")
    export(scorer, dict(sid=ids, sf=common['sf'], mask=mask.float(), gl=common['gl'],
                        ecnt=common['ecnt'], stage=common['stage'], boss=ids[:, 0], tile=ids, dirs=ids,
                        front=-mask, behind=-mask, geo=torch.zeros(batch, slots, 7)), weights / "scorer.onnx")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("weights", type=Path)
    parser.add_argument("engine", type=Path)
    options = parser.parse_args()
    convert(options.source, options.weights, options.engine)
