"""Export AlphaArk v0.4.0's economy network with its weights inside. Teammates and the prep end's own inputs stay out.

uv run --no-project --python 3.12 --with torch==2.9.1 --with onnx==1.19.1 --with onnxruntime \
    tools/export_alpha_v040.py <alpha-ark v0.4.0 checkout> <econ-v0.4.0> <output.onnx>
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import onnx
import onnxruntime as ort
import torch

LENGTH = 37  # Traced number of tokens, a size nothing else in the network has.


class Decision(torch.nn.Module):
    """The logit of each candidate and the state's value, for one state."""

    def __init__(self, net):
        super().__init__()
        self.net = net

    def forward(self, ti, tf, tp, ct, ca, cb, ci, cy, cd, ptr):
        # Training stored the features as float16.
        tf, tp, cd = (x.to(torch.float16).float()[None] for x in (tf, tp, cd))
        ti, ct, ca, cb, ci, cy, ptr = (x.long()[None] for x in (ti, ct, ca, cb, ci, cy, ptr))
        tokens, candidates = (torch.ones_like(x, dtype=torch.bool) for x in (ti[..., 0], ct))
        hidden, kinds = self.net.encode(ti, tf, tokens, tp=tp)
        logits = self.net.logits(hidden, tokens, ct, ca, cb, ci, cy, cd, ptr, candidates)
        return logits[0], self.net.value(hidden, kinds, tokens)[0]


def network(source, weights):
    sys.path.insert(0, str(source / "training/econ/full/attn"))
    from model import AttnNet

    spec = json.loads(weights.with_name(weights.name + ".json").read_bytes())
    net = AttnNet(**{key: spec[key] for key in ("d", "layers", "heads", "ffn", "dyn")},
                  team="team" in spec, pool=bool(spec["pool"]), lay=bool(spec["lay"]), swap=bool(spec["swap"]))
    if net.off.tolist() != spec["off"]:
        raise ValueError("The network's input vocabulary differs from the weights'")
    data, state, start = np.fromfile(weights, "<f4"), {}, 0
    for name, shape in spec["tensors"]:
        size = int(np.prod(shape))
        state[name] = torch.from_numpy(data[start:start + size].reshape(shape).copy())
        start += size
    if start != len(data):
        raise ValueError("The weights do not fit their description")
    net.load_state_dict(state)
    return Decision(net.eval()), spec["dyn"]


def sample(tokens, candidates, dyn):
    index = torch.arange(candidates) % 5
    return dict(ti=torch.randint(0, 5, (tokens, 12)), tf=torch.randn(tokens, 32), tp=torch.rand(tokens),
                **{key: index for key in ("ct", "ca", "cb", "ci", "cy")},
                cd=torch.randn(candidates, dyn), ptr=torch.randint(-1, tokens, (candidates, 2)))


def export(source, weights, output):
    torch.backends.mha.set_fastpath_enabled(False)
    module, dyn = network(source, weights)
    inputs = sample(LENGTH, 5, dyn)
    axes = {key: {0: "tokens" if key in ("ti", "tf", "tp") else "candidates"} for key in inputs} | {"logits": {0: "candidates"}}
    with torch.no_grad():
        torch.onnx.export(module, tuple(inputs.values()), str(output), opset_version=18, dynamo=False,
                          do_constant_folding=False, input_names=list(inputs), output_names=["logits", "value"],
                          dynamic_axes=axes)
    model = onnx.load(output)
    for node in model.graph.node:
        node.doc_string = ""
        # The exporter freezes the number of keys in attention's reshapes.
        if node.op_type == "Constant" and "attn/" in node.name:
            value = onnx.numpy_helper.to_array(node.attribute[0].t)
            if value.size == 1 and value == LENGTH:
                node.attribute[0].t.CopyFrom(onnx.numpy_helper.from_array(np.full_like(value, -1)))
    model.metadata_props.add(key="source", value="https://github.com/Archettto/alpha-ark/releases/tag/v0.4.0")
    model.metadata_props.add(key="license", value="CC BY-NC 4.0")
    output.write_bytes(model.SerializeToString())
    session = ort.InferenceSession(str(output), providers=["CPUExecutionProvider"])
    for size in ((LENGTH, 5), (LENGTH + 30, 41), (LENGTH - 9, 1)):
        inputs = sample(*size, dyn)
        with torch.no_grad():
            expected = module(*inputs.values())
        for result, reference in zip(session.run(None, {k: v.numpy() for k, v in inputs.items()}), expected, strict=True):
            np.testing.assert_allclose(result, reference.numpy(), rtol=1e-3, atol=1e-3)
    print(output, output.stat().st_size, "bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("source", "weights", "output"):
        parser.add_argument(name, type=Path)
    options = parser.parse_args()
    export(options.source.resolve(), options.weights.resolve(), options.output)
