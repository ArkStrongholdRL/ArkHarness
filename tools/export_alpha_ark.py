"""Trace AlphaArk's economy network into the weightless graph of assets/alpha-ark.

Run it again only when upstream changes a network's structure; new weights of the same structure load into this graph.

uv run --no-project --python 3.12 --with torch==2.9.1 --with onnx==1.19.1 --with onnxruntime \
    tools/export_alpha_ark.py <alpha-ark checkout> <weights>
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import onnx
import onnxruntime as ort
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.adapters.alpha_ark.assets import ALPHA_WEIGHT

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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path)
    parser.add_argument("weights", type=Path)
    options = parser.parse_args()
    OUTPUT.mkdir(exist_ok=True)
    torch.backends.mha.set_fastpath_enabled(False)
    decision(options.source, options.weights / ALPHA_WEIGHT)
