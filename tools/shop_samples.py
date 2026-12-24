"""Local labeled shop crops shared by training and offline validation."""

from PIL import Image

from harness.catalog import GAME_DATA
from harness.screen.read import ROOT, read_json

SHOP_PORTRAITS = ROOT / "samples/shop-portraits"


def labeled_faces():
    chess = read_json(GAME_DATA / "chess.json")
    items = read_json(GAME_DATA / "items.json")
    for folder in (SHOP_PORTRAITS, SHOP_PORTRAITS / "newsim"):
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
                yield im.convert("RGB"), label
