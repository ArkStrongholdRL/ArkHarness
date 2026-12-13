"""Equipment application, reward dialogs, mimicry recruit, and match recovery for Live."""

from .encode.encoder import ACT, TEMP
from .execution import (EQUIPMENT_MUTATIONS, INCOME_DOLL_EFFECTS, MIMIC_RECRUIT, PROJECTION_IMMEDIATE,
                        PROJECTION_NEXT_ROUND, PROJECTIONS, device_action, equipment_execution, mimic_recruitment)
from .ledger import Retry, Stop, Unsupported


class LiveRewardMixin:
    """Equipment execution, reward resolution, mimicry recruit, and reconnect helpers for Live."""

    def equip_income_dolls(self, s):
        """Equip verified economy dolls before the next policy decision."""
        items = [p for p in self.track.temp[:TEMP] if p and p.kind == "item"
                 and self.rules.effect_key(p.id) in INCOME_DOLL_EFFECTS]
        if not items:
            return False
        carrier = next((p for p in (*self.track.board.values(), *self.track.hand)
                        if p and p.kind == "chess" and len(p.items) < 2), None)
        if carrier is None:
            return False
        rnd = s["match"]["round"]
        board = self.board_calibration(s["match"]["stageId"])
        for item in items:
            receipt = self.apply_equipment({"item": item.uid, "target": carrier.uid}, board, rnd)
            self.log({"screen": "prep", "round": rnd, "decision": "equip income doll", "result": receipt})
            if self.state.dirty_areas:
                break
        return True

    def apply_equipment(self, operation, board, rnd, *, screen_tasks=None):
        tasker = self.tasker if screen_tasks is None else screen_tasks
        from .screen.equip import equip_to_board, equip_to_hand
        from .screen.equip_choice import choose_equipment_dialog

        item_uid, target_uid = operation["item"], operation["target"]
        source, target = self.track._loc_by_uid(item_uid), self.track._loc_by_uid(target_uid)
        if (source is None or source["area"] != "temp" or source["idx"] >= TEMP
                or target is None or target["area"] not in {"board", "hand"}):
            raise Unsupported("equipment requires a visible rack source and operator")
        item, carrier = source["piece"], target["piece"]
        name = self.name(item.id)
        replace = None
        if len(carrier.items) >= 2:
            requested = operation.get("replace")
            replace = next((it for it in carrier.items if it.uid == requested), None) if requested is not None else carrier.items[0]
            if replace is None or sum(self.name(it.id) == self.name(replace.id) for it in carrier.items) != 1:
                raise Unsupported("The equipment to replace is not uniquely identified")
        record = self.gd.item(item.id) or {}
        kind = record.get("kind") or ""
        params = record.get("params") or {}
        execution = equipment_execution(record)
        effect = execution.effect
        projection = effect in PROJECTIONS
        if projection and (carrier.kind != "chess" or self.gd.is_golden(carrier.id)
                           or not self.gd.golden_id_of(carrier.id)):
            raise Unsupported("Doctor Projection requires an operator that can be promoted")
        reward_kind, gain_range, consumes = execution.reward, execution.gain_range, execution.consumes
        if kind.startswith("consume_on_equip") and not execution.supported:
            raise Unsupported(f"equipment effect for {name}")
        mimic = None
        if effect == MIMIC_RECRUIT:
            mimic = mimic_recruitment(self.gd, (loc["piece"].id for loc in self.track._chess_locs()),
                                      carrier.id, self.track._handslot("chess"))
            if mimic is None:
                raise Unsupported("Mimicry Material needs a known recruit or one identifiable hand slot")
        if effect == "equip_tier_recr_gift" and (self.gd.chess(carrier.id) or {}).get("chessType") == "DIY":
            raise Unsupported("Beacon cannot be equipped to a custom operator")
        dirty = execution.dirty
        promotion_round = rnd + 1 if effect == PROJECTION_NEXT_ROUND else None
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
        if reward_kind == "command":
            self.state.command_price_unknown = True
        with device_action(self.state, self.save, "equip", areas):
            if target["area"] == "board":
                row, col = map(int, target["key"].split(","))
                receipt = equip_to_board(tasker, self.reader, board, source["idx"], name,
                                         row, col, self.name(carrier.id), expected_round=rnd,
                                         opens_choice=opens_dialog, expected_gain=expected_gain, gain_range=gain_range)
            else:
                receipt = equip_to_hand(tasker, self.slots, source["idx"], target["idx"], name,
                                        expected_round=rnd, opens_choice=opens_dialog,
                                        expected_gain=expected_gain, gain_range=gain_range)
            if replace:
                choose_equipment_dialog(tasker, ("替换装备", "装备替换", "请选择要替换的装备"),
                                        {self.name(replace.id): replace.id}, rnd,
                                        replace_on=self.name(carrier.id))
                receipt["replaced"] = replace.id
                if not reward_kind:
                    receipt["after"] = receipt["before"] if gain_range is None and not expected_gain else None
                if consumes:
                    carrier.items.remove(replace)
            if reward_kind:
                self.state.pending_equipment_reward = {"item": item_uid, "target": target_uid, "kind": reward_kind,
                                                       "effect": effect, "rackSlot": source["idx"]}
                self.reader.reward_kind_hint = None if reward_kind == "command" else reward_kind
            elif consumes:
                if not self.track.destroy(item_uid):
                    self.mark_holdings_dirty(*(areas if projection else ("temp",)))
                elif effect == PROJECTION_IMMEDIATE:
                    receipt["promotedTo"] = self.track.promote(carrier)
                elif mimic:
                    self.state.pending_mimic_recruit = {"round": rnd, **mimic}
                if effect == "equip_use_deploy":
                    self.state.deploy_cap_floor = self.reader.deploy_cap_floor = max(
                        self.state.deploy_cap_floor, params.get("count", 9))
                self.mark_holdings_dirty(*dirty)
                receipt["consumed"] = True
                receipt["replan"] = effect in EQUIPMENT_MUTATIONS or effect == PROJECTION_IMMEDIATE
            elif not self.track.equip(item_uid, target_uid, replace_uid=replace.uid if replace else None,
                                      promotion_round=promotion_round):
                self.mark_holdings_dirty(*areas)
            elif promotion_round is not None:
                receipt["promotionRound"] = promotion_round
            if (receipt.get("slotAfter") or {}).get("status") == "occupied":
                self.mark_holdings_dirty("temp")
        return {"item": item_uid, "target": target_uid, **receipt}

    def finish_mimic_recruit(self, s):
        from .screen.hand import read_hand
        from .screen.shop import set_shop_open

        pending = self.state.pending_mimic_recruit
        match, own = s["match"], s["self"]
        rnd, stage = match["round"], match["stageId"]
        if rnd != pending["round"]:
            self.state.pending_mimic_recruit = None
            self.mark_holdings_dirty("hand")
            self.save()
            self.log({"screen": "preparation", "round": rnd, "decision": "Mimicry Material recruit skipped",
                      "result": {"reason": f"unresolved from round {pending['round']}"}})
            return
        cid = pending.get("id")
        slot = pending.get("handSlot")
        if slot is not None:
            try:
                set_shop_open(self.tasker, False)
                self._shop_open = False
                read = read_hand(self.tasker, self.reader, [slot], skip_bare=True)
            except RuntimeError as error:
                self.state.pending_mimic_recruit = None
                self.mark_holdings_dirty("hand")
                self.save()
                self.log({"screen": "preparation", "round": rnd, "decision": "Mimicry Material recruit skipped",
                          "result": {"reason": str(error), "handSlot": slot}})
                return
            expected = (rnd, stage, own["funds"], own["deployCap"] - self.track.deployed_chess_count())
            if (read["round"], read["stageId"], read["funds"], read["remaining"]) != expected:
                raise Retry(f"Round {rnd}: preparation changed while reading Mimicry Material recruit")
            piece = read["slots"][0]
            if piece["status"] == "occupied":
                cid = piece.get("id")
                if (not cid or not self.gd.chess(cid) or self.gd.is_golden(cid)
                        or self.gd.tier_of(cid) != pending["tier"] or self.track._completes_chess_merge(cid)):
                    cid = None
            elif piece["status"] != "empty":
                cid = None
        if cid:
            st = self.screen_state(s)
            if self.track._acquire_chess(cid, "choice", st) is not None:
                self.note_track_gifts()
            else:
                self.mark_holdings_dirty("hand")
        self.state.pending_mimic_recruit = None
        self.save()
        self.log({"screen": "preparation", "round": rnd, "decision": "Mimicry Material recruit",
                  "result": {"id": cid, "handSlot": slot}})

    def finish_command_reward(self, pending, rnd):
        from .screen.command import command_choice_names
        from .screen.equip_choice import choose_equipment_dialog

        with device_action(self.state, self.save, "command reward", ("temp",)):
            options = command_choice_names(self.catalog_dir)
            receipt = choose_equipment_dialog(self.tasker, ("更换指令", "选择指令", "指令选择"), options, rnd)
            if not self.track.destroy(pending["item"]):
                self.mark_holdings_dirty("temp")
            self.state.pending_equipment_reward = None
        self.log({"screen": "prep", "round": rnd, "decision": "command reward", "result": {**pending, **receipt}})

    def finish_reward(self, s):
        from .screen.holdings import reconcile_holdings, scan_holdings
        from .screen.read import shop_reward_choices
        from .screen.shop import pick_reward, wait_shop_reward

        pending = self.state.pending_equipment_reward
        reward_kind = pending["kind"] if pending else "chess"
        rnd = s["match"]["round"] or self.state.round
        if reward_kind == "command":
            return self.finish_command_reward(pending, rnd)

        def visible_choices(screen, min_cards=3):
            shop = screen["self"]["shop"]
            phase = bool(shop.get("rewardPending"))
            return shop_reward_choices(shop.get("slots") or [], min_cards=1 if phase else min_cards,
                                       kind=reward_kind, reward_phase=phase)

        choices = visible_choices(s)
        if (pending or s["self"]["shop"].get("rewardPending")) and not choices:
            observed = wait_shop_reward(self.tasker, self.reader, s, self.gd.mode, reward_kind)
            if observed is not None:
                s = observed
                choices = visible_choices(s, min_cards=1 if pending else 3)
        if not choices:
            paid = [card for card in s["self"]["shop"].get("slots") or []
                    if card and card.get("id") and (card.get("price") or 0) > 0]
            if (pending and not s["self"]["shop"].get("rewardPending")
                    and s["match"]["round"] == rnd and len(paid) >= 2):
                return self.reconcile_closed_equipment_reward(pending, s)
            raise RuntimeError(f"No {reward_kind} reward was verified in the expanded shop")
        areas = {"hand"} & set(self.state.dirty_areas)
        layout = None
        if (not pending and "board" in self.state.dirty_areas
                and s["self"]["deployCount"] == self.track.deployed_chess_count()):
            areas.add("board")
            layout = self.board_ledger(rnd)
        if not pending and areas:
            board = self.board_calibration(s["match"]["stageId"])
            scan = scan_holdings(self.tasker, self.reader, board, areas=areas, known_layout=layout)
            if (scan["round"], scan["funds"]) != (rnd, s["self"]["funds"]):
                raise Retry("Preparation changed while checking holdings for the reward")
            checked = reconcile_holdings(self.track, scan, deploy_cap=s["self"]["deployCap"])
            if checked["issues"]:
                self.log({"screen": "preparation", "round": rnd, "decision": "calibration", "result": checked})
            self.state.dirty_areas = [area for area in self.state.dirty_areas if area not in areas]
        st = self.screen_state(s)
        from .strong import StrongPolicy
        if self.dynamic_upper or isinstance(self.policy, StrongPolicy):
            offers = [None] * (self.policy.spec["limits"]["REWARDS"] if self.dynamic_upper else 6)
            for slot, offer in choices:
                if slot >= len(offers):
                    raise Stop(f"Reward slot {slot} is outside the policy action space")
                offers[slot] = offer
            st["self"]["shop"].update(slots=[], rewardOffer={"slots": offers})
            action, row = self.decide(st, "reward", only=slice(ACT["REWARD"], ACT["PERSONAL"]))
            slot = action - ACT["REWARD"]
            offer = offers[slot]
        else:
            st["self"]["shop"].update(slots=[], rewardOffer={"slots": [offer for _, offer in choices]})
            action, row = self.decide(st, "prep", only=slice(ACT["REWARD"], ACT["PERSONAL"]))
            slot, offer = choices[action - ACT["REWARD"]]
        effect = pending.get("effect") if pending else None
        decision = ("pager reward" if effect == "use_equip_spe_goods_first_bond" else
                    "equipment reward" if pending else "recruitment reward")
        if not self.acting():
            self.log({**row, "decision": decision, "result": "observe: not executed"})
            return
        gain_areas = self.chess_gain_areas(offer["id"]) if reward_kind == "chess" else ("temp",)
        beacon = effect == "equip_tier_recr_gift"
        areas = ("board", "hand", "temp") if beacon else (*gain_areas, "temp") if pending else gain_areas
        with device_action(self.state, self.save, decision, areas):
            receipt = pick_reward(self.tasker, self.reader, slot, expected_id=offer["id"], expected_round=rnd,
                                  kind=reward_kind)
            if pending and not self.track.destroy(pending["item"]):
                self.mark_holdings_dirty("temp")
            if beacon:
                self.track.destroy_chess(pending["target"])
                self.mark_holdings_dirty(*areas)
            elif (not pending and "board" in self.state.dirty_areas
                    or not self.apply_confirmed_gain(action, st, offer["id"] if reward_kind == "chess" else None)):
                self.mark_holdings_dirty(*gain_areas)
            if reward_kind == "item":
                self.mark_holdings_dirty("temp")
            self.state.pending_equipment_reward = None
            self.reader.reward_kind_hint = None
            self.note_track_gifts()
        self.log({**row, "decision": decision, "result": {**(pending or {}), "receipt": receipt}})
        return receipt

    def reconcile_closed_equipment_reward(self, pending, s):
        loc = self.track._loc_by_uid(pending["item"])
        rnd, funds = s["match"]["round"], s["self"]["funds"]
        receipt = {"itemSlot": pending.get("rackSlot"), "itemUid": pending["item"],
                   "after": {"round": rnd, "funds": funds}}
        if loc is not None and loc["area"] == "temp":
            self.track.destroy(pending["item"])
        if pending.get("effect") == "equip_tier_recr_gift":
            self.track.destroy_chess(pending["target"])
        areas = ("temp",) if pending["kind"] == "item" else ("board", "hand", "temp")
        self.mark_holdings_dirty(*areas)
        self.state.pending_equipment_reward = None
        self.reader.reward_kind_hint = None
        self.save()
        self.log({"screen": "prep", "round": rnd, "decision": "equipment reward already closed", "result": receipt})

    def recover_match(self, screen, *, resume_saved=False):
        if not self.acting() or not self.state.round or (
            screen != "disconnect" and not (self.state.reconnecting or resume_saved)
        ):
            raise Stop(f"Cannot match {screen} to an interrupted saved match")
        if resume_saved and screen == "entrance":
            saved = self._observation.get("savedRound")
            if saved not in (self.state.round, self.state.round + 1):
                raise Stop(f"Entrance saved round {saved} does not match checkpoint round {self.state.round}")
        self.state.reconnecting = True
        self.save()
        try:
            receipt = self.flow("recover-match", expected_round=self.state.round)
        except RuntimeError as error:
            raise Retry(f"Reconnection did not return to the match: {error}") from error
        self.state.reconnecting = False
        self.save()
        self.log({"screen": screen, "round": self.state.round, "decision": "reconnect", "result": receipt})
