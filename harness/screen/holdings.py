"""Scan all visible holdings at the preparation anchor and reconcile bookkeeping."""

from dataclasses import replace
from time import perf_counter

from maa.tasker import Tasker

from ..core.errors import HoldingsFundsChanged
from ..core.track import AREAS, HAND, TEMP, DetailReview, Track
from .board.field import ReviewHints, deployment_rows, field_observation, recognizer
from .board_read import inspect_board_positions, read_board_tiles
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
                 lazy_view=False):
        self.tasker, self.reader, self.board = tasker, reader, board
        # A lazy scan leaves the shop folded. The next command that needs it opens it (Prep.OpenCollapsed).
        self.lazy_view = lazy_view
        self.reviewed = None
        self.hand_slots = None
        self.reuse = {}
        self.bench_rows = []
        self.missing_hand = None
        self.board_patch = None
        self.reused = {}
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
        # The bench has separate calibration on boss maps. Never use ordinary board tiles there.
        field = board.get("deployField", "normal")
        self.normal_field = field == "normal"
        read_bench = field in ("bossLeft", "bossRight") and "hand" in areas
        self.facts.update(boardView=bool(areas & {"board", "hand"}),
                          shopFrame=shop_frame is not None, shopFrameReadable=self.normal_field or read_bench,
                          summons=bool(("hand" in areas and summons) or ("board" in areas and board_summons)),
                          collapsed=bool(view and not view["expanded"]),
                          expanded=bool(view and view["expanded"]),
                          restore=bool(not lazy_view and (keep_open or (view and view["expanded"]))))

    def io_shop_frame(self, view, params):
        """Decode both areas on the same immutable preparation image, without device input."""
        self.facts["frameComplete"] = False
        model = recognizer()
        if model is None or type(self.deployed) is not int or type(self.deploy_cap) is not int:
            return
        stage = self.board["stageId"]
        hud = dict(round=self.view["round"], funds=self.view["funds"], stageId=stage,
                   remaining=self.deploy_cap - self.deployed)
        if self.facts["board"] and self.normal_field:
            self.field = self._shop_board(model, stage, view, params, hud)
            self.facts["board"] = self.field is None
        if self.facts["board"] and self.board_patch is None:
            # A full board scan can correct the expanded view's deployment
            # count. Decode the bench on that same frame with its own HUD.
            return
        if self.facts["hand"]:
            slots = bench_matches(self.reader, self.shop_frame, view=view, reviewed=self.reviewed,
                                  field=self.board.get("deployField", "normal"))
            selected = list(range(HAND)) if self.hand_slots is None else self.hand_slots
            visible = [row for row in slots if row["screenSlot"] in selected]
            found = {row["screenSlot"]: row for row in visible}
            if len(found) != len(visible):
                return  # Duplicate slot evidence cannot establish a partial read.
            if "hand" in self.reuse and self.hand_slots is None:
                # Reuse only exact matches from this frame. An absent prediction
                # is unresolved, never an empty slot.
                saved = self.reuse["hand"]
                same = [i for i, row in found.items()
                        if (row["status"] == "empty" and saved[i] is None
                            or row.get("id") and row["id"] == saved[i])]
                if same:
                    self.reused["hand"] = sorted(same)
                    selected = self.hand_slots = sorted(set(selected).difference(same))
            self.missing_hand = [i for i in selected if i not in found]
            self.bench_rows = [found[i] for i in selected if i in found]
            if not self.missing_hand:
                self.hand = dict(hud, slots=self.bench_rows) if selected else None
                self.facts["hand"] = False
            elif "hand" not in self.reuse:
                self.bench_rows, self.missing_hand = [], None
        # The collapsed view only needs to resolve areas missing from this frame.
        self.facts["frameComplete"] = not (self.facts["board"] or self.facts["hand"])

    def _shop_board(self, model, stage, view, params, hud):
        geometry = self.board["views"].get(view)
        if not geometry or not (model.is_validated(stage) or stage in params["assistStages"]):
            return None
        tiles = deployment_tiles(self.reader.stages[stage], "normal")
        points = {(r, c): tile_point(self.board, r, c, view_name=view)
                  for r, c, *_ in geometry["groundCenters"] if (r, c) in tiles}
        rows = deployment_rows(model, self.reader, self.shop_frame, stage, points, params, view=view)
        result = field_observation(model, self.reader, self.shop_frame, stage, points,
                                   self.saved_ids or {}, self.deployed, params, self.saved_facings,
                                   view=view, reviewed=self.reviewed, board=self.board, rows=rows)
        if result is None:
            return None
        facings, pieces = result
        if len(pieces) != self.deployed:
            # A complete occupancy map permits targeted details. A displaced
            # operator, missing tile, or ambiguous facing needs the normal scan.
            if ("board" not in self.reuse or not pieces or self.deployed - len(pieces) > 2
                    or points.keys() != tiles
                    or len(facings) != self.deployed or any(direction is None for direction in facings.values())
                    or any(row.get("fusedFrames") for row in rows)):
                return None
            from .board.field import deployment_count
            if deployment_count(rows, points, self.deploy_cap, occupancy=params["occupancy"]) == self.deployed:
                self.board_patch = (hud, facings, pieces)
            return None
        return dict(hud, pieces=list(pieces.values()), fieldIdentities=len(pieces),
                    facingSource="field", unreadTiles=[])

    def _inspect_missing(self):
        hud, facings, pieces = self.board_patch
        missing = sorted(facings.keys() - pieces.keys())
        details = inspect_board_positions(self.tasker, self.reader, self.board, missing,
                                          (hud["round"], hud["funds"], hud["remaining"]))
        if any(not details.get(tile) or details[tile].get("kind", "chess") != "chess"
               or not details[tile].get("id") for tile in missing):
            return None
        observed = [dict(details[tile], row=tile[0], col=tile[1], facing=facings[tile], source="details")
                    for tile in missing]
        return dict(hud, pieces=[*pieces.values(), *observed], fieldIdentities=len(pieces),
                    facingSource="field", unreadTiles=[], inspectedTiles=missing)

    def io_view(self, expanded):
        transition = set_shop_open(self.tasker, expanded)
        self.shop_frame = None
        self.view = transition["after"]
        self.phases.append(self.view)
        self.facts.update(expanded=expanded, collapsed=not expanded,
                          restore=not self.lazy_view and (self.facts["restore"] or transition["clicked"]))

    def io_hand(self):
        indices = self.missing_hand if self.missing_hand is not None else self.hand_slots
        self.hand = read_hand(self.tasker, self.reader, indices=indices, skip_bare=True, known_summons=self.summons,
                              bare=self.bare, reviewed=self.reviewed)
        if self.bench_rows:
            self.hand["slots"] = sorted(self.bench_rows + self.hand["slots"], key=lambda row: row["screenSlot"])
        self.phases.append(self.hand)

    def io_board(self):
        if self.board_patch:
            self.field = self._inspect_missing()
            if self.field is not None:
                self.phases.append(self.field)
                return
        self.field = read_board_tiles(self.tasker, self.reader, self.board,
                                      saved_ids=self.saved_ids, saved_facings=self.saved_facings, reviewed=self.reviewed,
                                      board_summons=self.board_summons, include_hand=self.facts["hand"])
        self.bare = self.field.get("bare")
        self.phases.append(self.field)

    def io_items(self):
        hud = (self.view["round"], self.view["funds"]) if self.facts["expanded"] else None
        self.temp = read_equipment_slots(self.tasker, self.reader, self.rack_slots, skip_bare=True, expanded_hud=hud,
                                         shop_frame=self.shop_frame, field=self.board.get("deployField", "normal"))
        self.phases.append(self.temp)


