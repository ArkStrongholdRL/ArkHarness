"""Train separate identity classifiers for board, hand, and visible equipment slots."""

import argparse
import json
import re
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from torch import nn
from torch.utils.data import DataLoader, TensorDataset, WeightedRandomSampler

from harness.screen.deploy import read_board
from tools.train_board_occupancy import augment, tensors


def landmarks(frame, root, slots, surface):
    view = frame["view"]
    if surface == "board":
        board = read_board(root / frame["calibration"])
        return {(r, c): (round(x), round(y)) for r, c, x, y, *_ in board["views"][view]["groundCenters"]}
    calibration = slots["equipment" if surface == "rack" else "hand"]
    return {(i,): point for i, point in enumerate(calibration["centersByView"][view])}


def load_samples(path, slots):
    samples = {}
    for frame in json.loads(path.read_text(encoding="utf-8")):
        image_path = (path.parent / frame["image"]).resolve()
        with Image.open(image_path) as source:
            image = source.convert("RGB")
        if image.size != (1280, 720):
            raise ValueError(f"Expected 1280×720: {image_path}")
        for surface, labels in frame["labels"].items():
            centers = landmarks(frame, path.parent, slots, surface)
            dx, dy = frame.get("offsets", {}).get(surface, (0, 0))
            identities = {tuple(map(int, slot.split(","))): identity for slot, identity in labels.items()}
            if not identities.keys() <= centers.keys():
                raise ValueError(f"Uncalibrated {surface} labels in {image_path}")
            split = samples.setdefault(surface, {"train": [], "test": []})[frame["split"]]
            for position, (x, y) in centers.items():
                x, y = x + dx, y + dy
                identity = identities.get(position, "empty")
                if identity is None:
                    continue
                if surface != "rack":
                    identity = re.sub(r"_[ab]$", "", identity)
                if surface == "rack":
                    box = (x - 25, y - 32, x + 25, y + 19)
                elif surface == "hand":
                    box = (x - 29, y - 69, x + 29, y + 15)
                else:
                    box = (x - 28, y - 64, x + 28, y + 16)
                crop = image.crop(box).resize((40, 56), Image.Resampling.BILINEAR)
                data = np.asarray(crop, dtype=np.uint8).transpose(2, 0, 1)
                split.append((data, identity, f"{image_path.parent.name}/{image_path.name}", position))
    return samples


class PieceIdentity(nn.Module):
    def __init__(self, class_count: int):
        super().__init__()
        self.features = nn.Sequential(
            nn.Conv2d(3, 16, 5, stride=2, padding=2), nn.ReLU(),
            nn.Conv2d(16, 32, 3, stride=2, padding=1), nn.ReLU(),
            nn.Conv2d(32, 48, 3, stride=2, padding=1), nn.ReLU(),
            nn.AdaptiveAvgPool2d((3, 3)), nn.Flatten(),
            nn.Linear(48 * 9, class_count),
        )

    def forward(self, images):
        return self.features(images.float() / 255.0)


def train_surface(splits, epochs):
    train, test = splits["train"], splits["test"]
    if not train or not test:
        raise ValueError("Each surface needs training and test screenshots")
    if {row[2].split("/")[0] for row in train} & {row[2].split("/")[0] for row in test}:
        raise ValueError("Identity validation must hold out entire matches per surface")
    classes = sorted({row[1] for row in train})
    indices = {name: index for index, name in enumerate(classes)}
    images, targets = tensors([(image, indices[name], source, slot) for image, name, source, slot in train])
    targets = targets.long()
    counts = targets.bincount()
    sampler = WeightedRandomSampler(counts[targets].float().rsqrt(), len(targets), replacement=True)
    batches = DataLoader(TensorDataset(images, targets), batch_size=24, sampler=sampler)
    model = PieceIdentity(len(classes))
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.002)
    loss_fn = nn.CrossEntropyLoss()
    for _ in range(epochs):
        for batch, labels in batches:
            optimizer.zero_grad()
            loss_fn(model(augment(batch)), labels).backward()
            optimizer.step()
    return model.eval(), classes


def evaluate_surface(model, classes, rows, cutoff):
    images, _ = tensors([(image, 0, source, slot) for image, _, source, slot in rows])
    with torch.inference_mode():
        confidence, predictions = model(images).softmax(dim=1).max(dim=1)
    known = unknown = correct = unknown_rejected = empty = empty_correct = 0
    wrong = []
    for (_, expected, source, slot), score, index in zip(rows, confidence.tolist(), predictions.tolist(), strict=True):
        predicted = classes[index] if score >= cutoff else "unknown"
        if expected == "empty":
            empty += 1
            empty_correct += predicted == expected
        elif expected not in classes:
            unknown += 1
            unknown_rejected += predicted == "unknown"
        else:
            known += 1
            correct += predicted == expected
        target = expected if expected in classes else "unknown"
        if predicted != target:
            wrong.append({"image": source, "slot": slot, "expected": expected,
                          "predicted": predicted, "confidence": round(score, 4)})
    return {"known_occupied": known, "correct_identity": correct, "unseen_occupied": unknown,
            "unseen_rejected": unknown_rejected, "empty_slots": empty, "correct_empty": empty_correct,
            "errors": wrong}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--epochs", type=int, default=100)
    args = parser.parse_args()
    if args.epochs < 1:
        parser.error("--epochs must be positive")
    torch.manual_seed(42)
    torch.set_num_threads(4)
    slots = json.loads(Path("assets/calib/slots.json").read_text(encoding="utf-8"))
    samples = load_samples(args.manifest, slots)
    args.output.mkdir(parents=True, exist_ok=True)
    report = {}
    for surface, splits in samples.items():
        model, classes = train_surface(splits, args.epochs)
        torch.jit.script(model).save(str(args.output / f"{surface}.ts"))
        report[surface] = {"classes": classes, "train_tiles": len(splits["train"]),
                           "top1": evaluate_surface(model, classes, splits["test"], 0),
                           "confidence_0_8": evaluate_surface(model, classes, splits["test"], 0.8)}
    (args.output / "identity-metrics.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                                       encoding="utf-8")
    for surface, result in report.items():
        scored = {key: value for key, value in result["confidence_0_8"].items() if key != "errors"}
        print(surface, len(result["classes"]), "classes", result["train_tiles"], "training tiles", scored)


if __name__ == "__main__":
    main()
