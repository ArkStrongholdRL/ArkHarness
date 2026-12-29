"""The live match checkpoint and its atomic on-disk representation."""

import base64
import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .execution import PendingAction, PrepCutoff
from .track import DetailReview, Piece, Track, _slot_key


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
    deferred_field: dict | None = None  # policy-only positions of operators still in hand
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
    pending_doll: dict | None = None
    doll_income: int = 0
    doll_due: int = 0
    doll_due_round: int | None = None  # Round in which the next-round payment is still pending.
    pending_mimic_recruit: dict | None = None
    pending_command_merge: dict | None = None
    active_command_round: int | None = None  # Reserve before sending a once-per-round command.
    click_round: int | None = None
    click_uses: int = 0
    click_total: int = 0
    click_skipped_round: int | None = None  # A confirmed grey portrait may unlock after a purchase.
    draft_effects: dict = field(default_factory=dict)  # New selection until the first shop observation.
    reward_input: dict | None = None  # A free choice awaiting the next ordinary scene.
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
    dirty_rack_slots: list[int] | None = None
    reconnecting: bool = False
    pending_opening: dict | None = None
    stand_ins: dict[str, str] = field(default_factory=dict)  # base chess ID -> displayed name for this match

    # Only the wall-clock expiry goes into asdict. Use monotonic time while running.
    _deadline = None
    session = None  # Native handle, serialized separately from dataclass fields.

    @property
    def simulated_seat(self):
        return self.session.view()["state"]["self"] if self.session else {}

    @property
    def tactic_free_refreshes(self):
        shop = self.simulated_seat.get("shop", {})
        return self.draft_effects.get("freeRefreshes", shop.get("freeRefreshes") or 0)

    @property
    def tactic_upgrades(self):
        return self.draft_effects.get("tacticUpgrades", self.simulated_seat.get("tacticUpgrades") or {})

    def record_click(self, rnd):
        self.click_uses = (self.click_uses if self.click_round == rnd else 0) + 1
        self.click_total += 1
        self.click_round = rnd

    def resolve_doll(self, track):
        """Consume one receipt, or reconcile it against a recovered rack after interruption."""
        doll = self.pending_doll
        if not doll:
            return
        self.pending_doll = None
        if len(track._item_locs(doll["id"])) >= doll["copies"]:
            return
        if doll["recurring"]:
            self.doll_income += doll["amount"]
        else:
            if self.doll_due_round != doll["round"]:
                self.doll_due = 0
            self.doll_due_round = doll["round"]
            self.doll_due += doll["amount"]

    def arm_prep_clock(self, rnd, entered_at, seconds, *, observed_end=None):
        if not seconds or seconds <= 0:
            self._deadline = None
            return
        if self.clock_round != rnd or self.prep_expires_at is None:
            self.clock_round = rnd
            self._deadline = entered_at + seconds
            self.prep_expires_at = time.time() + (self._deadline - time.perf_counter())
        elif self._deadline is None:
            self._deadline = time.perf_counter() + (self.prep_expires_at - time.time())
        # Joining mid-round can only shorten the table or saved deadline.
        if observed_end is not None and observed_end < self._deadline:
            self._deadline = observed_end
            self.prep_expires_at = time.time() + (observed_end - time.perf_counter())

    def prep_seconds_left(self) -> float | None:
        if self._deadline is None:
            return None
        return self._deadline - time.perf_counter()

    def check_prep_time(self, action):
        remaining = self.prep_seconds_left()
        if remaining is not None and remaining <= 3:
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
        "board": {key: piece(p) for key, p in track.board.items()},
    }


# Version 1 stores a 20 x 12 BGR sample from the normal camera only.
# Keep these out of snapshots used by policy, incident logs and layout recovery.
_SAMPLE_BYTES = 20 * 12 * 3


def _visual_reviews(track, state):
    if not state.stage_id or track.review_round is None or track.review_round != state.holdings_round:
        return None
    slots = {}
    for loc in track._chess_locs():
        review = track._review_at(loc)
        if (loc["area"] == "temp" or not review or not review.name or review.stage != state.stage_id
                or len(review.appearance or b"") != _SAMPLE_BYTES):
            continue
        slots[review.key] = dict(uid=loc["piece"].uid, id=review.id, name=review.name,
                                 relocated=review.relocated,
                                 sample=base64.b64encode(review.appearance).decode("ascii"))
    if slots:
        return dict(version=1, game=state.game, stage=state.stage_id, round=track.review_round, slots=slots)


def _restore_reviews(track, checkpoint):
    track.reviews.clear()
    track.review_round = None
    cache, state = checkpoint.get("visualReviews"), checkpoint.get("state", {})
    if (not isinstance(cache, dict) or cache.get("version") != 1 or not isinstance(cache.get("slots"), dict)
            or not cache.get("stage") or cache["stage"] != state.get("stage_id")
            or cache.get("game") != state.get("game") or type(cache.get("round")) is not int
            or cache["round"] != state.get("holdings_round")):
        return
    for loc in track._chess_locs():
        piece = loc["piece"]
        key = _slot_key(loc)
        row = cache["slots"].get(key)
        if (loc["area"] == "temp" or not isinstance(row, dict) or row.get("uid") != piece.uid or row.get("id") != piece.id
                or not isinstance(row.get("name"), str) or not row["name"]
                or not isinstance(row.get("sample"), str) or len(row["sample"]) != 4 * _SAMPLE_BYTES // 3
                or type(row.get("relocated")) is not bool):
            continue
        try:
            sample = base64.b64decode(row["sample"], validate=True)
        except ValueError:
            continue
        if len(sample) == _SAMPLE_BYTES:
            track.reviews[piece] = DetailReview(key, piece.id, row["name"], cache["stage"], sample,
                                                relocated=row["relocated"], requires_match=True)
    if track.reviews:
        track.review_round = cache["round"]


def save_checkpoint(path: Path, state: GameState, track: Track, policy: Path | str) -> None:
    payload = {"state": asdict(state), "track": snapshot_holdings(track),
               "bounties": [[*key, card] for key, card in track._bounty_picks.items()], "policy": str(policy)}
    if state.session is not None:
        payload["liveSession"] = state.session.save()
    if reviews := _visual_reviews(track, state):
        payload["visualReviews"] = reviews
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
    track.board = {key: piece(p) for key, p in holdings["board"].items()}
    _restore_reviews(track, checkpoint)
    return True
