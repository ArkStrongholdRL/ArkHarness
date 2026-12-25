"""Scan all visible holdings at the preparation anchor and reconcile bookkeeping."""

from time import perf_counter

from maa.tasker import Tasker

from ..core.track import AREAS, HAND, TEMP, Track
from .board.field import deployment_rows, field_observation, recognizer
from .board_read import read_board_tiles
from .deploy import deployment_tiles, tile_point
from .equipment_read import read_equipment_slots
from .hand import bench_matches, read_hand
from .read import Reader
from .live_bridge import dispatch
from .shop import set_shop_open


class HoldingsRead:
    """One observation request. HOLDINGS owns the order and view changes."""

    def __init__(self, tasker, reader, board, areas, rack_slots, summons, view, keep_open,
                 saved_ids=None, saved_facings=None, board_summons=None, shop_frame=None, deployed=None, deploy_cap=None,
                 lazy_view=False, hand_slots=None):
        self.hand_slots = hand_slots
        self.tasker, self.reader, self.board = tasker, reader, board
        # A lazy scan leaves the shop folded. The next command that needs it opens it (Prep.OpenCollapsed).
        self.lazy_view = lazy_view
        self.reviewed = None
        self.saved_ids = saved_ids
        self.bare = None
        self.saved_facings = saved_facings
        self.board_summons = board_summons
        self.rack_slots, self.summons = rack_slots, summons
        self.view = view
        self.shop_frame, self.deployed, self.deploy_cap = shop_frame, deployed, deploy_cap
        self.phases = [view] if view else []
        self.hand = self.field = self.temp = None
        self.facts = {area: area in areas for area in AREAS}
        self.facts.update(boardView=bool(areas & {"board", "hand"}),
                          shopFrame=shop_frame is not None, normalField=board.get("deployField", "normal") == "normal",
                          summons=bool(("hand" in areas and summons) or ("board" in areas and board_summons)),
                          collapsed=bool(view and not view["expanded"]),
                          expanded=bool(view and view["expanded"]),
                          restore=bool(not lazy_view and (keep_open or (view and view["expanded"]))))

    def io_shop_frame(self, view, params):
        """Decode both areas on the same immutable preparation image, without device input."""
        model = recognizer()
        if model is None or type(self.deployed) is not int or type(self.deploy_cap) is not int:
            return
        stage = self.board["stageId"]
        hud = dict(round=self.view["round"], funds=self.view["funds"], stageId=stage,
                   remaining=self.deploy_cap - self.deployed)
        geometry = self.board["views"].get(view)
        if self.facts["board"] and geometry:
            tiles = deployment_tiles(self.reader.stages[stage], "normal")
            points = {(r, c): tile_point(self.board, r, c, view_name=view)
                      for r, c, *_ in geometry["groundCenters"] if (r, c) in tiles}
            rows = deployment_rows(model, self.reader, self.shop_frame, stage, points, params, view=view)
            result = field_observation(model, self.reader, self.shop_frame, stage, points,
                                       self.saved_ids or {}, self.deployed, params, self.saved_facings,
                                       view=view, reviewed=self.reviewed, board=self.board, rows=rows)
            if result is not None and len(result[1]) == self.deployed:
                pieces = list(result[1].values())
                self.field = dict(hud, pieces=pieces, fieldIdentities=len(pieces), facingSource="field", unreadTiles=[])
                self.facts["board"] = False
        if self.facts["hand"]:
            slots = bench_matches(self.reader, self.shop_frame, view=view, reviewed=self.reviewed)
            wanted = self.hand_slots if self.hand_slots is not None else range(HAND)
            by_slot = {row["screenSlot"]: row for row in slots}
            if all(slot in by_slot for slot in wanted):
                self.hand = dict(hud, slots=[by_slot[slot] for slot in sorted(wanted)])
                self.facts["hand"] = False

    def io_view(self, expanded):
        transition = set_shop_open(self.tasker, expanded)
        self.view = transition["after"]
        self.phases.append(self.view)
        self.facts.update(expanded=expanded, collapsed=not expanded,
                          restore=not self.lazy_view and (self.facts["restore"] or transition["clicked"]))

    def io_hand(self):
        self.hand = read_hand(self.tasker, self.reader, self.hand_slots, skip_bare=True, known_summons=self.summons,
                              bare=self.bare, reviewed=self.reviewed)
        self.phases.append(self.hand)

    def io_board(self):
        self.field = read_board_tiles(self.tasker, self.reader, self.board,
                                      saved_ids=self.saved_ids, saved_facings=self.saved_facings, reviewed=self.reviewed,
                                      board_summons=self.board_summons, include_hand=self.facts["hand"])
        self.bare = self.field.get("bare")
        self.phases.append(self.field)

    def io_items(self):
        hud = (self.view["round"], self.view["funds"]) if self.facts["expanded"] else None
        self.temp = read_equipment_slots(self.tasker, self.reader, self.rack_slots, skip_bare=True, expanded_hud=hud)
        self.phases.append(self.temp)


