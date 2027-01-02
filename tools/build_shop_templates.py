"""Build local shop artwork indexes from a Stronghold-Protocol public/assets directory."""

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from harness.paths import ROOT
from harness.screen.recognition.item_icons import sample_icon
from harness.screen.recognition.shop_controls import CONTROLS
from harness.screen.recognition.shop_templates import GEOMETRY, INDEX
from harness.screen.recognition.shop_titles import render_titles

OUTPUT = ROOT / ".local" / INDEX.name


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


def item_card(path):
    with Image.open(path) as image:
        return sample_icon(np.asarray(image.convert("RGBA"))[:, :, [2, 1, 0, 3]])


def portrait_card(path):
    with Image.open(path) as image:
        if image.size != (180, 360):
            raise ValueError(f"Expected a 180 x 360 portrait: {path}")
        rgba = image.convert("RGBA")
    base = Image.new("RGB", rgba.size, (120, 120, 120))
    base.paste(rgba, mask=rgba.getchannel("A"))
    pixels = np.asarray(base.filter(ImageFilter.GaussianBlur(1.5)))
    y, x = GEOMETRY["chess"].grid() / GEOMETRY["chess"].scale
    return pixels[np.rint(y + 179.5).astype(int), np.rint(x + 89.5).astype(int), ::-1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("--library", type=Path, help="Optional JSON with local portrait variants keyed by charId")
    parser.add_argument("--controls", type=Path, help="Optional canonical PC shop and level template directory")
    parser.add_argument("--font", type=Path, help="Optional local Chinese font for PC operator names")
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
    # Keep the original mobile and rack arrays unchanged for older readers.
    output["item_cards"] = np.stack([item_card(path) for path in items.values()])
    if args.library:
        entries = json.loads(args.library.read_text(encoding="utf-8-sig"))["portraits"]
        if any(not isinstance(row["id"], str) or not row["id"] for row in entries):
            parser.error("Each portrait needs a nonempty charId")
        labels = [row["id"] for row in entries]
        if len(set(labels)) < 2:
            parser.error("Need portraits for at least two different operators")
        output["portrait_ids"] = labels
        output["portrait_cards"] = np.stack([portrait_card(args.library.parent / row["file"]) for row in entries])
        print("portraits", len(entries))
    if args.font:
        from harness.catalog import GAME_DATA
        # Keep items, substitutes and hidden operators as competing names.
        records = [json.loads((GAME_DATA / name).read_bytes()) for name in ("chess.json", "items.json")]
        records.append(json.loads((GAME_DATA / "backups.json").read_bytes())["units"])
        output.update(render_titles(args.font, (r["name"] for table in records
                                                for r in table.values() if r.get("name"))))
        print("names", len(output["name_labels"]))
    if args.controls:
        for key in CONTROLS:
            path = args.controls / ("levels" if key.startswith("tier_") else "shop") / (key + ".png")
            with Image.open(path) as image:
                output["ui_" + key] = np.asarray(image.convert("L"))
    OUTPUT.parent.mkdir(exist_ok=True)
    temp = OUTPUT.with_suffix(".tmp")
    with temp.open("wb") as stream:
        np.savez_compressed(stream, **output)
    temp.replace(OUTPUT)
    print(OUTPUT)


if __name__ == "__main__":
    main()