def review_hints(track, rnd, stage, unchanged, *, force=False, reused=()):
    previous = {}
    if stage and track.review_round in (rnd - 1, rnd):
        for key, review in track.valid_reviews().items():
            if force or track.review_round != rnd:
                eligible = key.partition(":")[0] in unchanged
            else:
                eligible = review.relocated or review.requires_match
            if eligible and review.stage == stage:
                previous[key] = review
    if force:
        # A resume scan may use the sample, never an old ID to settle ambiguous OCR.
        track.reviews.clear()
    # Expire old IDs before reconciliation. An ambiguous panel cannot confirm a previous round's guess.
    carried = {piece: replace(review, requires_match=True) for piece, review in track.reviews.items()
               if review.key.partition(":")[0] in reused and previous.get(review.key) is review and review.appearance}
    hints = ReviewHints(track.reviewed_slots(rnd), previous)
    track.reviews.update(carried)
    # A model downgrade requires corroboration against a trusted, unchanged tile.
    hints.golden_bases = {tuple(map(int, key.split(","))): track.gd.base_id_of(piece.id)
                          for key, piece in track.board.items()
                          if piece.kind == "chess" and track.gd.is_golden(piece.id)}
    return hints


def scan_holdings(tasker: Tasker, reader: Reader, board: dict, *,
                  reviewed: ReviewHints | dict[str, str] | None = None, saved_ids: dict[tuple[int, int], str] | None = None,
                  saved_facings: dict[tuple[int, int], str] | None = None,
                  board_summons: dict[tuple[int, int], str | None] | None = None,
                  areas: set[str] | None = None, rack_slots: list[int] | None = None,
                  hand_slots: list[int] | None = None, known_summons: tuple[int, ...] = (), shop_view: dict | None = None,
                  keep_shop_open: bool = False, shop_frame=None, deployed=None, deploy_cap=None,
                  lazy_view: bool = False, reuse: dict | None = None, ledger_ids: dict | None = None) -> dict:
    """Read only the requested areas and restore the starting shop view."""
    areas = set(AREAS) if areas is None else areas
    if not areas or not areas <= set(AREAS):
        raise ValueError("Select at least one valid holdings area")
    start = perf_counter()
    request = HoldingsRead(tasker, reader, board, areas, rack_slots, known_summons,
                           shop_view, keep_shop_open, saved_ids, saved_facings, board_summons,
                           shop_frame, deployed, deploy_cap, lazy_view=lazy_view and "temp" not in areas)
    request.reviewed = reviewed
    request.hand_slots = hand_slots
    request.reuse = reuse or {}
    reader.ledger_ids = ledger_ids or {}
    try:
        dispatch(request, "Holdings.Start", request.facts)
    finally:
        reader.ledger_ids = {}
    hand, field, temp = request.hand, request.field, request.temp
    shop_view, phases = request.view, request.phases
    if len({part["round"] for part in phases}) != 1:
        raise RuntimeError("Round changed during the holdings scan")
    if len({part["funds"] for part in phases}) != 1:
        raise HoldingsFundsChanged("Funds changed during the holdings scan")
    if hand and (hand["stageId"] != board["stageId"] or field and hand["remaining"] != field["remaining"]):
        raise RuntimeError("The hand and board were read from different preparation states")
    board_tiles = None
    if field and "board" in request.reuse and not field["unreadTiles"]:
        # Scope the update by actual occupied coordinates, including disappearances
        # and new destinations outside a predicted merge pair.
        before = request.reuse["board"]
        seen = {(p["row"], p["col"]): p for p in field["pieces"]}
        same = {key for key, p in seen.items() if p.get("id") and p.get("facing")
                and (p["id"], p["facing"]) == before.get(key) and p.get("source") not in ("details", "previousReview")}
        if same and len(seen) == len(field["pieces"]):
            request.reused["board"] = sorted(same)
            board_tiles = sorted((before.keys() | seen.keys()) - same)
            field["pieces"] = [seen[key] for key in board_tiles if key in seen]
    return {"stageId": board["stageId"], "round": phases[0]["round"], "funds": phases[0]["funds"],
            "remaining": field["remaining"] if field else hand["remaining"] if hand else None,
            "hand": hand["slots"] if hand else None, "temp": temp["slots"] if temp else None,
            "rackSlots": rack_slots, "handSlots": request.hand_slots, "boardTiles": board_tiles,
            "reusedSlots": request.reused, "inspectedTiles": field.get("inspectedTiles") if field else None,
            "shopView": shop_view,
            "board": field["pieces"] if field else None, "facingSource": field["facingSource"] if field else None,
            "unreadTiles": field["unreadTiles"] if field else [], "boardSource": "screen" if field else "track",
            "fieldIdentities": field.get("fieldIdentities", 0) if field else 0,
            "totalMs": round((perf_counter() - start) * 1000)}


