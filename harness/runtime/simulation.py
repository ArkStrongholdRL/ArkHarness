"""Forward physical observations and inputs to the match owned by Core."""

from ..core.track import AREAS, TEMP
from ..engine import MatchSession, engine_for


def visible_shop(shop):
    """A reward dialog obscures the paid shelf."""
    result = {k: shop[k] for k in ("level", "upgradePrice", "refreshPrice", "freeRefreshes",
                                   "rewardPhase", "rewardPending") if shop.get(k) is not None}
    if shop.get("rewardOffer"):
        result["rewardOffer"] = shop["rewardOffer"]
    elif shop.get("rewardPhase") is False and not shop.get("rewardPending"):
        result.update(rewardOffer=None, rewardPending=False)
        for k in ("slots", "frozen"):
            if shop.get(k) is not None:
                result[k] = shop[k]
    return result


def reward_signature(shop):
    """Keep the screen's slot indices, including gaps omitted by the policy adapter."""
    offer = shop.get("rewardOffer") or {}
    choices = offer.get("slots") or ()
    return {"level": shop.get("level"), "taken": offer.get("taken"),
            "slots": [p.get("id") if p and p in choices else None for p in shop.get("slots") or ()]}


def reward_changed(shop, previous):
    if not shop.get("rewardOffer"):
        return any(visible_shop(shop).get("slots") or ())
    if not isinstance(previous, dict):
        # Older checkpoints recorded compact choices without slot positions.
        return False
    current = reward_signature(shop)
    if previous["taken"] is not None and current["taken"] is not None and current["taken"] > previous["taken"]:
        return True
    before, after = previous["slots"], current["slots"]
    if not current["level"] or current["level"] != previous["level"] or len(before) != len(after):
        return False
    return any(a and b and a != b for a, b in zip(before, after))


def observed_seat(state, own):
    seat = {"shop": visible_shop(own["shop"])}
    for key in ("funds", "bandId", "lp", "deployCap", "command", "commandMarks", "deployField", "bonds", "diy"):
        if own.get(key) is not None:
            seat[key] = own[key]
    if "tacticUpgrades" in state.draft_effects:
        seat["tacticUpgrades"] = state.tactic_upgrades
    price = seat["shop"].get("refreshPrice")
    if (price == 0 and state.tactic_free_refreshes) or (price is None and "freeRefreshes" in state.draft_effects):
        seat["shop"].setdefault("freeRefreshes", state.tactic_free_refreshes)
    return seat


def observed_cells(track, scan, created):
    """A complete rack observation covers only its visible prefix. Core retains the queue."""
    rows = track.to_screen(identities=True)["self"]
    # A new visual match has no measured UID. Let Core bind an overflow copy to
    # its destination, unless another observed entity already references this UID.
    owners = {p["ownerUid"] for row in rows.values() for p in row if p and "ownerUid" in p}
    queued = {p.id for p in track.temp[TEMP:] if p}
    board = {(p["row"], p["col"]): p for p in rows["board"]}
    for key in created:
        area, index = key.split(":")
        p = board[tuple(map(int, index.split(",")))] if area == "board" else rows[area][int(index)]
        if p["id"] in queued and p["uid"] not in owners:
            del p["uid"]
            # No attachments were read on a newly identified card.
            if not p["items"]:
                del p["items"], p["itemUids"]
    seat = {"uidBase": track._uid}
    cells = {}
    for area, selection in (("hand", "handSlots"), ("temp", "rackSlots"), ("board", "boardTiles")):
        if scan[area] is None:
            continue
        indices = scan.get(selection)
        if indices is None:
            seat[area] = rows[area]
        elif area == "board":
            cells["board"] = {tuple(tile): board.get(tuple(tile)) for tile in indices}
        else:
            cells["rack" if area == "temp" else area] = {i: rows[area][i] for i in indices}
    return {"self": seat}, cells


