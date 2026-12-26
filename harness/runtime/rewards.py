"""Equipment application, reward dialogs, mimicry recruit, and match recovery for Live."""

from types import SimpleNamespace

from ..core.actions import ACT, TEMP
from ..core.execution import (EQUIPMENT_MUTATIONS, MIMIC_RECRUIT, PROJECTION_IMMEDIATE,
                        PROJECTIONS, device_action, equipment_execution, mimic_recruitment)
from ..core.errors import Stop, Unsupported


class LiveRewardMixin:
    """Equipment execution, reward resolution, mimicry recruit, and reconnect helpers for Live."""

    def apply_equipment(self, operation, board, rnd, *, screen_tasks=None):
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
        params = record.get("params") or {}
        execution = equipment_execution(record)
        effect = execution.effect
        projection = effect in PROJECTIONS
        reward_kind, gain_range, consumes = execution.reward, execution.gain_range, execution.consumes
        if kind.startswith("consume_on_equip") and not execution.supported:
            raise Unsupported(f"equipment effect for {name}")
        replace = None
        if not consumes and operation.get("replace") is not None:
            requested = operation.get("replace")
            replace = next((it for it in carrier.items if it.uid == requested), None)
            if replace is None or sum(self.name(it.id) == self.name(replace.id) for it in carrier.items) != 1:
                raise Unsupported("The equipment to replace is not uniquely identified")
        elif not consumes and len(carrier.items) >= self.gd.equip_slots(carrier.id):
            # A consumable leaves no attachment. Only a persistent item needs a free slot.
            replace = carrier.items[0]
        mimic = None
        if effect == MIMIC_RECRUIT:
            mimic = mimic_recruitment(self.gd, (loc["piece"].id for loc in self.track._chess_locs()),
                                      carrier.id, self.track._handslot("chess"))
            if mimic is None:
                raise Unsupported("Mimicry Material needs a known recruit or one identifiable hand slot")
        dirty = execution.dirty
        expected_gain = 0 if (consumes or projection) and not reward_kind and gain_range is None else None
        if gain_range and gain_range[0] == gain_range[1] and gain_range[0] > 0:
            expected_gain, gain_range = gain_range[0], None
        affected = {"temp", target["area"], *dirty}
        if mimic:
            affected.add("hand")
            if "id" in mimic:
                affected.update(loc["area"] for loc in self.track.merge_chess_sources(mimic["id"]))
        areas = tuple(sorted(affected))
        opens_dialog = bool(reward_kind or replace)
        with device_action(self.state, self.save, "equip", areas):
            self._equipment = SimpleNamespace(
                tasker=self.tasker if screen_tasks is None else screen_tasks,
                target=target, slot=source["idx"], board=board, name=name, carrier=self.name(carrier.id),
                replace=replace, piece=carrier, item=item_uid, rnd=rnd, execution=execution,
                areas=areas, mimic=mimic, params=params,
                options=dict(expected_round=rnd, expected_item=record, opens_choice=opens_dialog,
                             expected_gain=expected_gain, gain_range=gain_range))
            self._equipment.facts = dict(area=target["area"], replace=replace is not None,
                                         reward=reward_kind, consumes=consumes, effect=effect)
            dispatch(self, "LiveEquip.Send", self._equipment.facts)
        return {"item": item_uid, "target": target_uid, **self._equipment.receipt}

    def io_equip_reward(self, command):
        e = self._equipment
        pending = {"item": e.item, "target": e.piece.uid, "kind": e.execution.reward,
                   "effect": e.execution.effect, "rackSlot": e.slot}
        if command:
            self.state.command_price_unknown = True
            pending["observation"] = self.observed
        self.state.pending_equipment_reward = pending
        self.reader.reward_kind_hint = None if command else e.execution.reward

    def io_equip_consume(self):
        e = self._equipment
        effect = e.execution.effect
        grant = self.hand_grant(e)
        e.facts["consumed"] = self.track.destroy(e.item)
        if not e.facts["consumed"]:
            self.mark_holdings_dirty(*(e.areas if effect in PROJECTIONS else ("temp",)))
        self.mark_holdings_dirty(*e.execution.dirty)
        if grant and e.facts["consumed"]:
            self._hand_grant = grant
        e.receipt.update(consumed=True, replan=effect in EQUIPMENT_MUTATIONS or effect == PROJECTION_IMMEDIATE)

    def io_equip_promote(self):
        e = self._equipment
        e.receipt["promotedTo"] = self.track.promote(e.piece)

    def io_equip_mimic(self):
        e = self._equipment
        self.state.pending_mimic_recruit = {"round": e.rnd, **e.mimic}

    def io_equip_deploy(self):
        self.state.deploy_cap_floor = self.reader.deploy_cap_floor = max(
            self.state.deploy_cap_floor, self._equipment.params.get("count", 9))

    def io_equip_attach(self, delay):
        e = self._equipment
        due = e.rnd + delay if delay else None
        if not self.track.equip(e.item, e.piece.uid, replace_uid=e.replace.uid if e.replace else None,
                                promotion_round=due):
            self.mark_holdings_dirty(*e.areas)
        elif due is not None:
            e.receipt["promotionRound"] = due

    def io_equip_board(self):
        from ..screen.equip import equip_to_board
        e = self._equipment
        row, col = map(int, e.target["key"].split(","))
        e.receipt = equip_to_board(e.tasker, self.reader, e.board, e.slot, e.name, row, col,
                                   e.carrier, **e.options)
        e.facts["sourceChanged"] = e.receipt.get("submitted") is False

    def io_equip_hand(self):
        from ..screen.equip import equip_to_hand
        e = self._equipment
        e.receipt = equip_to_hand(e.tasker, self.slots, e.slot, e.target["idx"], e.name,
                                  samples=getattr(self.reader, "rack_samples", None), **e.options)
        e.facts["sourceChanged"] = e.receipt.get("submitted") is False

    def io_rack_refill(self):
        # The source no longer matches. No drag was sent and the target is unchanged.
        self.mark_rack_slots(None)

    def io_replace(self):
        from ..screen.navigation.equip_choice import choose_equipment_dialog
        e = self._equipment
        choose_equipment_dialog(e.tasker, ("替换装备", "装备替换", "请选择要替换的装备"),
                                {self.name(e.replace.id): e.replace.id}, e.options["expected_round"],
                                replace_on=e.carrier)
        e.receipt["replaced"] = e.replace.id
        if not e.execution.reward:
            known = e.options["gain_range"] is None and not e.options["expected_gain"]
            e.receipt["after"] = e.receipt["before"] if known else None

    def io_mimic_expired(self):
        self.state.pending_mimic_recruit = None
        self.mark_holdings_dirty("hand")
        self.save()

    def io_mimic_read(self):
        from ..screen.hand import read_hand
        pending = self.state.pending_mimic_recruit
        read = read_hand(self.tasker, self.reader, [pending["handSlot"]], skip_bare=True)
        piece = read["slots"][0]
        # A random mimic grant is an initial operator of the carrier's tier.
        # Name OCR may identify the operator without resolving normal vs golden.
        candidates = {cid for cid in piece.get("candidateIds", ())
                      if self.gd.chess(cid) and not self.gd.is_golden(cid)
                      and self.gd.tier_of(cid) == pending["tier"]}
        cid = piece.get("id")
        if cid is None and len(candidates) == 1:
            cid = next(iter(candidates))
        self.facts["holdingsApplied"] = bool(
            piece.get("status") == "occupied" and piece["screenSlot"] == pending["handSlot"]
            and cid and self.gd.chess(cid) and not self.gd.is_golden(cid)
            and self.gd.tier_of(cid) == pending["tier"]
            and self.track._handslot("chess") == pending["handSlot"])
        if self.facts["holdingsApplied"]:
            pending["id"] = cid
        else:
            self.log({"screen": "preparation", "round": self.state.round,
                      "decision": "unresolved mimic recruit", "result": {"pending": pending, "slot": piece}})
            self.save()

    def io_mimic_gain(self):
        pending = self.state.pending_mimic_recruit
        cid = pending.get("id")
        if cid and self.track._acquire_chess(cid, "choice", self.screen_state(self.observed)) is not None:
            self.note_track_gifts()
        else:
            self.mark_holdings_dirty("hand")
        self.state.pending_mimic_recruit = None
        self.save()
        self.log({"screen": "preparation", "round": self.state.round, "decision": "Mimicry Material recruit",
                  "result": {"id": cid, "handSlot": pending.get("handSlot")}})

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
            if not self.track.destroy(pending["item"]):
                self.mark_holdings_dirty("temp")
            self.state.pending_equipment_reward = None
        self.log({**self.row, "result": receipt})

    def io_reward_entry(self):
        from ..screen.shop import wait_shop_reward
        kind = self.facts["rewardKind"] or "chess"
        self.observed = wait_shop_reward(self.tasker, self.reader, self.observed, self.gd.mode, kind)
        if self.observed is None:
            raise Stop(f"No {kind} reward entry")

    def io_reward_holdings(self):
        # A previous pick could not be projected. Resolve its changes before
        # exposing this choice to the policy, restoring the active offer.
        self.refresh_dirty_holdings(self.observed, keep_open=True)
        self.facts["expanded"] = self._shop_open

    def io_reward_decide(self):
        from ..screen.read import shop_reward_choices

        st = self.model_state = self.screen_state(self.observed)
        shop = st["self"]["shop"]
        kind = self.facts["rewardKind"] or "chess"
        choices = shop_reward_choices(shop["slots"], min_cards=1, kind=kind,
                                      reward_phase=bool(shop.get("rewardPending")))
        if not choices:
            raise Stop(f"No readable {kind} reward slots")
        # The reward screen consumes the source item's space. Keep its UID in
        # the checkpoint until submission, but expose the free slot to the policy.
        pending = self.state.pending_equipment_reward
        if kind == "item" and pending:
            rack = st["self"]["temp"]
            slot = pending.get("rackSlot")
            if (type(slot) is int and 0 <= slot < len(rack) and rack[slot]
                    and rack[slot]["uid"] == pending["item"]):
                rack[slot] = None
        phase, only, screen_slots = self.backend.reward_view(st, choices)
        self.action, self.row = self.decide(st, phase, only=only)
        index = self.command["slot"]
        self.reward_slot = screen_slots[index]
        self.offer = shop["rewardOffer"]["slots"][index]

    def _plain_equipment_reward(self, pending, offer, receipt):
        """A known, non-merging choice replaces the consumed item without inspecting the rack."""
        if (not pending or pending.get("effect") != "use_equip_spe_goods_equip"
                or self.state.dirty_areas or self.state.projected_trade or self.state.reconnecting
                or self.state.round != self.state.holdings_round or any(self.track.temp[TEMP:])
                or not receipt.get("submitted") or receipt.get("pendingConfirmation")
                or receipt.get("round") != self.state.round or receipt.get("slot") != self.reward_slot
                or receipt.get("kind") != "item" or receipt.get("id") != offer.get("id")
                or receipt.get("price") != 0 or self.track._handslot("item") < 0):
            return False
        key = offer["id"]
        return bool(self.gd.item(key) and not self.track._completes_item_merge(key)
                    and self.track._item_fusion_partner(key) is None)

    _reward_missed = None

    def io_reward_submit(self, decision, consume_target):
        from ..screen.shop import pick_reward
        pending = self.state.pending_equipment_reward
        rnd, reward_kind = self.state.round, self.facts["rewardKind"] or "chess"
        row, st = self.row, self.model_state
        slot, offer = self.reward_slot, self.offer
        gain_areas = self.chess_gain_areas(offer["id"]) if reward_kind == "chess" else ("temp",)
        areas = ("board", "hand", "temp") if consume_target else (*gain_areas, "temp") if pending else gain_areas
        with device_action(self.state, self.save, decision, areas):
            receipt = pick_reward(self.tasker, self.reader, slot, expected_id=offer["id"], expected_round=rnd,
                                  kind=reward_kind)
            missed = receipt.get("reason") == "mismatch"
            if not missed:
                if pending and not self.track.destroy(pending["item"]):
                    self.mark_holdings_dirty("temp")
                known_rack = (not consume_target and reward_kind == "item"
                              and self._plain_equipment_reward(pending, offer, receipt))
                result = None
                if (not consume_target and receipt.get("submitted") and not receipt.get("pendingConfirmation")
                        and receipt.get("id") == offer["id"] and receipt.get("price") == 0
                        and receipt.get("slot") == slot and receipt.get("round") == rnd):
                    from .transaction import project
                    self.observe_balance(receipt.get("fundsBefore"))
                    result = project(self.state, self.track, st,
                                     dict(op="reward", slot=self.command["slot"], id=offer["id"], price=0))
                if result:
                    self.apply_transaction(result)
                elif consume_target:
                    self.track.destroy_chess(pending["target"])
                    self.mark_holdings_dirty(*areas)
                elif (receipt.get("submitted") is not True or receipt.get("id") != offer["id"]
                        or not self.record_gain(ACT["REWARD"] + self.command["slot"], st,
                                                offer["id"] if reward_kind == "chess" else None)):
                    self.invalidate_trade()
                    self.state.forget_trade_counters()
                    self.mark_holdings_dirty(*gain_areas)
                if not result and reward_kind == "item" and not known_rack:
                    self.mark_holdings_dirty("temp")
                self.state.pending_equipment_reward = None
                self.reader.reward_kind_hint = None
                self.note_track_gifts()
        self.log({**row, "decision": decision, "result": {**(pending or {}), "receipt": receipt}})
        choice = (self.state.game, rnd, slot, offer["id"])
        if missed and self._reward_missed == choice:
            raise Stop(f"Reward slot {slot} did not show {offer['id']} on two reads")
        self._reward_missed = choice if missed else None
        return receipt

    def io_closed_reward(self, consume_target):
        pending, s = self.state.pending_equipment_reward, self.observed
        loc = self.track._loc_by_uid(pending["item"])
        rnd, funds = s["match"]["round"], s["self"]["funds"]
        receipt = {"itemSlot": pending.get("rackSlot"), "itemUid": pending["item"],
                   "after": {"round": rnd, "funds": funds}}
        if loc is not None and loc["area"] == "temp":
            self.track.destroy(pending["item"])
        if consume_target:
            self.track.destroy_chess(pending["target"])
        areas = ("temp",) if pending["kind"] == "item" else ("board", "hand", "temp")
        self.mark_holdings_dirty(*areas)
        self.state.pending_equipment_reward = None
        self.reader.reward_kind_hint = None
        self.save()
        self.log({"screen": "prep", "round": rnd, "decision": "equipment reward already closed", "result": receipt})
