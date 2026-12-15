"""Train a small tile-occupancy classifier from labeled preparation screenshots."""

import argparse
import json
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from torch import nn
from torch.utils.data import DataLoader, TensorDataset

from harness.screen.deploy import read_board, tile_point
from harness.screen.board.occupancy import tile_crop


def load_tiles(manifest: Path):
    frames = json.loads(manifest.read_text(encoding="utf-8"))
    splits = {"train": [], "test": []}
    seen = set()
    stages = {"train": set(), "test": set()}
    for frame in frames:
        path = (manifest.parent / frame["image"]).resolve()
        if path in seen:
            raise ValueError(f"Duplicate screenshot: {path}")
        seen.add(path)
        board = read_board(manifest.parent / frame["calibration"])
        view = frame["view"]
        tiles = {tuple(point[:2]) for point in board["views"][view]["groundCenters"]}
        occupied = {tuple(tile) for tile in frame["occupied"]}
        ignored = {tuple(tile) for tile in frame.get("ignore", [])}
        if not (occupied | ignored) <= tiles or occupied & ignored:
            raise ValueError(f"Invalid occupancy labels: {path}")
        split = frame["split"]
        stages[split].add(board["stageId"])
        with Image.open(path) as source:
            image = source.convert("RGB")
            if image.size != (1280, 720):
                raise ValueError(f"Expected a 1280×720 screenshot: {path}")
            for row, col in sorted(tiles - ignored):
                x, y = tile_point(board, row, col, view_name=view)
                data = tile_crop(image, x, y)
                source = f"{path.parent.name}/{path.name}"
                splits[split].append((data, int((row, col) in occupied), source, (row, col)))
    if stages["train"] & stages["test"]:
        raise ValueError("Training and test maps must be disjoint")
    if any({row[1] for row in split} != {0, 1} for split in splits.values()):
        raise ValueError("Both splits require occupied and empty tiles")
    return splits, stages


class OccupancyCNN(nn.Module):
    """Input is a batch of RGB uint8 tile crops in NCHW order. Output is one logit per tile."""

    def __init__(self):
        super().__init__()
        self.features = nn.Sequential(
            nn.Conv2d(3, 12, 5, stride=2, padding=2),
            nn.ReLU(),
            nn.Conv2d(12, 24, 3, stride=2, padding=1),
            nn.ReLU(),
            nn.Conv2d(24, 32, 3, stride=2, padding=1),
            nn.ReLU(),
            nn.AdaptiveAvgPool2d((3, 3)),
            nn.Flatten(),
            nn.Linear(32 * 9, 1),
        )

    def forward(self, inputs):
        return self.features(inputs.float() / 255.0).squeeze(1)


def tensors(rows):
    images = torch.from_numpy(np.stack([row[0] for row in rows]))
    labels = torch.tensor([row[1] for row in rows], dtype=torch.float32)
    return images, labels


def augment(images):
    shift = torch.randint(-2, 3, (2,)).tolist()
    images = torch.roll(images, shifts=shift, dims=(-2, -1))
    if torch.rand(()) < 0.5:
        images = images.flip(-1)
    gray = images.float().mean(dim=1, keepdim=True)
    saturation = torch.rand((len(images), 1, 1, 1))
    colors = torch.lerp(gray, images.float(), saturation)
    gain = 0.65 + 0.7 * torch.rand((len(images), 3, 1, 1))
    return (colors * gain).clamp(0, 255).to(torch.uint8)


def evaluate(model, rows):
    images, labels = tensors(rows)
    with torch.inference_mode():
        scores = model(images).sigmoid().tolist()
    misses, false_alarms = [], []
    for (_, occupied, image, tile), score in zip(rows, scores, strict=True):
        prediction = score >= 0.5
        if prediction != bool(occupied):
            (misses if occupied else false_alarms).append(
                {"image": image, "tile": tile, "score": round(score, 4)})
    positives = int(labels.sum())
    negatives = len(rows) - positives
    return {
        "tiles": len(rows), "occupied": positives, "empty": negatives,
        "recall": (positives - len(misses)) / positives,
        "false_positive_rate": len(false_alarms) / negatives,
        "misses": misses, "false_alarms": false_alarms,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--epochs", type=int, default=80)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    if args.epochs < 1:
        parser.error("--epochs must be positive")

    torch.manual_seed(args.seed)
    torch.set_num_threads(4)
    splits, stages = load_tiles(args.manifest)
    images, labels = tensors(splits["train"])
    batches = DataLoader(TensorDataset(images, labels), batch_size=24, shuffle=True)
    model = OccupancyCNN()
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.002)
    loss_fn = nn.BCEWithLogitsLoss(pos_weight=(len(labels) - labels.sum()) / labels.sum())
    for _ in range(args.epochs):
        for batch, targets in batches:
            optimizer.zero_grad()
            loss_fn(model(augment(batch)), targets).backward()
            optimizer.step()

    model.eval()
    args.output.mkdir(parents=True, exist_ok=True)
    torch.jit.script(model).save(str(args.output / "occupancy.ts"))
    report = {
        "seed": args.seed, "epochs": args.epochs,
        "maps": {split: sorted(maps) for split, maps in stages.items()},
        **{split: evaluate(model, rows) for split, rows in splits.items()},
    }
    (args.output / "metrics.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