def ledger_identity(track: Track, prior, row: dict, read: str) -> str:
    """Allow a refilled slot to change grade on a clear icon or corroborated detail read."""
    if (prior is None or read == prior.id or not track.same_but_golden(prior.id, read)
            or prior.kind == "item" and row.get("source") in ("details+icon", "rack_icon")
            or not track.gd.is_golden(prior.id) and row.get("source", "").startswith("details")):
        return read
    return prior.id


def hand_level_agrees(track: Track, prior, row: dict) -> bool:
    """The panel and ledger must agree on the operator, slot and unique level."""
    level = row.get("levelHint")
    if (row.get("source") != "details" or type(level) is not int or not row.get("name")
            or row.get("baseId") != track.gd.base_id_of(prior.id)):
        return False
    matches = {cid for cid in row["candidateIds"]
               if (track.gd.chess(cid) or {}).get("status", {}).get("level") == level}
    return matches == {prior.id}


def reconcile_holdings(track: Track, scan: dict, *, deploy_cap: int, hints: ReviewHints | None = None) -> dict:
    """Replace only the observed areas after their identities reconcile."""
    if scan["board"] is not None and (type(deploy_cap) is not int or deploy_cap < 0):
        raise ValueError("A verified deployment capacity is required")
    old = {**{f"hand:{i}": piece for i, piece in enumerate(track.hand) if piece is not None},
           **{f"temp:{i}": piece for i, piece in enumerate(track.temp[:TEMP]) if piece is not None},
           **{f"board:{key}": piece for key, piece in track.board.items()}}
    issues = []
    rows = {}
    partial = {}
    for area, capacity in (("hand", HAND), ("temp", TEMP)):
        slots = scan[area]
        if slots is None:
            continue
        indices = scan.get("rackSlots" if area == "temp" else "handSlots")
        if indices is None:
            indices = range(capacity)
        elif (not indices or any(type(i) is not int or not 0 <= i < capacity for i in indices)
              or len(set(indices)) != len(indices)):
            issues.append(f"{area}: invalid slot selection")
            continue
        else:
            partial[area] = {f"{area}:{i}" for i in indices}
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
    retained_count = 0
    if scan["board"] is not None and scan.get("boardTiles") is not None:
        keys = {f"board:{r},{c}" for r, c in scan["boardTiles"]}
        partial["board"] = keys
        if len(keys) != len(scan["boardTiles"]) or any(
                f"board:{p['row']},{p['col']}" not in keys for p in scan["board"]):
            issues.append("board: invalid tile selection")
        retained_count = sum(p.kind == "chess" and f"board:{k}" not in keys for k, p in track.board.items())
    if scan["board"] is not None and scan["remaining"] != deploy_cap - retained_count - sum(
            p.get("kind", "chess") == "chess" for p in scan["board"]):
        issues.append("board: observed occupants disagree with the deployment count")
    for piece in scan["board"] or []:
        key = f"board:{piece['row']},{piece['col']}"
        if key in rows or piece["facing"] not in {None, "UP", "RIGHT", "DOWN", "LEFT"}:
            issues.append(f"{key}: position or facing could not be verified")
        rows[key] = (piece.get("kind", "chess"), piece)

    identities = {}
    for key, piece in old.items():
        area = key.partition(":")[0]
        if scan[area] is None or area in partial and key not in partial[area]:
            identities[key] = (piece.kind, piece.id, None)
    inferred = []
    kept = []
    rnd = scan.get("round")
    reviewed = track.reviewed_slots(rnd) if rnd is not None else {}
    for key, (kind, row) in rows.items():
        candidates = set(row["candidateIds"])
        exact = row["id"]
        if (exact is None and key in old and old[key].kind == "token" and kind == "chess" and not candidates
                and not row.get("name")):
            # The detail panel of an occupied slot gave no readable name, and the tracker has a summoned unit in
            # that slot: keep it rather than leave the whole refresh, and every decision after it, unresolved.
            kind, exact = "token", old[key].id
            inferred.append(key)
        elif (exact is None and key in old and old[key].kind == kind and old[key].id in candidates
                and (kind != "chess" or reviewed.get(key) == old[key].id
                     or key.startswith("hand:") and hand_level_agrees(track, old[key], row))):
            exact = old[key].id
            inferred.append(key)
        lookup = {"chess": track.gd.chess, "item": track.gd.item, "token": track.gd.token}[kind]
        if exact is None or not lookup(exact):
            issues.append(f"{key}: exact identity unresolved")
            continue
        if kind != "token" and (held := ledger_identity(track, old.get(key), row, exact)) != exact:
            kept.append({"slot": key, "ledger": held, "read": exact, "source": row.get("source")})
            exact = held
        identities[key] = (kind, exact, row.get("facing"))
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
        # A partial read (for example equipment only) must not drop pending moves elsewhere.
        valid = track.valid_reviews()
        retained = {piece: valid[key] for key, piece in assigned.items()
                    if key in valid and old.get(key) is piece}
        if hints:
            # Carry the original sample through a skipped slot. It still needs
            # a fresh appearance match before it can resolve an ambiguous ID.
            for key, review in hints.previous.items():
                if (key not in rows and key not in valid and key in assigned
                        and old.get(key) is assigned[key] and review.appearance):
                    retained[assigned[key]] = replace(review, requires_match=True)
        for key, (kind, row) in rows.items():
            if kind != "chess" or not row.get("id"):
                continue
            if row.get("source") == "details":
                sample = hints.samples.get(key) if hints else None
                retained[assigned[key]] = DetailReview(key, row["id"], row.get("name"), scan.get("stageId"), sample)
            elif row.get("source") == "previousReview" and hints:
                # Always compare with the original detail frame, never a drifting sequence of guesses.
                retained[assigned[key]] = replace(hints.previous[key], requires_match=False)
                inferred.append(key)
        track.reviews = retained
    track.hand = [assigned.get(f"hand:{i}") for i in range(HAND)]
    track.temp = [assigned.get(f"temp:{i}") for i in range(TEMP)] + track.temp[TEMP:]
    if scan["board"] is not None:
        track.board = {key.split(":", 1)[1]: assigned[key] for key in identities if key.startswith("board:")}
    return {"applied": True, "issues": [], "reusedIdentityAt": inferred, "newPiecesAt": created,
            "missing": [f"{piece.kind}:{piece.id}" for piece in unmatched], "kept": kept, "droppedItems": dropped}
