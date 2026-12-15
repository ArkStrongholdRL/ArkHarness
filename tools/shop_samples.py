"""Local labeled shop crops shared by training and offline validation."""

from PIL import Image

from harness.catalog import NEWSIM_DATA_DIR
from harness.config import settings
from harness.screen.read import CATALOG, ROOT, read_json

SHOP_PORTRAITS = ROOT / "samples/shop-portraits"


def labeled_faces():
    catalogs = {SHOP_PORTRAITS: CATALOG, SHOP_PORTRAITS / "newsim": settings("paths").newsim_engine / NEWSIM_DATA_DIR}
    for folder, catalog in catalogs.items():
        if not folder.exists():
            continue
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
                yield im.convert("RGB"), label
