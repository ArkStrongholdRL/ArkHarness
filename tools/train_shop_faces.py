"""Train the shop portrait classifier from local template PNGs. Run with python -m tools.train_shop_faces."""

import json
from pathlib import Path

import numpy as np
import onnx
import torch
from PIL import Image
from torch import nn
from torch.nn import functional as F

from harness.catalog import NEWSIM_DATA_DIR
from harness.config import settings
from harness.screen.read import CATALOG, SHOP_PORTRAITS, read_json

RESOURCE = Path(__file__).resolve().parents[1] / "resource"


def templates():
    catalogs = {SHOP_PORTRAITS: CATALOG, SHOP_PORTRAITS / "newsim": settings("paths").newsim_engine / NEWSIM_DATA_DIR}
    images, labels = [], []
    for folder, catalog in catalogs.items():
        chess = read_json(catalog / "chess.json")
        items = read_json(catalog / "items.json")
        for path in sorted(folder.glob("*.png")):
            with Image.open(path) as im:
                if im.size == (60, 70):
                    if path.stem not in chess or chess[path.stem].get("isHidden"):
                        continue
                    label = chess[path.stem]["charId"]
                    if not label:
                        raise ValueError(path)
                elif im.size == (76, 92):
                    label = items[path.stem]["id"]
                else:
                    raise ValueError(path)
                # The other crop sees only a fragment of this artwork.
                for offset in (45, 51):
                    operator = im.size == (60, 70)
                    crop = Image.new("RGB", (76, 92) if operator else (60, 70), (34, 34, 37))
                    crop.paste(im, (offset if operator else -offset, 0))
                    images.append(np.array(crop.resize((32, 32))))
                    labels.append("")
                images.append(np.array(im.convert("RGB").resize((32, 32))))
                labels.append(label)
    classes = sorted(set(labels))
    if not any(k.startswith("chess_item_") for k in classes) or not any(k.startswith("char_") for k in classes):
        raise ValueError("Missing item or character classes")
    return (torch.from_numpy(np.stack(images)).permute(0, 3, 1, 2).float() / 255,
            torch.tensor([classes.index(k) for k in labels]), classes)


def augment(x):
    n = len(x)
    def rand():
        return torch.rand(n, 1, 1, 1)
    # A moving shop can shift the art several pixels relative to the fixed crop.
    axis = torch.linspace(-1, 1, 32)
    u = axis.view(1, 1, 1, -1) * (0.94 + rand() * 0.12) + (rand() - .5) * .48
    v = axis.view(1, 1, -1, 1) * (0.94 + rand() * 0.12) + (rand() - .5) * .24
    grid = torch.stack(torch.broadcast_tensors(u[:, 0], v[:, 0]), -1)
    x = F.grid_sample(x, grid, padding_mode="border", align_corners=True)
    x = x * (.45 + .75 * rand()) + rand() * .12
    # Warm bloom clips highlights. Vary its center, radius and intensity.
    radius = (u - 2 * rand() + 1).square() + (v - 2 * rand() + 1).square()
    glow = (rand() < .65) * rand() * (.45 + .62 * torch.exp(-radius / (.3 + rand())))
    x = x + glow * torch.tensor([1., .56, .12]).view(1, 3, 1, 1)
    return (x + torch.randn_like(x) * .018).clamp(0, 1)


class Faces(nn.Module):
    def __init__(self, count):
        super().__init__()
        layers = []
        for inputs, outputs in [(3, 16), (16, 32), (32, 64)]:
            layers.extend([nn.Conv2d(inputs, outputs, 3, padding=1, bias=False),
                           nn.BatchNorm2d(outputs), nn.ReLU(), nn.MaxPool2d(2)])
        self.net = nn.Sequential(*layers, nn.Flatten(), nn.Dropout(.15), nn.Linear(1024, count))

    def forward(self, x):
        centered = x - x.mean((2, 3), keepdim=True)
        return self.net(centered / (centered.square().mean((2, 3), keepdim=True) + .002).sqrt())


def resize_weights(size):
    # Pillow's antialiased bicubic filter is separable. Precompute its 1-D taps.
    impulse = Image.fromarray(np.eye(size, dtype=np.float32))
    return torch.tensor(np.asarray(impulse.resize((32, size), Image.Resampling.BICUBIC)))


