"""Export the Lifted checkpoint to ONNX so the shipped runtime does not need torch.

Writes <name>.onnx and <name>.spec.json next to the checkpoint. The spec JSON carries the checkpoint's `spec` and the
checkpoint SHA-256, which the runtime loader verifies instead of unpickling the .pt file.

Run with the development environment (torch installed):
    .venv\\Scripts\\python.exe tools/export_onnx.py models/lifted/lifted.pt --engine ../ArkHarness-engine/newsim-lifted
"""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
OPSET = 17
ROWS = 512


def engine_module(engine):
    path = engine / "tools/rl/py/model.py"
    spec = importlib.util.spec_from_file_location("engine_policy_model", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sample_inputs(spec, rows, seed):
    """Observations with presence flags set and integer id columns inside their vocabularies."""
    rng = np.random.default_rng(seed)
    obs = rng.random((rows, spec["dim"]), dtype=np.float32) * 2.0
    for block, column, vocab in spec["ids"]:
        info = spec["blocks"][block]
        for slot in range(info["count"]):
            obs[:, info["offset"] + slot * info["width"] + column] = rng.integers(0, spec["vocab"][vocab], rows)
    mask = rng.random((rows, spec["actions"])) > 0.4
    mask[:, 0] = True
    return obs, mask


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--tolerance", type=float, default=1e-4)
    args = parser.parse_args()

    module = engine_module(args.engine)
    net, checkpoint = module.load(str(args.checkpoint), "cpu")
    net.eval()
    spec = checkpoint["spec"]
    obs, mask = sample_inputs(spec, ROWS, 0)
    target = args.checkpoint.with_suffix(".onnx")
    with torch.no_grad():
        torch.onnx.export(
            net,
            (torch.from_numpy(obs[:1]), torch.from_numpy(mask[:1])),
            target,
            input_names=["obs", "mask"],
            output_names=["logits", "value"],
            dynamic_axes={name: {0: "batch"} for name in ("obs", "mask", "logits", "value")},
            opset_version=OPSET,
            dynamo=False,
        )
        expected = net(torch.from_numpy(obs), torch.from_numpy(mask))
    sidecar = {
        "sha256": hashlib.sha256(args.checkpoint.read_bytes()).hexdigest(),
        "onnx": hashlib.sha256(target.read_bytes()).hexdigest(),
        "spec": spec,
        "commandActions": checkpoint.get("commandActions"),
    }
    args.checkpoint.with_suffix(".spec.json").write_text(
        json.dumps(sidecar, ensure_ascii=False, separators=(",", ":")), encoding="utf8"
    )
    print(f"{target} {target.stat().st_size / 1e6:.1f} MB")
    if not (args.tolerance and args.tolerance > 0):
        return
    try:
        import onnxruntime as ort
    except ImportError:
        print("onnxruntime is not installed here; the torch comparison was skipped.")
        return
    session = ort.InferenceSession(str(target), providers=["CPUExecutionProvider"])
    logits, value = session.run(None, {"obs": obs, "mask": mask})
    diff = max(np.abs(logits - expected[0].numpy())[mask].max(), np.abs(value - expected[1].numpy()).max())
    chosen, reference = logits.argmax(1), expected[0].numpy().argmax(1)
    print(f"max abs difference {diff:.3g}; chosen actions equal on {(chosen == reference).sum()}/{ROWS} rows")
    if diff > args.tolerance:
        raise SystemExit("ONNX output differs from torch")
    if not (chosen == reference).all() or not mask[np.arange(ROWS), chosen].all():
        raise SystemExit("ONNX chooses a different or illegal action")


if __name__ == "__main__":
    main()
