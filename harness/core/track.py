"""Read-only positions from Core and the detail samples collected on screen."""

from copy import deepcopy
from dataclasses import dataclass, replace
from types import MappingProxyType

from ..catalog import GameData
from .actions import HAND, TEMP

AREAS = ("hand", "temp", "board")


@dataclass(frozen=True)
class DetailReview:
    key: str
    id: str
    name: str | None
    stage: str | None
    appearance: bytes | None
    relocated: bool = False
    requires_match: bool = False


def _slot_key(loc):
    return f"{loc['area']}:{loc.get('key', loc.get('idx'))}"


def position(loc):
    """The address of a visible piece at the time of the device input."""
    if loc["area"] == "board":
        row, col = map(int, loc["key"].split(","))
        return {"row": row, "col": col}
    return {"area": loc["area"], "slot": loc["idx"]}


@dataclass(frozen=True, slots=True)
class Piece:
    uid: int | None
    kind: str
    id: str | None
    items: tuple = ()
    owner: int | None = None
    count: int = 1
    dir: str | None = None

    @classmethod
    def read(cls, row):
        if row is None:
            return None
        if row.get("occupied") and not row.get("id"):
            return cls(None, "unknown", None)
        items = tuple(cls(uid, "item", key)
                      for uid, key in zip(row.get("itemUids", ()), row.get("items", ()), strict=True))
        return cls(row["uid"], row["kind"], row["id"], items, row.get("ownerUid"),
                   row.get("count") or 1, row.get("dir"))


