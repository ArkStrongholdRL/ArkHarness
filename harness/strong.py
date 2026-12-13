"""Compatibility exports for Strong checkpoint users."""
from .adapters.strong import DIGEST, EXTRA, SIMPLE, WEIGHT, StrongBackend, StrongPolicy, live_catalog, live_id
from .adapters.opening import opening_view
from .policy import Policy
from pathlib import Path

def live_policy(ckpt: Path):
    return StrongPolicy(ckpt) if ckpt.name == WEIGHT else Policy(ckpt=ckpt)
