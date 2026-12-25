"""Equipment application, reward dialogs, mimicry recruit, and match recovery for Live."""

from collections import Counter
from types import SimpleNamespace

from ..core.actions import TEMP
from ..core.execution import (EQUIPMENT_MUTATIONS, MIMIC_RECRUIT, PROJECTION_IMMEDIATE,
                        PROJECTIONS, SceneBoundary, device_action, equipment_execution, mimic_recruitment)
from ..core.errors import Stop, Unsupported
from ..core.track import AREAS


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
        if len(carrier.items) >= self.gd.equip_slots(carrier.id):
            # The game asks on a full carrier only. Policies that do not pick get the rules' default: the oldest.
            replace, requested = carrier.items[0], operation.get("replace")
            if requested is not None and consumes:
                # Normally no dialog opens for a consumable. If one does and the name fits two items, it stops there.
                replace = next((it for it in carrier.items if it.uid == requested), replace)
            elif requested is not None:
                replace = next((it for it in carrier.items if it.uid == requested), None)
                if replace is None or sum(self.name(it.id) == self.name(replace.id) for it in carrier.items) != 1:
                    raise Unsupported("The equipment to replace is not uniquely identified")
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
        # A consumable needs no slot and normally opens no dialog. LiveEquip.Replace still looks for one.
        opens_dialog = bool(reward_kind or replace and not consumes)
        with device_action(self.state, self.save, "equip", areas):
            self._equipment = SimpleNamespace(
                tasker=self.tasker if screen_tasks is None else screen_tasks,
                target=target, slot=source["idx"], board=board, name=name, carrier=self.name(carrier.id),
                replace=replace, piece=carrier, item=item_uid, rnd=rnd, execution=execution,
                areas=areas, mimic=mimic, params=params,
                options=dict(expected_round=rnd, expected_item=record, opens_choice=opens_dialog,
                             expected_gain=expected_gain, gain_range=gain_range))
            self._equipment.facts = dict(area=target["area"], replace=replace is not None,
                                         reward=reward_kind, consumes=consumes, effect=effect, unsettled=False)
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
        e.facts["consumed"] = self.track.destroy(e.item)
        if not e.facts["consumed"]:
            self.mark_holdings_dirty(*(e.areas if effect in PROJECTIONS else ("temp",)))
        if effect == "equip_destory_first_bond_char":
            count = e.params.get("count") or 1
            self.track.record_recruits(count)
            self.mark_random_operators(count)
        else:
            self.mark_holdings_dirty(*e.execution.dirty)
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

    _not_asked = frozenset()

    def io_replace_not_asked(self):
        """The item was used, the drop missed, or the ledger was wrong about the carrier. The rack slot tells which."""
        from ..screen.equipment_read import read_equipment_slots
        e = self._equipment
        self.reader.ledger_rack = [piece.id if piece else None for piece in self.track.temp]
        try:
            row = read_equipment_slots(e.tasker, self.reader, [e.slot], skip_bare=True,
                                       expanded_hud=(e.rnd, e.receipt["before"]["funds"]))["slots"][0]
        except SceneBoundary:
            self.leave_unsettled(None, AREAS)
            return
        if row["id"] != self.track.temp[e.slot].id:
            if e.execution.consumes and (row["id"] or row["status"] == "empty"):
                return  # It left its slot, so it was used. LiveEquip.Record books it.
            # Worn or unreadable. The ledger may have the carrier wrong, and no read lists what an operator wears.
            self.leave_unsettled(None, e.areas)
            self.stop_unconfirmed()
        attempt = (self.state.game, e.rnd, e.item)
        if attempt in self._not_asked:
            raise Stop(f"{e.name} 两次拖到装备栏已满的 {e.carrier} 上，都没有出现替换弹窗，也没有离开原来的装备槽")
        self._not_asked = self._not_asked | {attempt}
        self.leave_unsettled(None, e.areas)
        e.receipt["reason"] = "no replacement dialog, still in its slot"

    def leave_unsettled(self, replaced, areas):
        """Nothing showed what the drop did. The ledger stays as it is until settle_equip sees the rack."""
        e = self._equipment
        self.state.unconfirmed_equip = {"item": e.item, "target": e.piece.uid, "slot": e.slot, "round": e.rnd,
                                        "replace": replaced and replaced.uid, "name": e.name, "carrier": e.carrier}
        self.mark_holdings_dirty(*areas)
        e.facts["unsettled"] = True
        e.receipt.update(after=None, unsettled=True)

    def stop_unconfirmed(self):
        """The record stays in the checkpoint: a resume checks the rack again, and --attach starts without it."""
        sent = self.state.unconfirmed_equip
        raise Stop(f"{sent['name']} 拖给 {sent['carrier']} 后，无法确认是否生效，请在游戏内核对 {sent['carrier']} 的装备。"
                   "继续对局会重读装备栏，仍无法确认就会再次停机，这时请改用「接管当前局」（--attach），或手动打完这一局")

    def settle_equip(self, scan):
        """Book an unsettled equip once the rack shows that its item left the slot. Until then the record stays."""
        from ..screen.live_bridge import dispatch
        sent, rack = self.state.unconfirmed_equip, scan["temp"]
        row = next((row for row in rack if row["screenSlot"] == sent["slot"]), None)
        if row is None:
            return
        item, carrier = ((self.track._loc_by_uid(sent[key]) or {}).get("piece") for key in ("item", "target"))
        still = item is not None and row["id"] == item.id
        self.log({"screen": "preparation", "round": self.state.round, "decision": "unsettled equip",
                  "result": {**sent, "stillInSlot": still, "read": row}})
        if still:
            self.state.unconfirmed_equip = None
            return
        record = item and self.gd.item(item.id) or {}
        execution = equipment_execution(record)
        replace = carrier and next((it for it in carrier.items if it.uid == sent["replace"]), None)
        # A granted copy can also take the item off the rack, by a merge or a fusion. Then the rack holds one more of
        # the result than the other slots of the ledger explain, unless an unread slot or the queue hides it.
        others = Counter(piece.id for piece in self.track.temp[:TEMP] if piece and piece is not item)
        results = {item and item.id, *(record.get(key) for key in ("upgradeChessId", "goldenId", "fuseResult"))} - {None}
        elsewhere = results & (Counter(row["id"] for row in rack) - others).keys()
        # A slot that was unreadable before the drop was occupied then, so it says nothing about this item.
        hidden = len(rack) < TEMP or scan.get("rackOverflow") or any(
            not row["id"] and row["status"] != "empty" and row["screenSlot"] not in self.track.unknown_rack
            for row in rack)
        # Without the first click of a replacement, a persistent item has no known place on a full carrier.
        placed = replace if sent["replace"] else execution.consumes
        if not (item and carrier and placed) or elsewhere or hidden:
            self.stop_unconfirmed()
        self._equipment = SimpleNamespace(
            item=item.uid, piece=carrier, slot=sent["slot"], rnd=sent["round"], replace=replace, execution=execution,
            areas=AREAS, params=record.get("params") or {}, mimic={}, receipt={},
            # The rack is read only when no reward or command choice is open.
            facts=dict(reward=None, consumes=execution.consumes, effect=execution.effect))
        if execution.reward == "command":
            self.state.command_price_unknown = True
        if replace and execution.consumes:
            carrier.items.remove(replace)
        dispatch(self, "LiveEquip.Record", self._equipment.facts)
        self.state.unconfirmed_equip = None
        self.state.pending_mimic_recruit = None  # this scan has read the hand
        self.apply_round_promotions(self.state.round)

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

    def io_replace(self):
        from ..screen.navigation.equip_choice import choose_equipment_dialog
        e = self._equipment
        choice = choose_equipment_dialog(e.tasker, ("替换装备", "装备替换", "请选择要替换的装备"),
                                         {self.name(e.replace.id): e.replace.id}, e.options["expected_round"],
                                         replace_on=e.carrier,
                                         entry="EquipChoice.StartConsumable" if e.execution.consumes
                                         else "EquipChoice.Start")
        e.facts["asked"] = choice is not None
        if choice is None:
            return
        if choice.get("confirmed") is False:
            self.leave_unsettled(choice["id"] and e.replace, AREAS)
            return
        if choice["id"] is None:
            return  # The command choice opened, so the item was used without a question.
        e.receipt["replaced"] = e.replace.id
        if e.execution.consumes:
            e.piece.items.remove(e.replace)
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

    def io_reward_capacity(self):
        shop = self.observed["self"]["shop"]
        self.facts.update(handBlocked=bool(shop.get("handFull")), deferredField=bool(self.deferred()),
                          dirty=bool(self.state.dirty_areas))

    def io_reward_flush(self):
        self.flush_deferred()

    def io_reward_space(self):
        self.state.check_prep_time("reward space")
        self.model_state = st = self.preparation_view()
        own = st["self"]
        own["shop"].update(slots=[], rewardOffer=None)
        deploy = getattr(self.backend, "reward_deployment", None)
        self.command = deploy(st) if deploy else None
        if self.command:
            self.row = dict(screen="prep", round=self.state.round, decision="reward deployment",
                            command=self.command, state=st)
        else:
            self.action, self.row = self.decide(st, "prep")
        target = self.command.get("to") or {}
        self.facts.update(
            command=self.command["name"],
            handSource=any(p and p["uid"] == self.command.get("uid") for p in own["hand"]),
            freeTile=target.get("area") == "board" and
                     f"{target.get('row')},{target.get('col')}" not in self.track.board,
        )

    def io_reward_deploy(self):
        self._receipt(self.execute_move(self.command))

    def io_reward_decide(self):
        from ..screen.read import shop_reward_choices

        st = self.model_state = self.screen_state(self.observed)
        shop = st["self"]["shop"]
        kind = self.facts["rewardKind"] or "chess"
        choices = shop_reward_choices(shop["slots"], min_cards=1, kind=kind,
                                      reward_phase=bool(shop.get("rewardPending")))
        if not choices:
            raise Stop(f"No readable {kind} reward slots")
        phase, only, screen_slots = self.backend.reward_view(st, choices)
        self.action, self.row = self.decide(st, phase, only=only)
        index = self.command["slot"]
        self.reward_slot = screen_slots[index]
        self.offer = shop["rewardOffer"]["slots"][index]

    _reward_missed = False

    def io_reward_submit(self, decision, consume_target):
        from ..screen.shop import pick_reward
        pending = self.state.pending_equipment_reward
        rnd, reward_kind = self.state.round, self.facts["rewardKind"] or "chess"
        action, row, st = self.action, self.row, self.model_state
        slot, offer = self.reward_slot, self.offer
        gain_areas = self.chess_gain_areas(offer["id"]) if reward_kind == "chess" else ("temp",)
        areas = ("board", "hand", "temp") if consume_target else (*gain_areas, "temp") if pending else gain_areas
        with device_action(self.state, self.save, decision, areas):
            receipt = pick_reward(self.tasker, self.reader, slot, expected_id=offer["id"], expected_round=rnd,
                                  kind=reward_kind)
            missed = receipt.get("reason") == "mismatch"  # nothing was clicked: the offers were stale
            if not missed:
                if pending and not self.track.destroy(pending["item"]):
                    self.mark_holdings_dirty("temp")
                if consume_target:
                    self.track.destroy_chess(pending["target"])
                    self.mark_holdings_dirty(*areas)
                elif not self.record_gain(action, st, offer["id"] if reward_kind == "chess" else None):
                    self.mark_holdings_dirty(*gain_areas)
                if reward_kind == "item":
                    self.mark_holdings_dirty("temp")
                self.state.pending_equipment_reward = None
                self.reader.reward_kind_hint = None
                self.note_track_gifts()
        self.log({**row, "decision": decision, "result": {**(pending or {}), "receipt": receipt}})
        if missed and self._reward_missed:
            raise Stop(f"Reward slot {slot} did not show {offer['id']} on two reads")
        self._reward_missed = missed  # the next step reads the shop again and decides afresh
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
