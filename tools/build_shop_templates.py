"""Build the local mobile shop index from a Stronghold-Protocol public/assets directory."""

import argparse
from pathlib import Path

import numpy as np
from PIL import Image

from harness.screen.recognition.shop_templates import GEOMETRY, INDEX


def sample(path, kind):
    with Image.open(path) as image:
        rgba = np.asarray(image.convert("RGBA"), dtype=np.float32)
    h, w = rgba.shape[:2]
    # Composite onto the neutral card background and store sparse BGR samples.
    pixels = 40 + (rgba[:, :, 2::-1] - 40) * rgba[:, :, 3:] / 255
    pixels = np.pad(pixels, ((1, 1), (1, 1), (0, 0)), constant_values=40)
    y, x = GEOMETRY[kind].grid() / GEOMETRY[kind].scale
    return pixels[np.clip(np.rint(y + (h + 1) / 2).astype(int), 0, h + 1),
                  np.clip(np.rint(x + (w + 1) / 2).astype(int), 0, w + 1)].astype(np.uint8)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    args = parser.parse_args()
    items = {p.stem: p for p in sorted((args.assets / "item").glob("*.png"))}
    # Prefer the promoted portrait used in the shop, retaining characters with only one skin.
    portraits = {p.stem[:-2]: p for p in sorted((args.assets / "char/portrait").glob("char_*_[12].png"))}
    output = {"version": 1}
    for kind, files in (("item", items), ("chess", portraits)):
        if len(files) < 2:
            parser.error(f"Missing {kind} art under {args.assets}")
        output[kind + "_labels"] = list(files)
        output[kind] = np.stack([sample(path, kind) for path in files.values()])
        print(kind, len(files))
    INDEX.parent.mkdir(exist_ok=True)
    temp = INDEX.with_suffix(".tmp")
    with temp.open("wb") as stream:
        np.savez_compressed(stream, **output)
    temp.replace(INDEX)
    print(INDEX)


if __name__ == "__main__":
    main()
