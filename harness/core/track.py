"""Device-facing positions, identities and visual reviews of the Core projection."""

from dataclasses import dataclass, field, replace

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


@dataclass(eq=False)
class Piece:
    uid: int
    kind: str  # 'chess' | 'item' | 'token'
    id: str
    items: list = field(default_factory=list)  # equipped items (chess)
    owner: object = None  # token: owning chess uid
    count: int = 1  # token stack size (not on the ScreenState)
    dir: str | None = "RIGHT"
    bought: int = 0  # the round we got it (legacy's keepFresh guard reads boughtRound); 0 = unknown / earlier


def rightmost_free(arr) -> int:
    """engine freeSlot: the highest index that is empty, or -1."""
    for i in range(len(arr) - 1, -1, -1):
        if arr[i] is None:
            return i
    return -1


class Track:
    def __init__(self, gd: GameData):
        self.gd = gd
        self.hand = [None] * HAND
        self.temp = [None] * TEMP  # temp[:5] is the visible equipment row; temp[5:] the hidden queue
        self.board: dict = {}  # 'r,c' -> Piece; dict order = JS Map order
        self._uid = 0
        # Exact identities read from details are valid only for this piece at this
        # location and round. Restored samples must match the live sprite first.
        self.review_round = None
        self.reviews = {}
        self._bounty_picks: dict[tuple[int, str], dict] = {}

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
        piece = loc["piece"]
        review = self.reviews.get(piece)
        if review and review.id == piece.id and review.key == _slot_key(loc):
            return review

    def valid_reviews(self):
        """A review belongs to one specific piece, position and variant."""
        return {review.key: review for loc in self._chess_locs() if (review := self._review_at(loc))}

    def _carry_review(self, piece, review):
        """Use the final visible slot, including the actual return slot of a displaced piece."""
        if not review or not review.appearance or not review.name:
            return
        if piece.id != review.id and self.gd.golden_id_of(review.id) != piece.id:
            return
        loc = self._loc_by_uid(piece.uid)
        if loc and loc["area"] in ("hand", "board") and loc["piece"] is piece:
            self.reviews[piece] = replace(review, key=_slot_key(loc), id=piece.id, relocated=True)

    def _new(self, kind, pid, **kw) -> Piece:
        self._uid += 1
        return Piece(self._uid, kind, pid, **kw)

    def _board_sorted(self):
        """reading order (privateView / boardOrder): row desc, col asc."""
        out = []
        for k, p in self.board.items():
            r, c = (int(x) for x in k.split(","))
            out.append((r, c, k, p))
        out.sort(key=lambda t: (-t[0], t[1]))
        return out

    def _all_chess(self):
        """engine allChess: board (reading order), hand, temp."""
        out = [p for _, _, _, p in self._board_sorted() if p.kind == "chess"]
        out += [p for p in self.hand if p is not None and p.kind == "chess"]
        out += [p for p in self.temp if p is not None and p.kind == "chess"]
        return out

    def _chess_locs(self):
        """engine _chessLocations: temp (all indices), hand, board (reading order)."""
        out = []
        for i, p in enumerate(self.temp):
            if p is not None and p.kind == "chess":
                out.append({"area": "temp", "idx": i, "piece": p})
        for i, p in enumerate(self.hand):
            if p is not None and p.kind == "chess":
                out.append({"area": "hand", "idx": i, "piece": p})
        for _, _, k, p in self._board_sorted():
            if p.kind == "chess":
                out.append({"area": "board", "key": k, "piece": p})
        return out

    def _item_locs(self, pid):
        """engine _itemLocations: temp (all), hand, equipped (holders in allChess order)."""
        out = []
        for i, p in enumerate(self.temp):
            if p is not None and p.kind == "item" and p.id == pid:
                out.append({"area": "temp", "idx": i, "piece": p})
        for i, p in enumerate(self.hand):
            if p is not None and p.kind == "item" and p.id == pid:
                out.append({"area": "hand", "idx": i, "piece": p})
        for h in self._all_chess():
            for it in h.items:
                if it.id == pid:
                    out.append({"area": "equipped", "holder": h, "piece": it})
        return out

    def install_projection(self, view):
        """Refresh the visual cache from Core, including any UIDs moved out of overflow."""
        own = view["state"]["self"]
        pieces = [p for p in (*self.hand, *self.temp, *self.board.values()) if p]
        known = {p.uid: p for p in pieces + [item for p in pieces for item in p.items]}

        reviews = {p.uid: (p, r) for p, r in self.reviews.items() if p in pieces}

        def decode(row):
            if not row:
                return None
            uid = row["uid"]
            old = known.get(uid)
            items = [known[i] if i in known and known[i].id == key else Piece(i, "item", key)
                     for i, key in zip(row.get("itemUids", ()), row.get("items", ()), strict=True)]
            count, owner = row.get("count") or 1, row.get("ownerUid")
            if (old and old.id == row["id"] and old.items == items and old.count == count
                    and old.owner == owner and (not row.get("dir") or row["dir"] == old.dir)):
                return old
            return Piece(uid, row["kind"], row["id"], items=items, owner=owner, count=count,
                         dir=row.get("dir"), bought=row.get("boughtRound") or 0)

        # An unidentified occupant is a reason to read the area, never an empty slot.
        for area in AREAS:
            rows = own.get(area)
            if rows is None or any(p and "uid" not in p for p in rows):
                continue
            if area == "board":
                self.board = {f"{p['row']},{p['col']}": decode(p) for p in rows}
            else:
                setattr(self, area, [decode(p) for p in rows])
        self._uid = max(self._uid, view["highWater"])
        self.reviews = {}
        for loc in self._chess_locs():
            piece = loc["piece"]
            if piece.uid in reviews:
                old, review = reviews[piece.uid]
                if piece.id == old.id and piece.dir == old.dir and review.key == _slot_key(loc):
                    self.reviews[piece] = review
                else:
                    self._carry_review(piece, review)

    # ---------- device positions ----------
    def _loc_by_uid(self, uid):
        for area, row in (("hand", self.hand), ("temp", self.temp[:TEMP])):
            for i, p in enumerate(row):
                if p is not None and p.uid == uid:
                    return {"area": area, "idx": i, "piece": p}
        for k, p in self.board.items():
            if p.uid == uid:
                return {"area": "board", "key": k, "piece": p}
        return None

    def move_position(self):
        """Stable ledger position independent of board insertion order."""
        def slots(row):
            return [[p.uid, p.count] if p else None for p in row]

        return {"hand": slots(self.hand), "temp": slots(self.temp),
                "board": {tile: [p.uid, p.dir] for tile, p in self.board.items()}}

    def deployed_chess_count(self) -> int:
        return sum(piece.kind == "chess" for piece in self.board.values())

    def withdraw_slot(self, uid: int) -> int:
        """The rightmost slot available once the withdrawn owner's summons leave."""
        loc = self._loc_by_uid(uid)
        if loc and loc["piece"].kind == "token":
            token = loc["piece"]
            return next((i for i, p in enumerate(self.hand)
                         if p and p.kind == "token" and p.id == token.id and p.owner == token.owner),
                        rightmost_free(self.hand))
        return next((i for i in range(len(self.hand) - 1, -1, -1)
                     if self.hand[i] is None or (self.hand[i].kind == "token" and self.hand[i].owner == uid)), -1)

    # ---------- calibration and views ----------
    def calibrate(self, screen: dict):
        """Reset from a read ScreenState (prep start, and after a card or reward pick the harness re-reads)."""
        S = screen["self"]
        self.reviews.clear()
        self.review_round = None
        self.hand = [None] * HAND
        self.temp = [None] * TEMP
        self.board = {}
        for i, p in enumerate((S.get("hand") or [])[:HAND]):
            if p:
                self.hand[i] = self._from_screen(p)
        for i, p in enumerate((S.get("temp") or [])[:TEMP]):
            if p:
                self.temp[i] = self._from_screen(p)
        for p in S.get("board") or []:
            if p:
                self.board[f"{p['row']},{p['col']}"] = self._from_screen(p, dir_=p.get("dir"))
        # a summon's owner: the one chess piece on the board or in the hand whose token list names it (unique, else none)
        chess = self._all_chess()
        for p in self.hand + list(self.board.values()):
            if p is None or p.kind != "token":
                continue
            names = (self.gd.token(p.id) or {}).get("owners") or []
            cand = [o for o in chess if o.id in names]
            p.owner = cand[0].uid if len(cand) == 1 else None

    def _from_screen(self, p, dir_=None):
        kind = p["kind"]
        items = [self._new("item", x) for x in (p.get("items") or [])] if kind == "chess" else []
        q = self._new(kind, p["id"], items=items)
        if dir_:
            q.dir = dir_
        return q

    def to_screen(self, *, include_overflow: bool = False, identities=False) -> dict:
        """The tracker's holdings in ScreenState form (self.hand / self.temp / self.board), uids are the harness's own
        (the screen shows none). The hidden overflow queue is not on the screen: its size is reported as hidden_temp."""
        def pc(p, row=None, col=None, dir_=None):
            if p is None:
                return None
            d = {"uid": p.uid, "kind": p.kind, "id": p.id, "items": [it.id for it in p.items] if p.kind == "chess" else []}
            if identities:
                d["itemUids"] = [it.uid for it in p.items]
            if p.kind == "token" and p.owner is not None:
                d["ownerUid"] = p.owner
                d["count"] = p.count
            if p.bought:
                d["boughtRound"] = p.bought
            if row is not None:
                d.update({"row": row, "col": col, "dir": dir_ or p.dir})
            return d
        return {"self": {"hand": [pc(p) for p in self.hand],
                         "temp": [pc(p) for p in (self.temp if include_overflow else self.temp[:TEMP])],
                         "board": [pc(p, r, c, p.dir) for r, c, _, p in self._board_sorted()]},
                "hidden_temp": max(0, len(self.temp) - TEMP)}
