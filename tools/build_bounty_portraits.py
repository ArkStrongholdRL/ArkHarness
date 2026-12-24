"""Rebuild the bounty portrait templates from the game's enemy icons.

Icons are <enemyKey>.png files, for example the enemy/ folder of github.com/yuanyan3060/ArknightsGameResource.
"""

import argparse
import json
from pathlib import Path

from PIL import Image

from harness.paths import ASSETS


# On-screen icon size at 1280 x 720. PC draws the cards at 0.9 of the ADB size.
TARGETS = {ASSETS / "resource/image/bounty-portrait": 86, ASSETS / "resource_pc/image/pc/bounty-portrait": 77}
MARGIN = 8  # Leaves out the frame around the portrait.
BACKGROUND = (40, 40, 40, 255)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("choices", type=Path, help="choices.json of the season")
    parser.add_argument("icons", type=Path, help="folder with the enemy icons")
    args = parser.parse_args()
    cards = json.loads(args.choices.read_text(encoding="utf-8"))["cards"]["bounty"]
    keys = sorted({card["enemyKey"] for card in cards})
    if missing := [key for key in keys if not (args.icons / f"{key}.png").is_file()]:
        parser.exit(1, f"Missing icons: {', '.join(missing)}\n")
    for folder, size in TARGETS.items():
        folder.mkdir(parents=True, exist_ok=True)
        for key in keys:
            with Image.open(args.icons / f"{key}.png") as source:
                icon = source.convert("RGBA")
            canvas = Image.new("RGBA", icon.size, BACKGROUND)
            canvas.alpha_composite(icon)
            portrait = canvas.convert("RGB").resize((size, size), Image.Resampling.LANCZOS)
            portrait.crop((MARGIN, MARGIN, size - MARGIN, size - MARGIN)).save(folder / f"{key}.png", optimize=True)
        print(f"{folder}: {len(keys)} portraits")


if __name__ == "__main__":
    main()
