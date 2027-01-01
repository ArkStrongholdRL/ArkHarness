"""Run weightless ONNX graphs with a policy's own verified tensors."""
import hashlib
import json
import math

import numpy as np
import onnxruntime as ort

from ..core.errors import Stop
from ..paths import ASSETS


def read_weight(path, digest):
    data = path.read_bytes() if path.is_file() else b""
    if hashlib.sha256(data).hexdigest() != digest:
        raise Stop(f"Missing or invalid model file: {path}")
    return data


class Net:
    def __init__(self, graph, config, tensors, data):
        """`tensors` lists (name, shape, first value) in `data`, the weights as little-endian float32."""
        path = ASSETS / "alpha-ark" / graph
        if not path.is_file():
            raise Stop(f"缺少模型计算图 {path}。源码版请运行 uv run tools/setup_workspace.py，发行版请重新解压。")
        expected = json.loads(path.with_suffix(".json").read_bytes())
        if expected["config"] != config:
            raise Stop(f"The weights do not fit {graph}. Export it again with tools/export_alpha_ark.py")
        values = np.frombuffer(data, "<f4").copy()  # A .genrs header leaves its weights unaligned.
        # onnxruntime reads these arrays in place, so they stay referenced for as long as the session.
        self.weights = {name: ort.OrtValue.ortvalue_from_numpy(values[start:start + math.prod(shape)].reshape(shape))
                        for name, shape, start in tensors if name in expected["tensors"]}
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1  # Networks this small lose more to handing out work than they gain.
        options.add_external_initializers(list(self.weights), list(self.weights.values()))
        self.session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])

    def __call__(self, inputs):
        return self.session.run(None, inputs)


def tensor_offsets(shapes):
    """Float offsets in the packed economic and optional command networks."""
    start = 0
    for name, shape in shapes:
        yield name, shape, start
        start += math.prod(shape)


class DecisionNet(Net):
    def __init__(self, data, spec):
        """`data` and `spec`: an econ-* file and its .json."""
        config = json.loads(spec)
        tensors = tensor_offsets(config.pop("tensors"))
        super().__init__("decision.onnx", config, tensors, data)
        self.columns = len(config["off"][0])

    def choose(self, inputs):
        """(the best candidate, its probability, the state's value)."""
        logits, value = self({**inputs, "ti": inputs["ti"][:, :self.columns]})
        if not (np.isfinite(logits).all() and np.isfinite(value)):
            raise RuntimeError("The decision network's output is not finite")
        best = int(logits.argmax())
        return best, float(1 / np.exp(logits.astype(np.float64) - logits[best]).sum()), float(value)
