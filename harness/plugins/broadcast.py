"""Translate isolated event snapshots into OBS browser source updates."""
from copy import deepcopy
import logging

from ..catalog import load
from ..core.actions import ACT
from ..adapters.alpha_layout import evaluate

LOG = logging.getLogger(__name__)
LABELS = {"battle": "开战", "readyWaiting": "等待队友", "settlement": "结算"}


class Broadcast:
    def __init__(self, config, log_dir):
        from tools.obs_hud import Hud

        self.outputs = frozenset()
        self.catalog = load()
        self.hud = Hud(room_id=config.danmaku_room, danmaku_control=config.danmaku_control,
                       danmaku_wait_seconds=config.danmaku_wait_seconds, log_dir=log_dir)

    def on_event(self, event):
        data = event.data()
        game, rnd = event.game, event.round
        if event.kind == "capabilities":
            self.outputs = frozenset(data["manifest"]["outputs"])
        elif event.kind == "match_result":
            outcome = (data["result"] or {}).get("outcome")
            if outcome in ("completed", "interrupted"):
                self.hud.record_result(outcome == "completed", game=game)
        elif event.kind == "receipt":
            if data["action"] is not None:
                self.hud.confirmed(data["action"])
        elif event.kind == "phase":
            phase = data["phase"]
            if phase == "new_game":
                self.hud.phase(game, rnd, phase, "新对局")
            elif phase in LABELS and rnd is not None:
                self.hud.phase(game, rnd, phase, f"第 {rnd} 回合{LABELS[phase]}")
        elif event.kind == "decision":
            self.decision(game, data)

    def decision(self, game, data):
        state, meta = data["state"], data["telemetry"] or {}
        mode = state["config"].get("modeId")
        gd = self.catalog.for_mode(mode) if mode else self.catalog
        metrics = {k: v for k, v in meta.items() if k in self.outputs}
        self.hud.decision(game, state, data["phase"], gd, metrics, data["action"])
        if data["action"] == ACT["END"]:
            self.forecast(game, state, gd)

    def forecast(self, game, state, gd):
        """The expected loss of the round about to start. Leader rounds have none."""
        rnd = state["match"]["round"]
        if rnd in (gd.boss_round, gd.hidden_round) or not state["self"].get("nextEnemies"):
            return
        try:
            loss = evaluate(state)["loss"]
        except RuntimeError:
            LOG.debug("HUD loss forecast unavailable", exc_info=True)
        else:
            self.hud.forecast(game, rnd, state["self"].get("lp"), loss)

    def close(self):
        self.hud.flush()
        self.hud.close()


class CardVote:
    """Explicit optional control, separate from the asynchronous display path."""

    def __init__(self, hud):
        self.hud = hud

    def choose(self, state, telemetry, original):
        try:
            if not self.hud.stopped.is_set():
                actions = tuple(telemetry["voteActions"])
                choice = self.hud.await_card_vote(state["match"]["round"], deepcopy(state), actions,
                                                 dict(telemetry.get("actionProbabilities", ())), original)
                if choice != original and choice in actions:
                    return int(choice), "danmaku"
        except Exception:
            LOG.exception("Card vote unavailable")
        return original, "model"