class CardClassifier(nn.Module):
    """A single MaaFW ROI produces class zero on abstention, otherwise voted logits."""

    def __init__(self, model, reward, classes):
        super().__init__()
        self.model = model
        self.reward = reward
        self.offsets = (0, 4, 8, 10, 12) if reward else (0, 2, 4)
        item = torch.tensor([k.startswith("chess_item_") for k in classes])
        self.register_buffer("allowed", torch.stack([~item, item]).repeat_interleave(len(self.offsets), 0))
        self.register_buffer("item_x", resize_weights(76))
        self.register_buffer("item_y", resize_weights(92).T)
        self.register_buffer("horizontal", resize_weights(60))
        self.register_buffer("vertical", resize_weights(70).T)

    def forward(self, rgb):
        crops = torch.cat([rgb[:, :, y:y + 70, 48:] for y in self.offsets])
        pixels = (crops * 255 @ self.horizontal).round().clamp(0, 255)
        pixels = (self.vertical @ pixels).round().clamp(0, 255)
        items = torch.cat([rgb[:, :, y:y + 92, :76] for y in self.offsets])
        items = (items * 255 @ self.item_x).round().clamp(0, 255)
        items = (self.item_y @ items).round().clamp(0, 255)
        prob = self.model(torch.cat([pixels, items]) / 255).softmax(1)
        best, label = prob.max(1, keepdim=True)
        valid = (best >= .8) & (label != 0)
        votes = torch.where(valid & self.allowed & (prob == best), prob, torch.zeros_like(prob))
        count = (votes > 0).float().sum(0)
        second = votes.topk(2, dim=0).values[1]
        accept = (count >= 2) & (count == count.sum())
        if self.reward:
            accept = accept | ((count >= 3) & (count + 1 == count.sum()) & (second >= .98))
        # MaaFW applies softmax. Keep the runner-up confidence as the winning score.
        score = torch.where(accept, second, torch.zeros_like(second)).clamp(max=0.999999)
        return torch.cat([1 - score.sum().reshape(1), score[1:]]).clamp(min=1e-12).log()[None]


def export_classifiers(model, classes):
    output = RESOURCE / "model/classify"
    output.mkdir(parents=True, exist_ok=True)
    nodes = {}
    for reward, name, filename in ((False, "Shop.Face", "shop_faces.onnx"),
                                   (True, "Shop.RewardFace", "shop_rewards.onnx")):
        wrapper = CardClassifier(model, reward, classes).eval()
        extra = wrapper.offsets[-1]
        path = output / filename
        torch.onnx.export(wrapper, torch.zeros(1, 3, 92 + extra, 108), path,
                          input_names=["rgb"], output_names=["logits"], opset_version=17, dynamo=False)
        onnx.checker.check_model(str(path))
        nodes[name] = dict(enabled=False, recognition="NeuralNetworkClassify", model=filename,
                           roi_offset=[0, 0 if reward else -2, 0, extra],
                           labels=["background", *classes[1:]], expected=list(range(1, len(classes))))
    (RESOURCE / "pipeline/SHOP_FACES.json").write_text(
        json.dumps(nodes, indent=2) + "\n", encoding="utf-8")


def main():
    torch.manual_seed(42)
    torch.set_num_threads(5)
    x, y, classes = templates()
    print(len(x), "training crops,", len(classes) - 1, "classes", flush=True)
    model = Faces(len(classes)).to(memory_format=torch.channels_last)
    opt = torch.optim.AdamW(model.parameters(), lr=.003)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(opt, 1200)
    weights = torch.ones(len(classes))
    weights[0] = .12
    for step in range(1200):
        idx = torch.randint(len(x), (96,))
        batch = augment(x[idx]).contiguous(memory_format=torch.channels_last)
        opt.zero_grad()
        loss = F.cross_entropy(model(batch), y[idx], weight=weights)
        loss.backward()
        opt.step()
        schedule.step()
        if step % 100 == 99 or step == 1199:
            with torch.no_grad():
                pred = model.eval()(augment(x)).softmax(1)
                print(step + 1, float(loss), int((pred.argmax(1) == y).sum()), flush=True)
                model.train()
    export_classifiers(model, classes)


if __name__ == "__main__":
    main()
