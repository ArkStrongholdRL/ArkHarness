"""Forward physical observations and inputs to the match owned by Core."""

from ..core.actions import HAND, TEMP
from ..core.track import AREAS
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


def observed_seat(own):
    seat = {"shop": visible_shop(own["shop"])}
    for key in ("funds", "bandId", "lp", "deployCap", "command", "commandMarks", "deployField", "bonds", "diy"):
        if own.get(key) is not None:
            seat[key] = own[key]
    return seat


class Simulation:
    """Send measurements and device actions to the same Core session."""

    _projected_areas = frozenset()

    def invalidate_trade(self):
        if self._projected_areas:
            self.mark_holdings_dirty(*self._projected_areas)
            self._projected_areas = frozenset()
        self._paid_shop = None

    def _invalidate_unknown_shop(self):
        if any(path in ("/self/shop/slots", "/self/shop/frozen") or path.startswith("/self/shop/slots/")
               for path in self.state.needs):
            self._paid_shop = None

    def _update_deferred(self, before):
        """A planned drag is valid only while the same operator occupies its source slot."""
        if self.state.deferred_field:
            old = before.get("hand")
            hand = self.track.hand
            self.set_deferred({i: to for i, to in self.deferred().items()
                               if old and old[i] and old[i].get("uid") == hand[i].uid})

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
        seat = observed_seat(own)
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
            why, checked = [], set()
            conflicts = roster_conflicts(self.reader, observation, self.track, self._projected_areas,
                                         field=own.get("deployField") or "normal", why=why,
                                         unknown=state.holding_needs, checked=checked)
            funds = state.simulated_seat.get("funds")
            if type(funds) is int and "funds" in seat and seat["funds"] != funds:
                why.append(dict(reason="funds", ledger=funds, read=seat["funds"]))
                # A free or unregistered refresh also moves the balance. Areas
                # this frame has already compared need no second read for it.
                conflicts.update(self._projected_areas.difference(checked))
            if conflicts:
                self.mark_holdings_dirty(*conflicts, why=why)
                self._paid_shop = None
            self._projected_areas = frozenset()
        if rnd != previous:
            self._projected_areas = frozenset()
        match = {k: v for k, v in observation["match"].items() if v is not None}
        delta = {"match": match, "self": seat, "unread": observation.get("unread", [])}
        before = state.simulated_seat
        result = session.observe(delta, round_start=rnd == previous + 1 and not state.reconnecting)
        if result.get("prep") and not result["prep"].get("applied"):
            self.mark_holdings_dirty(*AREAS)
        self.track.follow_reviews(before)
        self._update_deferred(before)
        self._invalidate_unknown_shop()

    def start_simulation(self, model, areas=None):
        state = self.state
        opening = bool(self._fresh_opening and state.round == 1 and not state.actions)
        seat = observed_seat(model["self"])
        if opening:
            seat.update(hand=[None] * HAND, temp=[None] * TEMP, board=[])
        if areas:
            seat.update(areas)
        snapshot = {"match": model["match"], "self": seat, "config": model.get("config", {}),
                    "unread": model.get("unread", [])}
        state.session = MatchSession(engine_for(state.mode_id).session, snapshot,
                                     version=self.track.gd.raw["config"]["version"]["id"], opening=opening)
        self.track.session = state.session
        state.pending_squad_clicks = None
        self._projected_areas = frozenset()

    def observe_holdings(self, screen, areas, cells):
        if self.state.session is None:
            # Core initializes the shop pool from the first complete rows.
            self.start_simulation(self.screen_state(screen, holdings=areas), areas)
            areas = {}
        if areas or cells:
            before = self.state.simulated_seat
            self.state.session.observe({"self": areas}, **cells)
            self._update_deferred(before)
        self._projected_areas = self._projected_areas.difference(areas)
        self._invalidate_unknown_shop()

    def simulate(self, model, action, *, funds=None, shop_read=None, reward_areas=()):
        state = self.state
        if state.session is None:
            self.start_simulation(model)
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
        if action["op"] == "reward":
            state.reward_input = dict(round=state.round, offer=reward_signature(shop_read or model["self"]["shop"]),
                                      action=action, areas=list(reward_areas))
            return None
        return self._issue(action)

    def _issue(self, action, *, affected=AREAS):
        state = self.state
        before = state.simulated_seat
        if action["op"] in ("buy", "sell", "reward", "refresh", "freeze", "upgrade") and (
                state.reconnecting or state.dirty_areas or state.holdings_round != state.round):
            result = {"reason": "unresolved holdings"}
        else:
            result = state.session.issue(action)
        if not result.get("applied"):
            self._paid_shop = None
            if action["op"] not in ("refresh", "freeze", "upgrade"):
                self.mark_holdings_dirty(*affected)
            self.log({"decision": "unresolved simulation", "action": action, "reason": result["reason"],
                      "observe": result.get("observe")})
            return None
        self.track.follow_reviews(before)
        self._update_deferred(before)
        if action["op"] == "buy":
            # This only permits the next command's existing portrait readiness check.
            state.click_skipped_round = None
        self._projected_areas = self._projected_areas.union(
            k for k in AREAS if before.get(k) != state.simulated_seat.get(k))
        self._invalidate_unknown_shop()
        return result
