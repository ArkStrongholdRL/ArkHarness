"""Build a local operator reward index from portraits and/or reviewed shop crops."""

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from harness.catalog import GAME_DATA
from harness.paths import ROOT
from harness.screen.recognition.reward_templates import CARD_SIZE, INDEX, MARKERS, patch

OUTPUT = ROOT / ".local" / INDEX.name


def portrait(image):
    # 180x360 game art projected onto the neutral 58x74 card, including the fractional inset.
    if image.size != (180, 360):
        raise ValueError(f"Expected a 180x360 portrait, got {image.size}")
    base = Image.new("RGBA", image.size, (114, 114, 114, 255))
    rgb = Image.alpha_composite(base, image.convert("RGBA")).convert("RGB")
    projected = rgb.transform((174, 222), Image.Transform.AFFINE, (1.5, 0, -91.5, 0, 1.5, 25.5),
                              Image.Resampling.BILINEAR, fillcolor=(114, 114, 114))
    return projected.resize(CARD_SIZE, Image.Resampling.BOX)


def samples(rows, kind):
    # The manifest is in review order. Take the first available member of each appearance group.
    used = set()
    for label, path, group in rows:
        if group is not None and (label, group) in used:
            continue
        if not path.is_file():
            if group is not None:
                continue
            raise FileNotFoundError(path)
        with Image.open(path) as image:
            card = portrait(image) if kind == "portrait" else image.convert("RGB")
            if card.size != CARD_SIZE:
                raise ValueError(f"Expected a {CARD_SIZE} card, got {card.size} at {path}")
            yield label, patch(np.asarray(card)[:, :, ::-1], kind).copy()
        used.add((label, group))


def name_tiles(font_path):
    # Include non-operators as competitors. Only a unique, active operator can win.
    chess = json.loads((GAME_DATA / "chess.json").read_bytes())
    items = json.loads((GAME_DATA / "items.json").read_bytes())
    backups = json.loads((GAME_DATA / "backups.json").read_bytes())["units"]
    names = set()
    for row in (*chess.values(), *items.values(), *backups.values()):
        if row.get("name") and not row.get("isHidden") and not row.get("isGolden"):
            names.add((row["name"], row.get("charId") or "negative/" + row["name"]))
    font = ImageFont.truetype(str(font_path), 64)
    try:
        axes = font.get_variation_axes()
    except OSError:
        axes = []
    if len(axes) == 1 and axes[0]["minimum"] <= 600 <= axes[0]["maximum"]:
        font.set_variation_by_axes([600])
    mid = sum(font.getbbox("田")[1:4:2]) / 2
    labels, tiles = [], []
    for name, label in sorted(names):
        width = round(font.getlength(name))
        if not 1 <= width <= 7 * 64:
            continue
        tile = Image.new("L", (width + 32, 64))
        ImageDraw.Draw(tile).text((0, 32 - mid), name, font=font, fill=255)
        tiles.append(np.asarray(tile))
        labels.append(label)
    return dict(titles=np.hstack(tiles), widths=[t.shape[1] for t in tiles], title_labels=labels)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, help="Stronghold-Protocol public/assets directory")
    parser.add_argument("--library", type=Path, help="Local JSON with observations and/or portraits")
    parser.add_argument("--controls", type=Path, help="Optional VOD canonical UI template directory")
    parser.add_argument("--font", type=Path, help="Optional local Chinese font for name templates")
    args = parser.parse_args()
    rows = {"observed": [], "portrait": []}
    if args.assets:
        files = sorted((args.assets / "char/portrait").glob("char_*_[12].png"))
        if not files:
            parser.error(f"No operator portraits under {args.assets}")
        rows["portrait"].extend((p.stem[:-2], p, None) for p in files)
    if args.library:
        manifest = json.loads(args.library.read_text(encoding="utf-8-sig"))
        for field, kind in (("observations", "observed"), ("portraits", "portrait")):
            for row in manifest.get(field, []):
                if not isinstance(row["id"], str) or not row["id"].strip():
                    parser.error("Every sample needs a non-empty character ID")
                rows[kind].append((row["id"], args.library.parent / row["file"], row.get("group")))
    if not any(rows.values()):
        parser.error("Provide --assets or a non-empty --library")
    output = {"version": 1}
    for kind, entries in rows.items():
        if entries:
            pairs = list(samples(entries, kind))
            if len({label for label, _ in pairs}) < 2:
                parser.error(f"Need at least two distinct IDs for {kind}")
            labels, patches = zip(*pairs)
            output[kind + "_labels"] = labels
            output[kind] = np.stack(patches)
            print(kind, len(labels), "samples for", len(set(labels)), "IDs")
    if args.controls:
        for key in MARKERS:
            path = args.controls / ("levels" if key.startswith("tier_") else "shop") / (key + ".png")
            with Image.open(path) as image:
                output[key] = np.asarray(image.convert("L"))
    if args.font:
        output.update(name_tiles(args.font))
    OUTPUT.parent.mkdir(exist_ok=True)
    temp = OUTPUT.with_suffix(".tmp")
    with temp.open("wb") as stream:
        np.savez_compressed(stream, **output)
    temp.replace(OUTPUT)
    print(OUTPUT)


if __name__ == "__main__":
    main()
