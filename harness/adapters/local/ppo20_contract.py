"""Verify a PPO20 v8 checkpoint against a spec exported by the training encoder."""

import argparse
import json
from pathlib import Path


CHECKPOINT_FIELDS = {
    "version": 3,
    "v8": {"FV8": 17},
    "dim": 5647,
    "actions": 175,
    "upperEquip": True,
}
NEWSIM_DATA_ID = "act2autochess-5a8178dd043f"
PPO20_DATA_IDS = frozenset({"act2autochess-e6a87605b223", NEWSIM_DATA_ID})
ACTION_STARTS = {"END": 0, "REFRESH": 1, "LEVEL": 2, "FREEZE": 3, "BUY": 4, "SELL": 14,
                 "REWARD": 41, "PERSONAL": 47, "CARD": 52, "BAND": 60,
                 "UPPER_EQUIP": 121, "UPPER_TARGET": 148}
ENCODER_FIELDS = (*CHECKPOINT_FIELDS, "dataId", "act", "kinds", "blocks", "ids",
                  "vocab", "bonds", "limits", "reward", "configs", "termWidth")


def validate_checkpoint_spec(spec):
    if spec.get("dataId") not in PPO20_DATA_IDS:
        raise ValueError(f"Unsupported PPO20 checkpoint dataId {spec.get('dataId')!r}")
    for field, expected in CHECKPOINT_FIELDS.items():
        if type(spec.get(field)) is not type(expected) or spec[field] != expected:
            raise ValueError(f"Checkpoint {field}: expected {expected!r}, got {spec.get(field)!r}")
    actions = spec.get("act", {})
    for name, expected in ACTION_STARTS.items():
        if actions.get(name) != expected:
            raise ValueError(f"Checkpoint act.{name}: expected {expected}, got {actions.get(name)!r}")
    offset = 3246
    for name, count, width in (
        ("v8Shop", 10, 17), ("v8Owned", 27, 17), ("v8Rewards", 6, 17),
        ("equipShop", 10, 16), ("equipReward", 6, 16), ("upperItem", 27, 18),
        ("upperTarget", 27, 31), ("commandReserved", 1, 32), ("plan", 1, 59),
    ):
        expected = {"offset": offset, "count": count, "width": width}
        if spec.get("blocks", {}).get(name) != expected:
            raise ValueError(f"Checkpoint blocks.{name}: expected {expected}")
        offset += count * width


def validate_encoder_spec(checkpoint_spec, encoder_spec):
    validate_checkpoint_spec(checkpoint_spec)
    mismatches = [
        field for field in ENCODER_FIELDS
        if field not in checkpoint_spec or field not in encoder_spec
        or checkpoint_spec[field] != encoder_spec[field]
    ]
    if mismatches:
        raise ValueError(f"PPO20 encoder spec differs in {', '.join(mismatches)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("encoder_spec", type=Path, help="JSON spec exported by the encoder")
    args = parser.parse_args()
    import torch

    checkpoint = torch.load(args.checkpoint, map_location="cpu", weights_only=True)
    encoder_spec = json.loads(args.encoder_spec.read_text(encoding="utf-8-sig"))
    try:
        validate_encoder_spec(checkpoint["spec"], encoder_spec)
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    print("PPO20 checkpoint and encoder specs match.")


if __name__ == "__main__":
    main()
