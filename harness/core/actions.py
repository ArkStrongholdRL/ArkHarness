"""Stable live action IDs, slot ordering and per-decision bookkeeping."""
from dataclasses import dataclass, field

SHOP, HAND, TEMP, BOARD = 10, 10, 5, 12
OWNED = HAND + TEMP + BOARD
REWARDS, PERSONAL, CARDS, ENEMIES, MATES = 6, 5, 8, 8, 3
BANDS = 40
ACT = {"END": 0, "REFRESH": 1, "LEVEL": 2, "FREEZE": 3, "BUY": 4, "SELL": 4 + SHOP, "REWARD": 4 + SHOP + OWNED,
       "PERSONAL": 4 + SHOP + OWNED + REWARDS, "CARD": 4 + SHOP + OWNED + REWARDS + PERSONAL,
       "BAND": 4 + SHOP + OWNED + REWARDS + PERSONAL + CARDS}
NUM_ACTIONS = ACT["BAND"] + BANDS

def action_name(a: int) -> str:
    if a == 0: return "end"
    if a == 1: return "refresh"
    if a == 2: return "level"
    if a == 3: return "freeze"
    if a < ACT["SELL"]: return f"buy{a - ACT['BUY']}"
    if a < ACT["REWARD"]: return f"sell{a - ACT['SELL']}"
    if a < ACT["PERSONAL"]: return f"reward{a - ACT['REWARD']}"
    if a < ACT["CARD"]: return f"personal{a - ACT['PERSONAL']}"
    if a < ACT["BAND"]: return f"card{a - ACT['CARD']}"
    return f"band{a - ACT['BAND']}"


@dataclass
class Ctx:
    """Per-decision context (spec.mjs Encoder.encode ctx): env bookkeeping, never hidden game state."""
    kind: str = "prep"  # 'prep' | 'card' | 'band'
    actions: int = 0
    freezes: int = 0
    lp0: float = 0
    new_uids: set = field(default_factory=set)
    sold_bases: set = field(default_factory=set)
    strict_preview: bool = False
    visible_only: bool = False

    @classmethod
    def of(cls, d: dict) -> "Ctx":
        return cls(kind=d.get("kind", "prep"), actions=d.get("actions", 0) or 0, freezes=d.get("freezes", 0) or 0,
                   lp0=d.get("lp0", 0) or 0, new_uids=set(d.get("newUids") or []), sold_bases=set(d.get("soldBases") or []),
                   strict_preview=bool(d.get("strictPreview")), visible_only=bool(d.get("visibleOnly")))


def purchase_space(own, kind):
    """A purchase needs a free slot in its own row, even when it would merge."""
    row, capacity = ("temp", TEMP) if kind == "item" else ("hand", HAND)
    slots = own.get(row) or []
    return len(slots) < capacity or any(not piece for piece in slots[:capacity])


def owned(own) -> list:
    out = [None] * OWNED
    hand, temp, board = own.get("hand") or [], own.get("temp") or [], own.get("board") or []
    for i in range(HAND):
        out[i] = hand[i] if i < len(hand) and hand[i] else None
    for i in range(TEMP):
        out[HAND + i] = temp[i] if i < len(temp) and temp[i] else None
    for i in range(BOARD):
        out[HAND + TEMP + i] = board[i] if i < len(board) and board[i] else None
    return out
