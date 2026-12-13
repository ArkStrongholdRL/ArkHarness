"""Translate isolated event snapshots into OBS browser source updates."""
from copy import deepcopy
import logging
import math
from types import SimpleNamespace

import numpy as np

from ..catalog import NEWSIM_CATALOG, load
from ..encode.encoder import Encoder

LOG = logging.getLogger(__name__)
LABELS = {"battle": "开战", "readyWaiting": "等待队友", "settlement": "结算"}


class Broadcast:
    def __init__(self, config, log_dir, newsim):
        from tools.obs_hud import Hud

        self.catalog = load(NEWSIM_CATALOG) if newsim else load()
        self.hud = Hud(room_id=config.danmaku_room, danmaku_control=config.danmaku_control,
                       danmaku_wait_seconds=config.danmaku_wait_seconds, log_dir=log_dir)

    def on_event(self, event):
        data = event.data()
        game, rnd = event.game, event.round
        if event.kind == "match_result":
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
        view = SimpleNamespace(gd=gd, owned=Encoder.owned, dim=meta.get("dim"),
                               vocab=SimpleNamespace(band_list=meta.get("bandList", [])),
                               card_start=meta.get("cardStart"))
        plan = SimpleNamespace(bond_ids=meta.get("bondIds", []))
        obs = np.asarray(meta["obs"]) if "obs" in meta else None
        capture = [np.asarray(x) for x in meta.get("capture", ())]
        log_prob = meta.get("logProb")
        probability = math.exp(log_prob) if log_prob is not None and math.isfinite(log_prob) and log_prob <= 0 else None
        self.hud.decision(game, state, data["phase"], view, plan, obs, meta.get("mask"), capture,
                          data["action"], probability=probability)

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
                mask = telemetry["mask"]
                choice = self.hud.await_card_vote(state["match"]["round"], deepcopy(state), mask.copy(),
                                                 deepcopy(telemetry["capture"]), original)
                if choice != original and 0 <= choice < len(mask) and mask[choice]:
                    return int(choice), "danmaku"
        except Exception:
            LOG.exception("Card vote unavailable")
        return original, "model"
