"""Translate device observations and committed inputs to the in-process Core session."""

from ..engine import engine_for

ROWS = ("hand", "temp", "board")


def visible_shop(shop):
    """A reward dialog obscures paid goods. Its choices already have model indices."""
    result = {k: shop[k] for k in ("level", "upgradePrice", "refreshPrice", "freeRefreshes",
                                   "rewardPhase", "rewardPending") if shop.get(k) is not None}
    if shop.get("rewardOffer"):
        result["rewardOffer"] = shop["rewardOffer"]
    elif shop.get("rewardPhase") is False and not shop.get("rewardPending"):
        result["rewardOffer"] = None
        result["rewardPending"] = False
        for k in ("slots", "frozen"):
            if shop.get(k) is not None:
                result[k] = shop[k]
    return result


class Simulation:
    """One session per GameState. Track is the device-facing projection and visual identity cache."""

    def invalidate_trade(self):
        session = self.state.session
        if session and (pending := session.view())["pending"]:
            self.mark_holdings_dirty(*pending["pendingAreas"])
            self._paid_shop = None

    def observe_trade(self, observation):
        session = self.state.session
        if not session:
            return
        before = session.view()
        own = observation["self"]
        rnd = observation["match"].get("round")
        if not rnd or rnd < before["state"]["match"]["round"]:
            return
        seat = {"shop": visible_shop(own["shop"])}
        for key in ("bandId", "lp", "deployCap", "command", "commandMarks", "deployField", "bonds"):
            if own.get(key) is not None:
                seat[key] = own[key]
        if type(own.get("funds")) is int:
            seat["funds"] = own["funds"]
        covered = bool(own["shop"].get("rewardOffer") or own["shop"].get("rewardPending")
                       or own["shop"].get("rewardPhase") is not False)
        same = rnd == before["state"]["match"]["round"]
        areas = before["pendingAreas"]
        if same and areas and not covered and not self.state.reconnecting:
            from ..screen.vision import roster_conflicts
            if conflicts := roster_conflicts(self.reader, observation, self.track, areas):
                self.mark_holdings_dirty(*conflicts)
        # Do not acknowledge an input from an obscured frame with no evidence.
        confirm = same and ("funds" in seat or not covered or bool(seat["shop"].get("rewardOffer")))
        if not same and not before["pending"]:
            seat["tacticUpgrades"] = self.state.tactic_upgrades
            if self.state.tactic_free_refreshes and seat["shop"].get("refreshPrice") == 0:
                seat["shop"]["freeRefreshes"] = self.state.tactic_free_refreshes
        match = {k: v for k, v in observation["match"].items() if v is not None}
        delta = {"match": match, "self": seat, "unread": observation.get("unread", [])}
        # The active-command UI still lives in Harness. Only confirmed buys
        # can unlock a skipped click or reduce its displayed cost.
        commands = ()
        if (confirm and before["pending"]
                and (self.state.band_id == "band_ursus" or self.state.click_skipped_round is not None)):
            commands = session.save()["pending"]
        report = session.observe(before["frame"] + 1, delta,
                                 confirm=confirm, round_start=not same and not self.state.reconnecting)
        self._consume_report(report, before)
        for entry in commands:
            action = entry["action"]
            if entry["seq"] in report["rolledBack"] or action["op"] != "buy":
                continue
            self.state.click_skipped_round = None
            if (self.state.band_id == "band_ursus"
                    and "ursusShip" in ((self.gd.chess(action["id"]) or {}).get("bonds") or [])):
                self.state.command_discount += 1

    def _consume_report(self, report, before):
        unknown = report.get("unconfirmed")
        difference = report.get("divergence")
        if not (difference or unknown):
            return
        self._paid_shop = None
        self.mark_holdings_dirty(*before["pendingAreas"])
        restored = self.state.session.view()["state"]["self"]
        self.state.tactic_upgrades = restored.get("tacticUpgrades", {})
        self.state.tactic_free_refreshes = restored["shop"].get("freeRefreshes", 0)
        if unknown:
            self.log({"decision": "unconfirmed inputs at round change", "sequences": unknown})
        else:
            self.log({"decision": "session divergence", **difference, "rolledBack": report["rolledBack"]})

    def inject_grants(self, observation, grants, *, source="prep"):
        return self.simulate(self.screen_state(observation), dict(op="gain", grants=grants, source=source))

    def start_simulation(self, model):
        state, track = self.state, self.track
        own = model["self"]
        seat = track.to_screen(include_overflow=True, identities=True)["self"]
        seat.update(shop=visible_shop(own["shop"]), uidBase=track._uid, tacticUpgrades=state.tactic_upgrades)
        for k in ("funds", "bandId", "lp", "bonds", "deployCap", "command", "commandMarks", "diy", "deployField"):
            if own.get(k) is not None:
                seat[k] = own[k]
        snapshot = {"match": model["match"], "self": seat, "config": model.get("config", {}),
                    "unread": model.get("unread", [])}
        opening = bool(self._fresh_opening and state.round == 1 and not state.actions)
        state.session = engine_for(state.mode_id).session(
            snapshot, version=track.gd.raw["config"]["version"]["id"], opening=opening)
        track.layout_changed = False

    def sync_holdings(self, scanned=()):
        """Publish scans and the results of layout operations outside Core."""
        session, track = self.state.session, self.track
        before = session.view()
        rows = track.to_screen(include_overflow=True, identities=True)["self"]
        areas = ROWS if track.layout_changed else scanned
        seat = {k: rows[k] for k in areas if k in rows}
        seat["uidBase"] = track._uid
        if track.layout_changed:
            report = session.sync_layout(before["frame"] + 1, **seat)
        else:
            report = session.observe(before["frame"] + 1, {"self": seat})
        track.layout_changed = False
        self._consume_report(report, before)

    def simulate(self, model, action, *, funds=None, shop_read=None):
        """Only the click receipt and newly visible choices update the pre-action state."""
        state, track = self.state, self.track
        if state.session is None:
            self.start_simulation(model)
        elif track.layout_changed:
            self.sync_holdings()
        session = state.session
        before = session.view()
        seat = {}
        if type(funds) is int:
            seat["funds"] = funds
        if action["op"] == "reward":
            seat["shop"] = {"rewardOffer": model["self"]["shop"]["rewardOffer"]}
        elif shop_read:
            seat["shop"] = shop_read
        if seat:
            report = session.observe(before["frame"] + 1, {"self": seat})
            self._consume_report(report, before)
        if action["op"] == "sell":
            row = session.view()["state"]["self"].get(action["area"]) or []
            slot = next((i for i, p in enumerate(row) if p and p["uid"] == action["uid"]), None)
            action = dict(action, slot=slot)
        seq = before["seq"] + 1
        if state.reconnecting or (action["op"] != "gain" and
                                  (state.dirty_areas or state.holdings_round != state.round)):
            result = {"reason": "unresolved holdings"}
        else:
            result = state.session.issue(seq, action)
        if not result.get("applied"):
            self._paid_shop = None
            if action["op"] in ("buy", "sell", "reward"):
                self.mark_holdings_dirty(*ROWS)
            self.log({"decision": "unresolved simulation", "action": action, "reason": result["reason"],
                      "observe": result.get("observe")})
            return None
        patch = result["patch"]
        track.install_projection(patch, result.get("boardSlots", ()), result.get("allocatedThrough", 0))
        if "tacticUpgrades" in patch:
            state.tactic_upgrades = patch["tacticUpgrades"]
        if "freeRefreshes" in patch:
            state.tactic_free_refreshes = patch["freeRefreshes"]
        for key in result["observe"]:
            if key == "temp":
                self.mark_rack_slots(result.get("rackSlots"))
            elif key in ROWS:
                self.mark_holdings_dirty(key)
            elif key in ("shop", "slots"):
                self._paid_shop = None
        return result
