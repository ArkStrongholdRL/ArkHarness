"""Calibration for the active client.

``calib/slots.json`` describes the emulator HUD. The PC client draws the same 3D scene, so board and bench positions
carry over, but it shrinks and re-anchors the 2D HUD. Win32 sessions merge ``calib/pc/slots.json`` over the base file:
objects merge key by key, every other value (lists included) is replaced.
"""

import json
from pathlib import Path

from ...config import settings

ROOT = Path(__file__).resolve().parents[3]
PC = settings("device").controller == "win32"
MACOS = settings("device").controller == "macos"


def merge(base: dict, override: dict) -> dict:
    merged = dict(base)
    for key, value in override.items():
        merged[key] = merge(merged[key], value) if isinstance(value, dict) and isinstance(merged.get(key), dict) else value
    return merged


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_slots(path: Path = ROOT / "calib/slots.json") -> dict:
    slots = read_json(path)
    return merge(slots, read_json(ROOT / "calib/pc/slots.json")) if PC else slots