def scan_holdings(tasker: Tasker, reader: Reader, board: dict, *,
                  reviewed: dict[str, str] | None = None, saved_ids: dict[tuple[int, int], str] | None = None,
                  saved_facings: dict[tuple[int, int], str] | None = None,
                  board_summons: dict[tuple[int, int], str | None] | None = None,
                  areas: set[str] | None = None, rack_slots: list[int] | None = None,
                  known_summons: tuple[int, ...] = (), shop_view: dict | None = None,
                  keep_shop_open: bool = False, shop_frame=None, deployed=None, deploy_cap=None,
                  hand_slots: list[int] | None = None, ledger_ids: dict[str, str] | None = None,
                  lazy_view: bool = False) -> dict:
    """Read only the requested areas and restore the starting shop view."""
    areas = set(AREAS) if areas is None else areas
    if not areas or not areas <= set(AREAS):
        raise ValueError("Select at least one valid holdings area")
    start = perf_counter()
    request = HoldingsRead(tasker, reader, board, areas, rack_slots, known_summons,
                           shop_view, keep_shop_open, saved_ids, saved_facings, board_summons,
                           shop_frame, deployed, deploy_cap, lazy_view=lazy_view and "temp" not in areas, hand_slots=hand_slots)
    request.reviewed = reviewed
    reader.ledger_ids = ledger_ids or {}
    try:
        dispatch(request, "Holdings.Start", request.facts)
    finally:
        reader.ledger_ids = {}
    hand, field, temp = request.hand, request.field, request.temp
    shop_view, phases = request.view, request.phases
    if len({part["round"] for part in phases}) != 1:
        raise RuntimeError("Round changed during the holdings scan")
    if hand and (hand["stageId"] != board["stageId"] or field and hand["remaining"] != field["remaining"]):
        raise RuntimeError("The hand and board were read from different preparation states")
    return {"stageId": board["stageId"], "round": phases[0]["round"], "funds": phases[-1]["funds"],  # the balance lags a purchase
            "remaining": field["remaining"] if field else None,
            "hand": hand["slots"] if hand else None, "temp": temp["slots"] if temp else None,
            "rackOverflow": temp.get("overflow") if temp else None,
            "rackSlots": rack_slots, "handSlots": hand_slots,
            "shopView": shop_view,
            "board": field["pieces"] if field else None, "facingSource": field["facingSource"] if field else None,
            "unreadTiles": field["unreadTiles"] if field else [], "boardSource": "screen" if field else "track",
            "fieldIdentities": field.get("fieldIdentities", 0) if field else 0,
            "totalMs": round((perf_counter() - start) * 1000)}


def ledger_identity(track: Track, prior, row: dict, read: str, merged: bool = False) -> str:
    """Golden is ledger state. It never reverts. A promotion the ledger missed needs the detail panel, or a merge:
    a random gain can complete one, taking the other copies off the screen."""
    if (prior is None or read == prior.id or not track.same_but_golden(prior.id, read)
            or not track.gd.is_golden(prior.id) and (merged or row.get("source", "").startswith("details"))):
        return read
    return prior.id


