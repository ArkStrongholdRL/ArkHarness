"""Read the visible pre-decision shop state of a 1280×720 multiplayer replay."""

from ...screen.native import MIN_NAME_SCORE
from ...screen.read import clean, screen_integer


COLUMNS = (186, 330, 474, 618, 762, 906, 1050)
LEVEL_ORIGINS = {1: 2, 2: 1, 3: 1, 4: 0}


def read_round(frame):
    rows = frame.rows("Screen.FullText", roi=[455, 18, 83, 27])
    text = "".join(clean(row.text) for row in sorted(rows, key=lambda row: row.box[0])
                   if row.score >= MIN_NAME_SCORE)
    number = text.removeprefix("回合")
    return int(number) if text.startswith("回合") and number.isdecimal() else None


def read_identity(frame, labels, roi):
    names = {clean(row.text) for row in frame.rows("Screen.FullText", roi=roi) if row.score >= MIN_NAME_SCORE}
    matches = {(name, kind, key) for name in names for kind, key in labels.get(name, ())}
    name, kind, key = next(iter(matches)) if len(matches) == 1 else (None, None, None)
    return {"name": name, "kind": kind, "id": key}


def read_slot(frame, labels, x, frozen):
    if frame.hit("VideoActions.EmptySlot", roi=[x - 75, 568, 139, 105]):
        return {"id": None, "name": None, "kind": None, "price": None, "sold": True, "frozen": None}
    slot = read_identity(frame, labels, [x - 79, 662, 143, 46])
    if slot["id"] is None:
        return None
    roi = [x + 11, 536, 25, 23]
    price = screen_integer(frame, "Screen.ShopCardPrice", roi=roi, color_filter="OCR.GoldText")
    if price is None:
        price = screen_integer(frame, "Screen.ShopCardPrice", roi=roi)
    return {**slot, "price": price, "sold": False, "frozen": frozen}


def read_shop_observation(frame, labels, origin_hint):
    """Keep slots in physical screen order. Unknown slots and a visible sold marker differ."""
    shop = dict.fromkeys(("level", "frozen", "refreshPrice", "upgradePrice", "slots"))
    own = dict.fromkeys(("funds", "hand", "temp", "board", "bonds", "nextEnemies", "bandId", "actionMask"))
    own["shop"] = shop
    result = {"round": read_round(frame), "self": own}
    if not frame.hit("VideoActions.ShopOpen") or not frame.hit("VideoActions.NormalShop"):
        return result
    own["funds"] = screen_integer(frame, "Screen.Funds", roi=[1187, 535, 34, 23])
    label = clean(frame.text("VideoActions.FreezeName", min_score=MIN_NAME_SCORE))
    shop["frozen"] = {"冻结": False, "解冻": True, "解除冻结": True}.get(label)
    shop["refreshPrice"] = screen_integer(frame, "Screen.ShopCardPrice", roi=[1187, 449, 35, 25])
    if shop["refreshPrice"] is None:
        shop["refreshPrice"] = screen_integer(frame, "Screen.FullText", roi=[1179, 450, 54, 24], expected="^[0-9]+$")
    matches = [level for level, origin in LEVEL_ORIGINS.items()
               if frame.hit(f"VideoActions.ShopLevel{level}", roi=[COLUMNS[origin] - 18, 582, 47, 39])]
    if len(matches) == 1:
        shop["level"] = matches[0]
    origin = LEVEL_ORIGINS.get(shop["level"], origin_hint)
    if origin not in set(LEVEL_ORIGINS.values()):
        return result
    x = COLUMNS[origin]
    # Upgrade prices need text detection, which only the default OCR bundle provides.
    shop["upgradePrice"] = screen_integer(frame, "Screen.ShopCardPrice", roi=[x - 22, 536, 45, 31],
                                          model="", only_rec=False)
    shop["slots"] = [read_slot(frame, labels, x, shop["frozen"]) for x in COLUMNS[origin + 1:]]
    return result


def observation_coverage(observation):
    own = observation["self"]
    shop = own["shop"]
    missing = [key for key, value in (("round", observation["round"]), ("self.funds", own["funds"]))
               if value is None]
    missing += [f"self.shop.{key}" for key, value in shop.items() if value is None]
    for i, slot in enumerate(shop["slots"] or ()):
        if slot is None:
            missing.append(f"self.shop.slots[{i}]")
        elif not slot["sold"] and slot["price"] is None:
            missing.append(f"self.shop.slots[{i}].price")
    return {
        "shopContextComplete": not missing,
        "missing": missing + [f"self.{key}" for key in ("hand", "temp", "board", "bonds",
                                                        "nextEnemies", "bandId", "actionMask")],
        "fullDecisionObservation": False,
    }


def same_visible_shop(a, b):
    left, right = a["self"], b["self"]
    if a["round"] is None or a["round"] != b["round"] or left["funds"] is None or left["funds"] != right["funds"]:
        return False
    first, second = left["shop"], right["shop"]
    if any(first[k] is None or first[k] != second[k] for k in ("level", "frozen")):
        return False
    if not first["slots"] or not second["slots"] or len(first["slots"]) != len(second["slots"]):
        return False
    shared = [(x, y) for x, y in zip(first["slots"], second["slots"], strict=True) if x and y]
    if sum(not x["sold"] for x, _ in shared) < 2:
        return False
    return all((x["id"], x["sold"]) == (y["id"], y["sold"])
               and (x["price"] is None or y["price"] is None or x["price"] == y["price"]) for x, y in shared)
