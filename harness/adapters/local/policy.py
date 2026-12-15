"""P7 policy: CPU inference, greedy (argmax of the logits inside the mask), as GOAL-live section 2 requires.

The network class is the engine's own tools/rl/py/model.py (SPNet), imported by file path (the engine stays read only).
"""

import hashlib
import importlib.util
import json
import time
from pathlib import Path

import numpy as np

from ...config import settings
from .ppo20_contract import NEWSIM_DATA_ID, PPO20_DATA_IDS, validate_checkpoint_spec

_paths = settings("paths")
ENGINE = _paths.engine
CKPT = _paths.fallback_policy
DATA_ID = "act2autochess-1177430123fc"


def _model_module(engine):
    spec = importlib.util.spec_from_file_location("engine_policy_model", engine / "tools/rl/py/model.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Policy:
    def validate_dynamic(self):
        if (self.spec["dynamicUpper"].get("version") != "dynamic-upper-v1"
                or self.spec.get("dataId") != NEWSIM_DATA_ID
                or (self.spec.get("dim"), self.spec.get("actions")) != (6185, 189)):
            raise ValueError("Unsupported dynamic upper checkpoint contract")

    def __init__(self, ckpt: Path = CKPT, threads: int = 4, *, dynamic_engine: Path | None = None):
        self.checkpoint = ckpt
        self.session = None
        onnx = ckpt.with_suffix(".onnx")
        if onnx.is_file() and self.sidecar(ckpt) is not None:
            self._load_onnx(onnx, threads)
            return
        self._load_torch(ckpt, threads, dynamic_engine)

    @staticmethod
    def sidecar(ckpt: Path) -> dict | None:
        """The export record written next to a checkpoint by tools/export_onnx.py."""
        path = ckpt.with_suffix(".spec.json")
        return json.loads(path.read_text(encoding="utf8")) if path.is_file() else None

    def _load_onnx(self, onnx: Path, threads: int):
        import onnxruntime as ort

        sidecar = self.sidecar(self.checkpoint)
        # The record must describe this exact file, otherwise a stale or misplaced ONNX would load silently.
        if hashlib.sha256(onnx.read_bytes()).hexdigest() != sidecar.get("onnx"):
            raise ValueError(f"{onnx.name} does not match its export record; re-run tools/export_onnx.py")
        self.spec, self.sha256 = sidecar["spec"], sidecar["sha256"]
        if self.spec.get("dynamicUpper") is not None:
            self.validate_dynamic()
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        self.session = ort.InferenceSession(str(onnx), options, providers=["CPUExecutionProvider"])
        self.dim, self.actions = self.spec["dim"], self.spec["actions"]

    def _load_torch(self, ckpt: Path, threads: int, dynamic_engine: Path | None):
        import torch

        from .ppo20_model import PPO20Net

        torch.set_num_threads(threads)
        checkpoint = torch.load(ckpt, map_location="cpu", weights_only=False)
        self.spec = checkpoint["spec"]
        data_id = self.spec.get("dataId")
        dynamic = self.spec.get("dynamicUpper")
        if dynamic is not None:
            self.validate_dynamic()
            engine = dynamic_engine or _paths.newsim_engine
            if engine is None or not (engine / "tools/rl/dynamic_plan.mjs").is_file():
                raise ValueError("Set paths.newsim_engine to the checkpoint's dynamic training engine")
            del checkpoint
            self.net, _ = _model_module(engine).load(str(ckpt), "cpu")
        elif data_id in PPO20_DATA_IDS:
            validate_checkpoint_spec(self.spec)
            self.net = PPO20Net(self.spec, checkpoint["state"])
        elif data_id == DATA_ID:
            self.net, _ = _model_module(ENGINE).load(str(ckpt), "cpu")
        else:
            raise ValueError(f"Unsupported checkpoint dataId {data_id!r}")
        self.net.eval()
        self.dim, self.actions = self.spec["dim"], self.spec["actions"]

    def act(self, obs: np.ndarray, mask: np.ndarray, *, capture: list[np.ndarray] | None = None) -> np.ndarray:
        """Return greedy actions, optionally appending logits and value from the same forward pass."""
        o = np.ascontiguousarray(obs, np.float32).reshape(-1, self.dim)
        m = np.ascontiguousarray(mask, np.uint8).reshape(-1, self.actions).astype(bool)
        if self.session is not None:
            logits, value = self.session.run(None, {"obs": o, "mask": m})
        else:
            import torch

            with torch.no_grad():
                logits, value = (t.numpy() for t in self.net(torch.from_numpy(o), torch.from_numpy(m)))
        if capture is not None:
            capture.append(logits)
            capture.append(value)
        return logits.argmax(1)

    def timing(self, n: int = 200) -> float:
        """Median ms of one single-row inference."""
        o = np.zeros((1, self.dim), np.float32)
        m = np.ones((1, self.actions), np.uint8)
        self.act(o, m)
        ts = []
        for _ in range(n):
            t0 = time.perf_counter()
            self.act(o, m)
            ts.append((time.perf_counter() - t0) * 1000)
        return float(np.median(ts))