def unconfirmed_promotions(track: Track, scan: dict) -> set[str]:
    """Slots read as elite where the ledger holds the normal copy; only the detail panel settles those."""
    seen = {f"hand:{row['screenSlot']}": row for row in scan["hand"] or ()}
    seen.update({f"board:{row['row']},{row['col']}": row for row in scan["board"] or ()})
    held = {**{f"hand:{i}": piece for i, piece in enumerate(track.hand) if piece},
            **{f"board:{key}": piece for key, piece in track.board.items()}}
    return {key for key, row in seen.items()
            if (prior := held.get(key)) and prior.kind == "chess" and row.get("id") not in (None, prior.id)
            and track.same_but_golden(prior.id, row["id"]) and not track.gd.is_golden(prior.id)
            and not row.get("source", "").startswith("details")}


def consume_worn_ingredients(track: Track, assigned: dict, grants) -> list[dict]:
    """A newly observed golden item can have used a copy worn by a surviving operator."""
    if not grants or track.unknown_rack or track.rack_overflow:
        return []
    ids, count = grants
    merges = []
    for normal in sorted(ids):
        if not track._item_mergeable(normal):
            continue
        item = track.gd.item(normal)
        golden = item.get("upgradeChessId") or item.get("goldenId")
        if golden in ids:  # The gift itself could have been golden.
            continue
        before = sum(loc["area"] != "equipped" or loc["holder"] not in assigned.values()
                     for loc in track._item_locs(golden))
        after = sum(p.kind == "item" and p.id == golden for p in assigned.values())
        if after <= before:
            continue
        ingredients = track._item_locs(normal)
        if (not ingredients or len(ingredients) >= track._need_item(normal)
                or any(loc["area"] != "equipped" or loc["holder"] not in assigned.values()
                       for loc in ingredients)):
            continue
        needed = track._need_item(normal) - len(ingredients)
        if needed > count:
            continue
        merges.append((normal, golden, ingredients, needed))
    if sum(needed for _, _, _, needed in merges) > count:
        return []
    changes = []
    for normal, golden, ingredients, _ in merges:
        for loc in ingredients:
            track._detach(loc)
            changes.append({"holder": loc["holder"].uid, "item": loc["piece"].uid,
                            "from": normal, "to": golden})
    return changes


