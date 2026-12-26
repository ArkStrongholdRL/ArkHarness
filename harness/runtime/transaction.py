"""Bridge ScreenState and Core's single-seat transaction API. No device access."""

from ..core.track import Piece
from ..engine import engine_for, engine_view
from .trades import generic_trade_supported

ROWS = ("hand", "temp", "board")


def project(state, track, model, action):
    """None selects the legacy path before any rule has run. Never simulate a Core result twice."""
    if (not state.mode_id or state.mode_id != track.gd.mode_id
            or (model.get("config") or {}).get("modeId") not in (None, state.mode_id)
            or state.reconnecting or state.dirty_areas
            or state.holdings_round != state.round or model["match"]["round"] != state.round
            or state.pending_mimic_recruit or any(state.tactic_upgrades.values())):
        return None
    version = track.gd.raw["config"]["version"]["id"]
    if version != "act3autochess@V3_1_2":
        return None
    from arkguardrl_core.live import LiveEngine
    if not hasattr(LiveEngine, "transaction"):
        return None

    own = model["self"]
    previous = state.trade_counters or {}
    if previous.get("round") == state.round:
        stats = previous["stats"]
    else:
        stats = {"extra": {}} if state.actions == 0 else {}
        if previous and "counters" in previous["stats"]:
            stats["counters"] = previous["stats"]["counters"]
        elif state.round == 1 and not state.actions and not state.trade_sequence:
            stats["counters"] = {}
    # Extra recruitment is observed at the next reward screen. Its unknown
    # round counter cannot change the underlying trade. Use the incremental
    # ledger before any Core rule runs, without inventing a zero counter.
    if ("extra" not in stats and generic_trade_supported(track.gd, state.band_id, own)
            and any(buff.get("key") == "promote_char_extra_award"
                    for buff in track.gd.band(state.band_id).get("buffs") or ())):
        return None

    # Include overflow and attachment identities omitted from policy inputs.
    rows = track.to_screen(include_overflow=True)["self"]
    attachments = {p.uid: [item.uid for item in p.items] for p in track._all_chess()}
    for row in rows.values():
        for p in row:
            if p and p["kind"] == "chess":
                p["itemUids"] = attachments[p["uid"]]
    if action["op"] == "sell":
        action = dict(action, slot=next(i for i, p in enumerate(rows[action["area"]])
                                        if p and p["uid"] == action["uid"]))
    shop = dict(own["shop"], freeRefreshes=state.tactic_free_refreshes)
    # No enemy-wave matching is needed for a preparation trade.
    snapshot = {**model, "self": dict(own, **rows, shop=shop, uidBase=track._uid, nextEnemies=[])}
    result = engine_for(state.mode_id).transaction(engine_view(snapshot), action, version=version, stats=stats)
    # Core 0.4.3 rejects some modes before applying any rules.
    if result["status"] == "rejected" and result.get("reason") == "unsupported mode or data version":
        return None
    return dict(result, action=action, round=state.round, stage=model["match"].get("stageId"),
                uidBase=track._uid, sequence=state.trade_sequence + 1)


def apply_rows(track, patch, consumed_tiles=()):
    """Install changed rows atomically. Keep original objects for unchanged pieces and their detail reviews."""
    pieces = [p for p in (*track.hand, *track.temp, *track.board.values()) if p]
    existing = {p.uid: p for p in pieces + [it for p in pieces for it in p.items]}

    def piece(row):
        if not row:
            return None
        uid = row["uid"]
        items = [existing[i] for i in row["itemUids"]]
        old = existing.get(uid)
        if (old and old.id == row["id"] and old.items == items and old.count == (row["count"] or 1)
                and old.owner == row["ownerUid"]):
            return old
        return Piece(uid, row["kind"], row["id"], items=items, owner=row["ownerUid"],
                     count=row["count"] or 1, dir=row["dir"], bought=row["boughtRound"])

    hand = [piece(p) for p in patch["hand"]] if "hand" in patch else track.hand
    temp = [piece(p) for p in patch["temp"]] if "temp" in patch else track.temp
    board = ({f"{p['row']},{p['col']}": piece(p) for p in patch["board"]}
             if "board" in patch else track.board)
    if consumed_tiles:
        # The returned items are already in the rack. Their former owners
        # must not remain on the board while the elite's tile is unresolved.
        board = board.copy()
        for r, c in consumed_tiles:
            board.pop(f"{r},{c}", None)
    track.hand, track.temp, track.board, track._uid = hand, temp, board, patch["uidBase"]
    retained = set(hand + temp + list(board.values()))
    track.reviews = {p: review for p, review in track.reviews.items() if p in retained}