class Simulation:
    """Track keeps the device-facing identities. Only Core advances the simulated game."""

    _projected_areas = frozenset()

    def invalidate_trade(self):
        if self._projected_areas:
            self.mark_holdings_dirty(*self._projected_areas)
            self._projected_areas = frozenset()
        self._paid_shop = None

    def _require_reads(self, needs):
        for path in needs:
            if path in ("/self/shop/slots", "/self/shop/frozen"):
                self._paid_shop = None
            area, _, slot = path.removeprefix("/self/").partition("/")
            if area == "temp" and slot.isdecimal():
                self.mark_rack_slots([int(slot)])
            elif area in AREAS:
                self.mark_holdings_dirty(area)

    def observe_trade(self, observation):
        state = self.state
        session = state.session
        if not session:
            return
        rnd = observation["match"].get("round")
        previous = session.view()["state"]["match"]["round"]
        if not rnd or rnd < previous:
            return
        own = observation["self"]
        seat = observed_seat(state, own)
        shop = seat["shop"]
        if state.reward_input:
            # A free click gives no balance evidence. Use the next ordinary
            # scene, never a second confirmation or a post-click screen read.
            pick = state.reward_input
            if rnd != pick["round"]:
                self.mark_holdings_dirty(*pick["areas"])
                state.reward_input = None
            elif reward_changed(own["shop"], pick["offer"]):
                self._issue(pick["action"], affected=pick["areas"])
                state.reward_input = None
            else:
                # Preserve the selected model slot, but keep independent observations.
                shop.pop("rewardOffer", None)

        if rnd == previous and self._projected_areas and not state.reconnecting and shop.get("slots"):
            from ..screen.vision import roster_conflicts
            conflicts = roster_conflicts(self.reader, observation, self.track, self._projected_areas,
                                         field=own.get("deployField") or "normal")
            funds = state.simulated_seat.get("funds")
            if type(funds) is int and "funds" in seat and seat["funds"] != funds:
                conflicts.update(self._projected_areas)
            if conflicts:
                self.mark_holdings_dirty(*conflicts)
                self._paid_shop = None
            self._projected_areas = frozenset()
        if rnd != previous:
            self._projected_areas = frozenset()
        match = {k: v for k, v in observation["match"].items() if v is not None}
        delta = {"match": match, "self": seat, "unread": observation.get("unread", [])}
        session.observe(delta, round_start=rnd == previous + 1 and not state.reconnecting)
        state.draft_effects.clear()
        self._require_reads(session.view()["needs"])

    def inject_grants(self, observation, grants, *, source="prep"):
        return self.simulate(self.screen_state(observation), dict(op="gain", grants=grants, source=source))

    def start_simulation(self, model):
        state, track = self.state, self.track
        seat = track.to_screen(include_overflow=True, identities=True)["self"]
        seat.update(observed_seat(state, model["self"]), uidBase=track._uid, tacticUpgrades=state.tactic_upgrades)
        snapshot = {"match": model["match"], "self": seat, "config": model.get("config", {}),
                    "unread": model.get("unread", [])}
        opening = bool(self._fresh_opening and state.round == 1 and not state.actions)
        state.session = MatchSession(engine_for(state.mode_id).session, snapshot,
                                     version=track.gd.raw["config"]["version"]["id"], opening=opening)
        state.draft_effects.clear()
        self._projected_areas = frozenset()
        track.layout_changed = False

    def sync_holdings(self):
        """Layout alone cannot resolve an unread slot."""
        track = self.track
        rows = track.to_screen(include_overflow=True, identities=True)["self"]
        self.state.session.sync_layout(uidBase=track._uid, **rows)
        track.layout_changed = False

    def observe_holdings(self, scan, created):
        session = self.state.session
        delta, cells = observed_cells(self.track, scan, created)
        session.observe(delta, **cells)
        self.track.install_projection(session.view())
        self._projected_areas = self._projected_areas.difference(delta["self"])
        self._require_reads(session.view()["needs"])

    def simulate(self, model, action, *, funds=None, shop_read=None, reward_areas=()):
        state = self.state
        if state.session is None:
            self.start_simulation(model)
        elif self.track.layout_changed:
            self.sync_holdings()
        session = state.session
        seat = {}
        if type(funds) is int:
            seat["funds"] = funds
        if action["op"] == "reward":
            seat["shop"] = {"rewardOffer": model["self"]["shop"]["rewardOffer"]}
        elif shop_read:
            seat["shop"] = shop_read
        if seat:
            session.observe({"self": seat})
        if action["op"] == "sell":
            row = state.simulated_seat.get(action["area"]) or []
            slot = next((i for i, p in enumerate(row) if p and p.get("uid") == action["uid"]), None)
            action = dict(action, slot=slot)
        if action["op"] == "reward":
            state.reward_input = dict(round=state.round, offer=reward_signature(shop_read or model["self"]["shop"]),
                                      action=action, areas=list(reward_areas))
            return None
        return self._issue(action)

    def _issue(self, action, *, affected=AREAS):
        state = self.state
        before = state.simulated_seat
        if state.reconnecting or (action["op"] != "gain" and
                                  (state.dirty_areas or state.holdings_round != state.round)):
            result = {"reason": "unresolved holdings"}
        else:
            result = state.session.issue(action)
        if not result.get("applied"):
            self._paid_shop = None
            if action["op"] in ("buy", "sell", "reward"):
                self.mark_holdings_dirty(*affected)
            self.log({"decision": "unresolved simulation", "action": action, "reason": result["reason"],
                      "observe": result.get("observe")})
            return None
        view = state.session.view()
        self.track.install_projection(view)
        if action["op"] == "buy":
            # This only permits the next command's existing portrait readiness check.
            state.click_skipped_round = None
        self._projected_areas = self._projected_areas.union(
            k for k in AREAS if before.get(k) != state.simulated_seat.get(k))
        self._require_reads(view["needs"])
        return result
