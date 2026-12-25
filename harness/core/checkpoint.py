"""The live match checkpoint and its atomic on-disk representation."""

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .execution import PendingAction, PrepCutoff
from .track import Piece, Track


@dataclass
class GameState:
    """State carried across decisions in one match."""
    game: int = 0
    round: int | None = None
    band_id: str | None = None
    command_price_unknown: bool = True  # Old checkpoints may have already swapped into a discount command.
    mode_id: str | None = None
    stage_id: str | None = None
    deploy_cap_floor: int = 0
    bond_choice: dict | None = None
    primary_vote: dict | None = None
    addon_disabled_bonds: list[str] | None = None  # solo: add-ons off at match start, from the briefing row (None: unknown)
    incomplete_bonds: list[str] | None = None
    lp0: int | None = None
    prep_round: int | None = None  # the round whose prep start ran
    clock_round: int | None = None
    prep_expires_at: float | None = None
    actions: int = 0
    move_history: list[dict] = field(default_factory=list)
    # {"round", "units": {uid: [row, col, dir]}}: fielded for the policy, still in the hand on screen
    deferred_field: dict | None = None
    freezes: int = 0
    sold_bases: list = field(default_factory=list)
    start_uids: list = field(default_factory=list)
    policy_plan: dict | None = None
    preview: list | None = None
    preview_round: int | None = None
    boss_id: str | None = None
    hidden_boss_id: str | None = None
    leader_template: str | None = None
    boss_timing: dict | None = None
    pending_equipment_reward: dict | None = None
    pending_mimic_recruit: dict | None = None
    pending_purchase: dict | None = None  # clicked; the next shop observation says whether it landed
    unconfirmed_equip: dict | None = None  # dropped; the next rack read says whether the item left its slot
    tactic_free_refreshes: int = 0
    tactic_upgrades: dict[str, int] = field(default_factory=dict)
    shop_level: int | None = None
    shop_level_uncertain: bool = False
    pending_upgrade_round: int | None = None
    shop_level_round: int | None = None  # the round the current shop level was reached (shop_derive.upgrade_price)
    pending_action: PendingAction | None = None
    end_round: int | None = None
    layout_step: dict | None = None
    layout_before: dict | None = None
    holdings_round: int | None = None
    dirty_areas: list[str] = field(default_factory=list)
    dirty_rack_slots: list[int] = field(default_factory=list)  # empty: the whole rack
    dirty_hand_slots: list[int] = field(default_factory=list)  # empty: the whole hand
    reconnecting: bool = False
    pending_opening: dict | None = None

    # Only the wall-clock expiry goes into asdict. Use monotonic time while running.
    _deadline = None

    def arm_prep_clock(self, rnd, entered_at, seconds):
        if not seconds or seconds <= 0:
            self._deadline = None
            return
        if self.clock_round != rnd or self.prep_expires_at is None:
            self.clock_round = rnd
            self._deadline = entered_at + seconds
            self.prep_expires_at = time.time() + (self._deadline - time.perf_counter())
        elif self._deadline is None:
            self._deadline = time.perf_counter() + (self.prep_expires_at - time.time())

    def prep_seconds_left(self):
        return None if self._deadline is None else self._deadline - time.perf_counter()

    def check_prep_time(self, action):
        left = self.prep_seconds_left()
        if left is not None and left <= 3:
            raise PrepCutoff(action)

    def disarm_prep_clock(self):
        self._deadline = None


def load_checkpoint(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def latest_session(directories, *, multi):
    """Find the latest initialized match in compatible adapter directories."""
    from .modes import MULTI_MODES
    files = (p for directory in directories for p in directory.glob("game*/state.json"))
    for path in sorted(files, key=lambda p: p.stat().st_mtime_ns, reverse=True):
        doc = load_checkpoint(path)
        state = doc["state"]
        mode = state.get("mode_id") or (state.get("pending_opening") or {}).get("modeId")
        if mode and (mode in MULTI_MODES) == multi and (state.get("round") or state.get("pending_opening")):
            return path, doc
    return None, None


def match_ended(game_dir: Path) -> bool:
    """Live.io_result logs this row; a later state.json save does not reopen the match."""
    try:
        return b'"decision": "match end"' in (game_dir / "decisions.jsonl").read_bytes()
    except OSError:
        return False


def snapshot_holdings(track: Track) -> dict:
    def piece(p):
        return asdict(p) if p else None

    return {
        "nextUidBase": track._uid,
        "hand": [piece(p) for p in track.hand],
        "temp": [piece(p) for p in track.temp],
        "pendingRecruits": track.pending_recruits,
        "rackOverflow": track.rack_overflow,
        "unknownRack": sorted(track.unknown_rack),
        "unpredicted": list(track.unpredicted),
        "board": {key: piece(p) for key, p in track.board.items()},
    }


def save_checkpoint(path: Path, state: GameState, track: Track, policy: Path | str) -> None:
    payload = {"state": asdict(state), "track": snapshot_holdings(track),
               "bounties": [[*key, card] for key, card in track._bounty_picks.items()], "policy": str(policy)}
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    pending.replace(path)


def restore_track(track: Track, checkpoint: dict) -> bool:
    def piece(p):
        return Piece(**{**p, "items": [piece(item) for item in p["items"]]}) if p else None

    for rnd, selection, card in checkpoint.get("bounties", []):
        track._bounty_picks[(rnd, selection)] = card
    if "track" not in checkpoint:
        return False
    holdings = checkpoint["track"]
    track._uid = holdings["nextUidBase"]
    track.hand = [piece(p) for p in holdings["hand"]]
    track.temp = [piece(p) for p in holdings["temp"]]
    track.pending_recruits = holdings.get("pendingRecruits", 0)
    track.rack_overflow = holdings.get("rackOverflow", False)
    track.unknown_rack = set(holdings.get("unknownRack", ()))
    track.unpredicted = [tuple(event) for event in holdings.get("unpredicted", ())]
    track.board = {key: piece(p) for key, p in holdings["board"].items()}
    return True