class Track:
    def __init__(self, gd: GameData, session=None):
        self.gd = gd
        self.session = session
        self.review_round = None
        self.reviews: dict[str, DetailReview] = {}
        self._bounty_picks: dict[tuple[int, str], dict] = {}

    @property
    def _own(self):
        return self.session.view()["state"]["self"] if self.session else {}

    @property
    def hand(self):
        return tuple(map(Piece.read, self._own.get("hand", (None,) * HAND)))

    @property
    def temp(self):
        return tuple(map(Piece.read, self._own.get("temp", (None,) * TEMP)))

    @property
    def board(self):
        return MappingProxyType({f"{p['row']},{p['col']}": Piece.read(p) for p in self._own.get("board", ())})

    def record_bounty(self, receipt: dict, *, selection_id: str = "bounty-draft") -> None:
        """Record a confirmed pick. Personal choices should supply their own selection ID."""
        round_number = receipt.get("round")
        after = receipt.get("after") or {}
        card = receipt.get("card") or {}
        enemy, count, rounds = (card.get(key) for key in ("enemyKey", "count", "rounds"))
        card_id = card.get("id")
        returned = after.get("screen") == "preparation" and after.get("round") == round_number
        if (type(round_number) is not int or round_number < 1 or not (returned or receipt.get("submitted") is True)
                or card.get("kind") != "bounty"
                or not isinstance(card_id, str) or not card_id or not self.gd.enemy(enemy)
                or type(count) is not int or not 1 <= count <= 20
                or type(rounds) is not int or not 1 <= rounds <= 99
                or not isinstance(selection_id, str) or not selection_id):
            raise ValueError("A confirmed bounty pick with an enemy, count and duration is required")
        key = (round_number, selection_id)
        picked = {"id": card_id, "enemyKey": enemy, "count": count, "rounds": rounds}
        if key in self._bounty_picks and self._bounty_picks[key] != picked:
            raise ValueError("A different bounty has already been recorded for this selection")
        self._bounty_picks[key] = picked

    def active_bounties(self, round_number: int) -> list[dict]:
        """Return the active cards in previewFromKinds input shape and pick order."""
        if type(round_number) is not int or round_number < 1:
            raise ValueError("A positive battle round is required")
        return [{"card": {"enemyKey": card["enemyKey"], "count": card["count"]}}
                for (start, _), card in self._bounty_picks.items()
                if start <= round_number < start + card["rounds"]]

    # ---------- basics ----------
    def same_but_golden(self, a, b):
        """Whether two IDs are the normal and golden forms of one operator or equipment."""
        if self.gd.chess(a):
            return self.gd.base_id_of(a) == self.gd.base_id_of(b)
        return any((self.gd.item(x) or {}).get(key) == y for x, y in ((a, b), (b, a))
                   for key in ("upgradeChessId", "goldenId"))

    def reviewed_slots(self, rnd):
        if self.review_round != rnd:
            self.reviews.clear()
            self.review_round = rnd
        # A movement receipt predicts a destination. It cannot resolve ambiguous OCR there.
        return {key: review.id for key, review in self.valid_reviews().items()
                if not review.relocated and not review.requires_match}

    def _review_at(self, loc):
        review = self.reviews.get(_slot_key(loc))
        if review and review.id == loc["piece"].id:
            return review

    def valid_reviews(self):
        return {review.key: review for loc in self._chess_locs() if (review := self._review_at(loc))}

    def follow_reviews(self, before):
        """Move visual samples with the same Core piece. A new location requires a fresh match."""
        if not self.reviews:
            return
        samples = {}
        for area in ("hand", "board"):
            for i, p in enumerate(before.get(area, ())):
                if not p or p.get("kind") != "chess":
                    continue
                key = f"hand:{i}" if area == "hand" else f"board:{p['row']},{p['col']}"
                review = self.reviews.get(key)
                if review and review.id == p["id"]:
                    samples[p["uid"]] = review, p.get("dir")
        self.reviews.clear()
        for loc in self._chess_locs():
            piece, key = loc["piece"], _slot_key(loc)
            if piece.uid not in samples:
                continue
            review, facing = samples[piece.uid]
            if (key, piece.id, piece.dir) == (review.key, review.id, facing):
                self.reviews[key] = review
            elif (review.appearance and review.name
                  and piece.id in (review.id, self.gd.golden_id_of(review.id))):
                self.reviews[key] = replace(review, key=key, id=piece.id, relocated=True)

    def _all_chess(self):
        return [loc["piece"] for loc in self._chess_locs()]

    def _chess_locs(self):
        for area, row in (("hand", self.hand), ("temp", self.temp)):
            for i, piece in enumerate(row):
                if piece and piece.kind == "chess":
                    yield {"area": area, "idx": i, "piece": piece}
        for key, piece in self.board.items():
            if piece.kind == "chess":
                yield {"area": "board", "key": key, "piece": piece}

    def item_count(self, item_id):
        return sum(p.id == item_id for p in (*self.hand, *self.temp) if p and p.kind == "item") + sum(
            item.id == item_id for p in self._all_chess() for item in p.items)

    # ---------- device positions ----------
    def at(self, address):
        if "row" in address:
            return self.board.get(f"{address['row']},{address['col']}")
        return (self.hand if address["area"] == "hand" else self.temp)[address["slot"]]

    def _loc_by_uid(self, uid):
        if uid is None:
            return None
        for area, row in (("hand", self.hand), ("temp", self.temp[:TEMP])):
            for i, p in enumerate(row):
                if p is not None and p.uid == uid:
                    return {"area": area, "idx": i, "piece": p}
        for k, p in self.board.items():
            if p.uid == uid:
                return {"area": "board", "key": k, "piece": p}
        return None

    def move_position(self):
        """Screen positions for the move-cycle check."""
        return {"hand": [i for i, p in enumerate(self.hand) if p],
                "board": {tile: p.dir for tile, p in self.board.items()}}

    def has_pieces(self):
        return any(any(self._own.get(area, ())) for area in AREAS)

    def deployed_chess_count(self) -> int:
        return sum(piece.kind == "chess" for piece in self.board.values())

    def withdraw_slot(self, uid: int) -> int:
        """The rightmost slot available once the withdrawn owner's summons leave."""
        loc = self._loc_by_uid(uid)
        hand = self.hand
        if loc and loc["piece"].kind == "token":
            token = loc["piece"]
            for i, p in enumerate(hand):
                if p and p.kind == "token" and p.id == token.id and p.owner == token.owner:
                    return i
        return next((i for i in reversed(range(len(hand)))
                     if hand[i] is None or (hand[i].kind == "token" and hand[i].owner == uid)), -1)

    def to_screen(self, *, include_overflow: bool = False) -> dict:
        """Policy and device code annotate their own copy, never the session view."""
        own = self._own
        rack = own.get("temp", [None] * TEMP)
        rows = {"hand": own.get("hand", [None] * HAND),
                "temp": rack if include_overflow else rack[:TEMP],
                "board": sorted(own.get("board", ()), key=lambda p: (-p["row"], p["col"]))}
        return {"self": deepcopy(rows), "hidden_temp": max(0, len(rack) - TEMP)}