def reconcile_holdings(track: Track, scan: dict, *, deploy_cap: int, lenient: bool = False,
                       item_grants: tuple[set[str], int] | None = None, recruit_grants: int = 0) -> dict:
    """Replace only the observed areas after their identities reconcile."""
    if scan["board"] is not None and (type(deploy_cap) is not int or deploy_cap < 0):
        raise ValueError("A verified deployment capacity is required")
    old = {**{f"hand:{i}": piece for i, piece in enumerate(track.hand) if piece is not None},
           **{f"temp:{i}": piece for i, piece in enumerate(track.temp[:TEMP]) if piece is not None},
           **{f"board:{key}": piece for key, piece in track.board.items()}}
    issues = []
    rows = {}
    for area, capacity in (("hand", HAND), ("temp", TEMP)):
        slots = scan[area]
        if slots is None:
            continue
        indices = scan.get("rackSlots" if area == "temp" else "handSlots") or list(range(capacity))
        if sorted(slot["screenSlot"] for slot in slots) != sorted(indices):
            issues.append(f"{area}: incomplete slot scan")
        for slot in slots:
            key = f"{area}:{slot['screenSlot']}"
            if slot["status"] == "occupied":
                rows[key] = ("item" if area == "temp" else slot.get("kind", "chess"), slot)
            elif slot["status"] != "empty":
                issues.append(f"{key}: occupancy could not be verified")

    if scan["unreadTiles"]:
        issues.append("board: some deployment tiles are uncalibrated")
    if scan["board"] is not None and scan["remaining"] != deploy_cap - sum(
            p.get("kind", "chess") == "chess" for p in scan["board"]):
        issues.append("board: observed occupants disagree with the deployment count")
    for piece in scan["board"] or []:
        key = f"board:{piece['row']},{piece['col']}"
        if key in rows or piece["facing"] not in {None, "UP", "RIGHT", "DOWN", "LEFT"}:
            issues.append(f"{key}: position or facing could not be verified")
        rows[key] = (piece.get("kind", "chess"), piece)

    identities = {key: (piece.kind, piece.id, None) for key, piece in old.items()
                  if scan[key.split(":", 1)[0]] is None}
    if scan["temp"] is not None and scan.get("rackSlots") is not None:
        identities.update({f"temp:{i}": (piece.kind, piece.id, None)
                           for i, piece in enumerate(track.temp[:TEMP]) if piece and i not in scan["rackSlots"]})
    if scan["hand"] is not None and scan.get("handSlots") is not None:
        identities.update({f"hand:{i}": (piece.kind, piece.id, None)
                           for i, piece in enumerate(track.hand) if piece and i not in scan["handSlots"]})
    inferred = []
    kept = []
    rnd = scan.get("round")
    reviewed = track.reviewed_slots(rnd) if rnd is not None else {}
    unresolved = []
    for key, (kind, row) in rows.items():
        candidates = set(row["candidateIds"])
        exact = row["id"]
        if (exact is None and key in old and old[key].kind == "token" and kind == "chess" and not candidates
                and not row.get("name")):
            # The detail panel of an occupied slot gave no readable name, and the tracker has a summoned unit in
            # that slot: keep it rather than leave the whole refresh, and every decision after it, unresolved.
            kind, exact = "token", old[key].id
            inferred.append(key)
        elif (exact is None and kind != "item" and key in old and old[key].kind == kind and old[key].id in candidates
                and (kind != "chess" or reviewed.get(key) == old[key].id)):
            exact = old[key].id
            inferred.append(key)
        lookup = {"chess": track.gd.chess, "item": track.gd.item, "token": track.gd.token}[kind]
        if exact is None or not lookup(exact):
            if not lenient:
                issues.append(f"{key}: exact identity unresolved")
                continue
            # An unidentified item still occupies its slot, without authorizing a drag.
            unresolved.append(key)
            if key in old and kind != "item":
                identities[key] = (old[key].kind, old[key].id, row.get("facing"))
            continue
        prior = old.get(key)
        # Copies of the old form gone from every slot: this one and at least one more, as a merge leaves them.
        merged = bool(prior) and sum(p.id == prior.id for p in old.values()) - sum(
            other["id"] == prior.id for _, other in rows.values()) - sum(
            identity[1] == prior.id for slot, identity in identities.items() if slot not in rows) >= 2
        # An equipment slot can refill with a different copy of the very same icon.
        if kind == "chess" and (held := ledger_identity(track, prior, row, exact, merged)) != exact:
            kept.append({"slot": key, "ledger": held, "read": exact, "source": row.get("source")})
            exact = held
        identities[key] = (kind, exact, row.get("facing"))
    pending = track.pending_recruits
    if scan["hand"] is not None and (pending or recruit_grants > track.hand.count(None)):
        remaining = track.recruits_after_scan(old.values(), identities.values(), recruit_grants)
        if all(f"hand:{i}" in identities for i in range(HAND)):
            pending = remaining
        elif pending and remaining:
            issues.append("hand: outstanding recruit has no resolved identity")
        else:
            pending = 0
    if issues:
        return {"applied": False, "issues": issues, "reusedIdentityAt": inferred}

    assigned = {key: old[key] for key, (kind, exact, _) in identities.items()
                if key in old and (old[key].kind, old[key].id) == (kind, exact)}
    unmatched = [piece for key, piece in old.items() if key not in assigned]
    for key, (kind, exact, _) in identities.items():
        if key in assigned:
            continue
        matching = [piece for piece in unmatched if (piece.kind, piece.id) == (kind, exact)]
        destinations = [other for other, identity in identities.items()
                        if other not in assigned and identity[:2] == (kind, exact)]
        if len(matching) == len(destinations) == 1:
            assigned[key] = matching[0]
            unmatched.remove(matching[0])
    # Match equipment returned to the rack by its observed ID. A new golden
    # operator never inherits items just because a normal copy disappeared.
    returned = [item for piece in unmatched if piece.kind == "chess" for item in piece.items]
    for key, (kind, exact, _) in identities.items():
        if kind == "item" and key not in assigned:
            matches = [item for item in returned if item.id == exact]
            if len(matches) == 1 and not any(p.kind == "item" and p.id == exact for p in unmatched):
                assigned[key] = matches[0]
                returned.remove(matches[0])

    # Equipment that leaves the ledger here was neither sold, merged nor seen back in the rack.
    dropped = [{"id": piece.id, "items": [item.id for item in piece.items if item in returned]}
               for piece in unmatched if piece.kind == "chess" and any(item in returned for item in piece.items)]

    token_owners = {}
    for key, (kind, exact, _) in identities.items():
        if kind != "token":
            continue
        owner_ids = (track.gd.token(exact) or {}).get("owners") or []
        owners = [owner for owner, (other_kind, other_id, _) in identities.items()
                  if other_kind == "chess" and other_id in owner_ids]
        if key in assigned and any(owner in assigned and assigned[owner].uid == assigned[key].owner
                                   for owner in owners):
            continue
        if len(owners) != 1:
            return {"applied": False, "issues": [f"{key}: summoned unit owner unresolved"],
                    "reusedIdentityAt": inferred}
        token_owners[key] = owners[0]
    created = []
    for key, (kind, exact, _) in identities.items():
        if key not in assigned and kind != "token":
            assigned[key] = track._new(kind, exact)
            created.append(key)
    for key, owner in token_owners.items():
        if key in assigned:
            assigned[key].owner = assigned[owner].uid
        else:
            assigned[key] = track._new("token", identities[key][1], owner=assigned[owner].uid)
            created.append(key)
    for key, (_, _, facing) in identities.items():
        # An observed unknown must clear the old direction so layout cannot skip that tile.
        if key.startswith("board:") and key in rows:
            assigned[key].dir = facing
    if rnd is not None:
        confirmed = {key for key, (kind, row) in rows.items()
                     if kind == "chess" and row.get("source") == "details" and row.get("id")}
        track.reviews = {piece: (key, piece.id) for key, piece in assigned.items()
                         if key in confirmed or reviewed.get(key) == piece.id}
    merges = []
    if scan["temp"] is not None and not scan.get("rackSlots") and not any(
            key.startswith("temp:") for key in unresolved):
        merges = consume_worn_ingredients(track, assigned, item_grants)
    track.pending_recruits = pending
    track.hand = [assigned.get(f"hand:{i}") for i in range(HAND)]
    track.temp = [assigned.get(f"temp:{i}") for i in range(TEMP)] + track.temp[TEMP:]
    if scan["temp"] is not None:
        for row in scan["temp"]:
            slot = row["screenSlot"]
            if f"temp:{slot}" in unresolved:
                track.unknown_rack.add(slot)
            else:
                track.unknown_rack.discard(slot)
        if scan.get("rackOverflow") is not None:
            track.rack_overflow = bool(scan["rackOverflow"] and track._handslot("item") < 0)
    if scan["board"] is not None:
        track.board = {key.split(":", 1)[1]: assigned[key] for key in identities if key.startswith("board:")}
    return {"applied": True, "issues": [], "reusedIdentityAt": inferred, "newPiecesAt": created,
            "missing": [f"{piece.kind}:{piece.id}" for piece in unmatched], "kept": kept, "unresolved": unresolved,
            "droppedItems": dropped, "mergedEquipment": merges}
