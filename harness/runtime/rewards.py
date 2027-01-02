"""Equipment application, reward dialogs and match recovery for Live."""

from types import SimpleNamespace

from ..core.actions import TEMP
from ..core.execution import (EQUIPMENT_MUTATIONS, PROJECTION_IMMEDIATE, PROJECTIONS,
                              device_action, equipment_execution)
from ..core.errors import Stop, Unsupported
from ..core.track import position


class LiveRewardMixin:
    """Equipment execution, reward resolution and reconnect helpers for Live."""

    def apply_equipment(self, operation, board, rnd, *, screen_tasks=None, funds=None):
        from ..screen.live_bridge import dispatch

        item_uid, target_uid = operation["item"], operation["target"]
        source, target = self.track._loc_by_uid(item_uid), self.track._loc_by_uid(target_uid)
        if (source is None or source["area"] != "temp" or source["idx"] >= TEMP
                or target is None or target["area"] not in {"board", "hand"}):
            raise Unsupported("equipment requires a visible rack source and operator")
        item, carrier = source["piece"], target["piece"]
        name = self.name(item.id)
        record = self.gd.item(item.id) or {}
        kind = record.get("kind") or ""
        execution = equipment_execution(record)
        effect = execution.effect
        projection = effect in PROJECTIONS
        reward_kind, gain_range, consumes = execution.reward, execution.gain_range, execution.consumes
        if kind.startswith("consume_on_equip") and not execution.supported:
            raise Unsupported(f"equipment effect for {name}")
        action = {"op": "equip", "from": position(source), "target": position(target)}
        replace = None
        if not consumes and len(carrier.items) >= self.gd.equip_slots(carrier.id):
            slot = operation.get("replaceSlot")
            if slot is None:
                slot = 0
            if type(slot) is not int or not 0 <= slot < min(len(carrier.items), 2):
                raise Unsupported("Invalid equipment replacement slot")
            replace = carrier.items[slot]
            action["replaceSlot"] = slot
        elif not consumes and operation.get("replaceSlot") is not None:
            raise Unsupported("Equipment replacement requires a full carrier")
        dirty = execution.dirty
        expected_gain = 0 if (consumes or projection) and not reward_kind and gain_range is None else None
        if gain_range and gain_range[0] == gain_range[1] and gain_range[0] > 0:
            expected_gain, gain_range = gain_range[0], None
        affected = {"temp", target["area"], *dirty}
        areas = tuple(sorted(affected))
        opens_dialog = bool(reward_kind or replace)
        doll = execution.income_doll(self.track, item.id, rnd)
        with device_action(self.state, self.save, "equip", areas, doll=doll):
            self._equipment = SimpleNamespace(
                tasker=self.tasker if screen_tasks is None else screen_tasks,
                target=target, slot=source["idx"], board=board, name=name, carrier=self.name(carrier.id),
                replace=replace, action=action, rnd=rnd, execution=execution,
                areas=areas,
                options=dict(expected_round=rnd, funds=funds, opens_choice=opens_dialog,
                             expected_gain=expected_gain, gain_range=gain_range))
            self._equipment.facts = dict(area=target["area"], replace=replace is not None,
                                         reward=reward_kind, consumes=consumes, effect=effect)
            dispatch(self, "LiveEquip.Send", self._equipment.facts)
            if doll and self._equipment.facts.get("consumed"):
                self.state.resolve_doll(self.track)
        return {"item": item_uid, "target": target_uid, **self._equipment.receipt}

    def io_equip_reward(self, command):
        e = self._equipment
        pending = {"sourceItem": e.action["from"], "target": e.action["target"],
                   "kind": e.execution.reward, "effect": e.execution.effect}
        if command:
            self.state.command_price_unknown = True
            pending["observation"] = self.observed
        self.state.pending_equipment_reward = pending
        self.reader.reward_kind_hint = None if command else e.execution.reward

    def issue_equipment(self):
        e = self._equipment
        return self._issue(e.action, affected=e.areas)

    def io_equip_consume(self):
        e = self._equipment
        effect = e.execution.effect
        e.facts["consumed"] = bool(self.issue_equipment())
        e.receipt.update(consumed=True, replan=effect in EQUIPMENT_MUTATIONS or effect == PROJECTION_IMMEDIATE)

    def io_equip_promote(self):
        e = self._equipment
        target = self.track.at(e.action["target"])
        if target:
            e.receipt["promotedTo"] = target.id

    def io_equip_deploy(self):
        cap = self.state.simulated_seat.get("deployCap")
        if cap is not None:
            self.state.deploy_cap_floor = self.reader.deploy_cap_floor = cap

    def io_equip_attach(self):
        self.issue_equipment()

    def io_equip_board(self):
        from ..screen.equip import equip_to_board
        e = self._equipment
        row, col = map(int, e.target["key"].split(","))
        e.receipt = equip_to_board(e.tasker, self.reader, e.board, e.slot, e.name, row, col,
                                   e.carrier, **e.options)

    def io_equip_hand(self):
        from ..screen.equip import equip_to_hand
        e = self._equipment
        e.receipt = equip_to_hand(e.tasker, self.slots, e.slot, e.target["idx"], e.name,
                                  field=e.board.get("deployField", "normal"),
                                  samples=getattr(self.reader, "rack_samples", None), **e.options)

    def io_replace(self):
        from ..screen.navigation.equip_choice import choose_equipment_dialog
        e = self._equipment
        choose_equipment_dialog(e.tasker, ("替换装备", "装备替换", "请选择要替换的装备"),
                                {self.name(e.replace.id): e.replace.id}, e.options["expected_round"],
                                replace_on=e.carrier, replace_slot=e.action["replaceSlot"])
        e.receipt["replaced"] = e.replace.id
        if not e.execution.reward:
            known = e.options["gain_range"] is None and not e.options["expected_gain"]
            e.receipt["after"] = e.receipt["before"] if known else None

    def io_command_options(self):
        from ..screen.navigation.equip_choice import command_options
        self.options = command_options(self.tasker, self.catalog_dir, self.state.round)

    def io_command_decide(self):
        if "commandChoice" not in self.backend.capabilities.commands:
            raise Unsupported("This adapter has no command draft action")
        st = self.screen_state(self.state.pending_equipment_reward["observation"])
        st["self"]["commandDraft"] = {"cards": self.options}
        _, self.row = self.decide(st, "command")
        self.offer = self.options[self.command["slot"]]

    def io_command_submit(self):
        from ..screen.navigation.equip_choice import COMMAND_HEADINGS, choose_equipment_dialog
        pending = self.state.pending_equipment_reward
        with device_action(self.state, self.save, "command reward", ("temp",)):
            receipt = choose_equipment_dialog(self.tasker, COMMAND_HEADINGS,
                                              {self.offer["title"]: self.offer["effectId"]}, self.state.round)
            self._issue({"op": "equip", "from": pending["sourceItem"], "target": pending["target"]}, affected=("temp",))
            self.state.session.observe({"self": {"command": {"effectId": receipt["id"]}}})
            self.state.pending_equipment_reward = None
        self.log({**self.row, "result": receipt})

    def io_reward_entry(self):
        from ..screen.shop import wait_shop_reward
        self.observed = wait_shop_reward(self.tasker, self.reader, self.observed, self.gd.mode)
        if self.observed is None:
            raise Stop("No readable free reward entry")
        if self.state.reward_input:
            self.observe_trade(self.observed)
            self.facts["rewardDirty"] = self.reward_holdings_dirty()

    def io_reward_holdings(self):
        # A previous pick could not be projected. Resolve its changes before
        # exposing this choice to the policy, restoring the active offer.
        self.refresh_dirty_holdings(self.observed, keep_open=True)
        self.facts["expanded"] = self._shop_open

    def reward_holdings_dirty(self):
        return (self.state.holdings_round == self.state.round
                and not self.state.pending_equipment_reward
                and bool({"hand", "board"}.intersection(self.state.dirty_areas)))

    def io_reward_encode(self):
        # Both direct entry and the delayed dialog reach this point before hand-space routing.
        offer = self.observed["self"]["shop"].get("rewardOffer")
        if not offer or not offer.get("slots"):
            raise Stop("No readable free reward slots")
        self.facts["rewardKind"] = offer["slots"][0]["kind"]
        self.io_field_window()

    def io_reward_make_room(self):
        """The game refused the recruit for lack of room. The policy picks a sale or a move instead."""
        self.add_deploy_tiles(self.model_state)  # the reward view was built without them
        self.action, self.row = self.decide(self.model_state, "prep", make_room=True)
        if self.command["name"] == "move":
            self.bind_move()
        self.facts.update(command=self.command["name"], moveVisits=0)

    def io_reward_move(self):
        """A move for the recruit lands at once: a deferred one would leave its hand slot taken."""
        self.io_move()
        self.flush_deferred()

    def io_reward_decide(self):
        from ..screen.read import shop_reward_choices

        if self.state.reward_input:
            raise Stop("免费奖励与上次提交的选项无法区分，已暂停以免重复提交")
        st = self.model_state = self.screen_state(self.observed)
        shop = st["self"]["shop"]
        kind = self.facts["rewardKind"]
        choices = shop_reward_choices(shop["slots"], reward_phase=bool(shop.get("rewardPending")))
        if not choices or choices[0][1]["kind"] != kind:
            raise Stop("No matching free reward slots")
        # The dialog has already freed this slot on screen. Core consumes it with the reward.
        pending = self.state.pending_equipment_reward
        if kind == "item" and pending and pending["kind"] == kind:
            st["self"]["temp"][pending["sourceItem"]["slot"]] = None
        phase, only, screen_slots = self.backend.reward_view(st, choices)
        self.action, self.row = self.decide(st, phase, only=only)
        index = self.command["slot"]
        self.reward_slot = screen_slots[index]
        self.offer = shop["rewardOffer"]["slots"][index]

    _reward_missed = None

    def io_reward_submit(self, decision, consume_target):
        from ..screen.shop import pick_reward
        pending = self.state.pending_equipment_reward
        rnd, reward_kind = self.state.round, self.offer["kind"]
        if pending and pending["kind"] != reward_kind:
            pending = None
        row, st = self.row, self.model_state
        slot, offer = self.reward_slot, self.offer
        areas = ("board", "hand", "temp") if consume_target or reward_kind == "chess" else ("temp",)
        with device_action(self.state, self.save, decision, areas):
            receipt = pick_reward(self.tasker, self.reader, slot, expected_id=offer["id"], expected_round=rnd,
                                  kind=reward_kind)
            missed = receipt.get("reason") == "mismatch"
            if not missed:
                if receipt.get("submitted") and receipt.get("id") == offer["id"]:
                    action = dict(op="reward", slot=self.command["slot"], id=offer["id"], price=0)
                    if pending:
                        action["sourceItem"] = pending["sourceItem"]
                    if consume_target:
                        action["consume"] = pending["target"]
                    self.simulate(st, action, funds=receipt.get("fundsBefore"),
                                  shop_read=self.observed["self"]["shop"], reward_areas=areas)
                else:
                    self.mark_holdings_dirty(*areas)
                self.state.pending_equipment_reward = None
                self.reader.reward_kind_hint = None
        self.log({**row, "decision": decision, "result": {**(pending or {}), "receipt": receipt}})
        self.facts.update(rewardRefused=reward_kind == "chess" and receipt.get("reason") == "full"
                          and all(self.track.hand))
        choice = (self.state.game, rnd, slot, offer["id"])
        if missed and self._reward_missed == choice:
            raise Stop(f"Reward slot {slot} did not show {offer['id']} on two reads")
        self._reward_missed = choice if missed else None
        self.facts["purchaseAnimation"] = not missed
        return receipt

    def io_closed_reward(self, consume_target):
        pending, s = self.state.pending_equipment_reward, self.observed
        rnd, funds = s["match"]["round"], s["self"]["funds"]
        receipt = {"itemSlot": pending["sourceItem"]["slot"],
                   "after": {"round": rnd, "funds": funds}}
        areas = ("temp",) if not consume_target and pending["kind"] == "item" else ("board", "hand", "temp")
        self.mark_holdings_dirty(*areas)
        self.state.pending_equipment_reward = None
        self.reader.reward_kind_hint = None
        self.save()
        self.log({"screen": "prep", "round": rnd, "decision": "equipment reward already closed", "result": receipt})
