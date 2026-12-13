"""Match opening, multiplayer briefing/attach, and combat draft flows for Live."""

import time

from .bond_derive import disabled_addon_bonds, merge_disabled_bonds
from .checkpoint import GameState
from .encode.encoder import ACT
from .execution import device_action
from .ledger import Retry, Stop
from .track import Track

MULTI_MODES = {"mode_multi_funny", "mode_multi_normal", "mode_multi_hard", "mode_multi_abyss"}
NEWSIM_TRAINING_COMMANDERS = ("band_jesica", "band_takecare", "band_bonus")
NEWSIM_COMMANDER_SOURCE = "newsim-training-band-rule"


class LiveOpeningMixin:
    """Match start, multiplayer opening, commander selection, and combat drafts for Live."""

    def restart_match(self):
        if not self.acting():
            raise Stop("observe mode does not interrupt a match")
        screen = self.flow("observe")["screen"]
        if screen == "matchCompleted":
            screen = self.flow("return-home")["after"]["screen"]
        if screen == "gameHome":
            self.flow("open-entrance")
        self.flow("interrupt-match", confirm_interrupt=True)

    def new_match(self, *, launch=False):
        """From any opening screen (or cold launch): briefing → bond group (rules) → commander → round 1 preparation."""
        if not self.acting():
            raise Stop("observe mode does not start a match; open one by hand")
        if getattr(self.a, "multi", False):
            return self.new_multi_match()
        from .screen.briefing import inspect_briefing
        self.flow("enter-layout", stop_at="briefing", launch=launch)
        b = inspect_briefing(self.tasker, self.reader)
        if b.get("modeId"):
            self.use_mode(b["modeId"])
        groups = (b.get("bondChoice") or {}).get("groups") or b.get("groups")
        if not groups or len(groups) != 2:
            raise Stop(f"briefing groups not read: {b}")
        cfg = {"modeId": self.gd.mode_id, "difficulty": self.gd.difficulty, "lastRound": self.gd.last_round,
               "bossRound": self.gd.boss_round, "hiddenRound": self.gd.hidden_round}
        addon_off = disabled_addon_bonds(b.get("enabledAddonBonds"), self.gd)
        s = {"config": cfg, "match": {"round": 0, "disabledBonds": merge_disabled_bonds(b.get("disabledBonds"), addon_off),
                                     "bossId": b.get("bossId"),
                                     "bondChoice": {"groups": groups, "picked": None}}, "self": {"hand": [], "temp": [], "board": [], "bonds": []}}
        opening = self.opening_bond_choice(s, b.get("previewSelected"))
        group = opening["group"]
        s["match"]["bondChoice"]["picked"] = group
        s["match"]["disabledBonds"] = opening["disabledBonds"]
        game = max((index for index, _ in self.game_checkpoints()), default=-1) + 1
        band, passive, bw = self.opening_commander_options(s, game)
        name = (self.gd.band(band) or {}).get("name")
        if not name:
            name = next(iter(passive), None)
        if not name:
            raise Stop("No catalog commander is available")
        self.state = GameState(game=game, pending_opening={
            "groups": groups, "group": group, "priorityBond": opening["bond"],
            "band": band, "name": name, "passive": passive, "weights": bw,
            "addonDisabled": addon_off, "bossId": b.get("bossId"), "modeId": self.gd.mode_id,
        })
        self.track = Track(self.gd, legacy_equip_snapshot=False)
        self.save()
        self.finish_opening("briefing")

    def finish_opening(self, screen):
        opening = self.state.pending_opening
        self.use_mode(opening["modeId"])
        if opening["modeId"] in MULTI_MODES:
            return self.finish_multi_opening(screen)
        groups, group, name = opening["groups"], opening["group"], opening["name"]
        passive = opening["passive"]
        briefing = {"bond_group": group, "expected_groups": groups} if screen == "briefing" else {}
        r = self.flow("enter-layout", commander=name, commander_fallbacks=self.opening_commander_fallbacks(passive),
                      **briefing)
        if r["after"]["round"] != 1:
            raise Stop("Opening did not return to round 1")
        selected = (r.get("commander") or {}).get("commander")
        band = opening["band"] if selected == name else passive.get(selected)
        if not band:
            band = self.command_band()
        game = self.state.game
        self.state = GameState(game=game, band_id=band, command_price_unknown=False,
                               bond_choice={"groups": groups, "picked": group},
                               addon_disabled_bonds=opening["addonDisabled"], shop_level=1, shop_level_round=1,
                               lp0=self.gd.start_lp(band), boss_id=opening["bossId"], mode_id=self.gd.mode_id)
        self.reader.stage_hint = None
        self.reader.deploy_cap_floor = 0
        self.reader.reward_kind_hint = None
        self.track = Track(self.gd, legacy_equip_snapshot=False)
        self.log({"screen": "briefing", "decision": "match start",
                  "action": {"group": group, "priorityBond": opening["priorityBond"], "band": band,
                             "requestedBand": opening["band"], "weights": opening["weights"], "disabledAddon": opening["addonDisabled"]},
                  "result": r})
        self.save()
        self._fresh_opening = True
        self._match_start_owed = False
        if self.hud is not None:
            self.hud.phase(self.state.game, 1, "new_game", "新对局")

    def new_multi_match(self):
        from .screen.briefing import confirm_multi_briefing
        from .screen.session import run

        if not self.acting():
            raise Stop("observe mode does not ready up or start a joint match")
        if not run(self.tasker, "Multi.PrivateOpen").finished("Lifecycle.Briefing"):
            raise RuntimeError("Still waiting for the joint briefing")
        briefing = confirm_multi_briefing(self.tasker, self.reader)
        self.use_mode(briefing["modeId"])
        game = max((index for index, _ in self.game_checkpoints()), default=-1) + 1
        self.state = GameState(game=game, mode_id=self.gd.mode_id, boss_id=briefing["bossId"],
                               incomplete_bonds=briefing["incompleteBonds"])
        self.track = Track(self.gd, legacy_equip_snapshot=False)
        self.state.pending_opening = {"modeId": self.gd.mode_id}
        self.save()
        self.finish_multi_opening(briefing["after"])

    def finish_multi_opening(self, screen):
        from .screen.commander import select

        if screen not in {"squadSelection", "preparation"}:
            turn = self.wait_multi_opening("Multi.WaitStrategy")
            if turn.finished("Multi.StrategyTurn"):
                band, options, _ = self.opening_commander_options({}, self.state.game)
                name = self.gd.band(band)["name"]
                choice = select(self.tasker, self.slots["commander"], name, fallback_names=tuple(options),
                                catalog=self.catalog_dir, multiplayer=True)
                self.state.band_id = next((band_id for band_id in self.gd.band_ids()
                                           if self.gd.band(band_id)["name"] == choice["commander"]), None)
                self.log({"screen": "strategySelection", "decision": "已发送指挥官选择，等待编队入口",
                          "action": {"commander": choice["commander"]}})
                self.save()
                self.wait_multi_opening("Multi.WaitSquad")
        receipt = self.flow("enter-layout")
        if receipt["after"]["round"] != 1:
            raise Stop("Joint opening did not reach round 1")
        if self.state.band_id is None:
            self.state.band_id = self.command_band()
        self.state.lp0 = self.gd.start_lp(self.state.band_id)
        self.state.shop_level = self.state.shop_level_round = 1
        self.state.command_price_unknown = False
        self.state.pending_opening = None
        self.reader.stage_hint = None
        self.reader.deploy_cap_floor = 0
        self.reader.reward_kind_hint = None
        self._fresh_opening = True
        self._match_start_owed = False
        self.log({"screen": "briefing", "decision": "match start", "result": receipt,
                  "action": {"mode": self.gd.mode_id, "band": self.state.band_id,
                             "incompleteBonds": self.state.incomplete_bonds}})
        self.save()

    def wait_multi_opening(self, entry):
        from .screen.session import run

        result = run(self.tasker, entry)
        if result.finished("Multi.OpeningExited"):
            raise Stop("联合模拟已离开开局流程")
        if not result.finished("Multi.StrategyTurn", "Lifecycle.Squad", "Screen.PrepHud"):
            raise Stop("联合模拟开局等待超时，请查看当前游戏界面")
        return result

    def attach_multi_opening(self, screen):
        from .screen.commander import select
        from .screen.briefing import MULTI_MODES as mode_labels

        game = max((index for index, _ in self.game_checkpoints()), default=-1) + 1
        if screen == "strategySelection":
            turn = self.wait_multi_opening("Multi.WaitStrategy")
            if turn.finished("Multi.StrategyTurn"):
                band, options, _ = self.opening_commander_options({}, game)
                choice = select(self.tasker, self.slots["commander"], self.gd.band(band)["name"],
                                fallback_names=tuple(options), catalog=self.catalog_dir, multiplayer=True)
                self.log({"screen": "strategySelection", "decision": "已发送指挥官选择，等待编队入口",
                          "action": {"commander": choice["commander"]}})
                self.wait_multi_opening("Multi.WaitSquad")
        if screen != "preparation":
            self.flow("enter-layout")
        observed = self.read()
        rnd = observed["match"]["round"]
        mode = observed["config"].get("modeId")
        if rnd != 1 or mode not in mode_labels.values():
            raise Stop(f"Joint attach needs preparation round 1 and a verified joint mode, got {rnd}, {mode}")
        self.use_mode(mode)
        self.state = GameState(game=game,
                               mode_id=mode, round=rnd, stage_id=observed["match"]["stageId"])
        self.track = Track(self.gd, legacy_equip_snapshot=False)
        result = self.flow("inspect-info", inspection_reader=self.reader, expected_round=rnd)
        roster = result["inspection"]["match"].get("bondRoster")
        if not roster:
            raise Stop("Joint attach could not verify the bond roster")
        self.state.boss_id = roster["bossId"]
        self.state.incomplete_bonds = roster["incompleteBonds"]
        self.state.band_id = self.command_band()
        self.state.lp0 = self.gd.start_lp(self.state.band_id)
        self._match_start_owed = False
        self.save()

    def opening_bond_choice(self, state, highlighted):
        if hasattr(self.policy, "opening"):
            groups = state["match"]["bondChoice"]["groups"]
            actions = [dict(t="g.bondGroup", idx=i) for i in range(len(groups))]
            group = self.policy.opening(state, "INFO_CHECK", actions)["idx"]
            disabled = set(state["match"]["disabledBonds"]).difference(*groups)
            return {"group": group, "bond": None, "disabledBonds": sorted(disabled.union(groups[1 - group]))}
        return self.rules.opening_bond_choice(state, highlighted)

    def opening_commander_options(self, state, game):
        if hasattr(self.policy, "opening"):
            allowed = [key for key in self.gd.band_ids()
                       if self.gd.mode_id not in (self.gd.band(key).get("inactiveModeIds") or [])]
            actions = [dict(t="g.band", bandId=key) for key in allowed]
            band = self.policy.opening(state, "BAND_DRAFT", actions)["bandId"]
            return band, {self.gd.band(band)["name"]: band}, {"source": "strong", "allowed": allowed, "pairs": []}
        if self.newsim:
            # Live matches do not expose the simulator seed. Use a reproducible match sequence.
            ids = NEWSIM_TRAINING_COMMANDERS
            offset = abs(self.a.seed + game) % len(ids)
            allowed = set(self.gd.band_ids())
            ordered = [band for band in ids[offset:] + ids[:offset] if band in allowed] or sorted(allowed)
            options = {self.gd.band(band)["name"]: band for band in ordered}
            return ordered[0], options, {"source": NEWSIM_COMMANDER_SOURCE, "allowed": ordered,
                                         "rotation": offset, "forced": ordered[0], "pairs": []}
        weights = self.rules.band_weights(state)
        band = weights.get("forced") or self.rules.band_pick(weights, self.rng)
        scores = dict(weights["pairs"])
        passive = {}
        for key in sorted(self.gd.band_ids(), key=lambda key: scores.get(key, 1), reverse=True):
            info = self.gd.band(key)
            skills = info.get("skills") or []
            if scores.get(key, 1) > 0 and skills and all(skill.get("type") == "PASSIVE" for skill in skills):
                passive[info["name"]] = key
        return band, passive, weights

    def opening_commander_fallbacks(self, options):
        return tuple(options) if self.mode == "auto" else ()

    # ---------- combat drafts ----------
    def draft(self, *, tactic=False):
        entered_at = time.perf_counter()
        kind = "tactic" if tactic else "bounty"
        screen = "tacticSelection" if tactic else "specialSelection"
        if self.state.mode_id in MULTI_MODES and not tactic:
            from .screen.session import run

            turn = run(self.tasker, "Multi.WaitBountyTurn")
            if turn.finished("Screen.PrepHud", "Result.EndPanel", "Recovery.Notice"):
                return
            if not turn.finished("Multi.BountyTurn"):
                raise RuntimeError("The local bounty turn was not detected")
        s = self.read()
        if s["config"].get("modeId") is not None:
            self.use_mode(s["config"]["modeId"])
        if s["match"].get("round") is None:
            if self.state.round is None:
                raise Stop(f"The {kind} draft covers the round HUD and the previous round is unknown")
            s["match"]["round"] = self.state.round + 1
        self.start_prep_timer(s["match"]["round"], entered_at)
        self.apply_round_promotions(s["match"]["round"])
        s["match"]["stageId"] = self.state.stage_id
        st = self.screen_state(s)
        cards = (st["match"].get("sp") or {}).get("cards") or []
        if not any(cards) or (tactic and not all(cards)):
            raise Retry(f"The {kind} cards could not be read")
        a, row = self.decide(st, "card")
        i = a - ACT["CARD"]
        if not self.acting():
            self.log({**row, "result": "observe: not picked"})
            return self.wait_change(screen)
        card = cards[i]
        buffs = self.gd.raw.get("effects", {}).get(card["id"], {}).get("buffs", []) if tactic else []
        keys = {buff["key"] for buff in buffs}
        areas = ()
        if "single_special_choice_gain_bond_chess" in keys:
            areas = ("hand", "board", "temp")
        elif "global_special_choice_gain_equip" in keys:
            areas = ("temp",)
        with device_action(self.state, self.save, kind, areas):
            fast = self.state.mode_id in MULTI_MODES and not tactic
            rec = self.flow(f"select-{kind}", slot=card["idx"], expected_id=card["id"], expected_round=st["match"]["round"],
                            **({"draft_card": card, "inspection_reader": self.reader} if fast else {}))
            if tactic:
                grant = self.read_single_tactic_grant(st, buffs)
                if grant is None:
                    if ((bond := self.single_tactic_grant_bond(buffs))
                            and "board" not in self.state.dirty_areas
                            and self.state.holdings_round == rec["round"] - 1
                            and not self.grant_can_merge_on_board(bond)):
                        areas = ("hand", "temp")
                    self.mark_holdings_dirty(*areas)
                else:
                    rec["handGrant"] = grant
                    self.note_track_gifts()
                for buff in buffs:
                    count = buff.get("bb", {}).get("count", 1)
                    if buff["key"] == "global_special_choice_refresh_free":
                        self.state.tactic_free_refreshes += count
                    elif buff["key"] == "single_special_choice_gloden_char_chess":
                        self.state.tactic_upgrades["chess"] = count
                    elif buff["key"] == "single_special_choice_gloden_equip_chess":
                        self.state.tactic_upgrades["item"] = count
            else:
                # The solo Pipeline receipt carries the slot and ID only.
                # Use the full offer already read for this decision.
                rec["card"] = card
                self.track.record_bounty(rec)
            self.state.round = rec["round"]
        self.log({**row, "decision": "tactic draft" if tactic else row["decision"], "result": rec})

    def supply(self):
        entered_at = time.perf_counter()
        if not self.acting():
            return self.wait_change("equipmentSelection")
        s = self.read()
        offers = s.get("equipmentOffers") or []
        if not offers:
            raise Retry("No equipment offer could be identified")
        rnd = s["match"]["round"]
        if rnd is None and self.state.round is not None:
            rnd = self.state.round + 1
        if rnd is None:
            raise Stop("The supply draft covers the round HUD and no previous round is saved")
        self.start_prep_timer(rnd, entered_at)
        self.apply_round_promotions(rnd)
        decision = {"screen": "equipmentSelection", "round": rnd, "decision": "supply draft"}
        if self.dynamic_upper or hasattr(self.policy, "opening"):
            s["match"]["round"] = rnd
            s["match"]["stageId"] = self.state.stage_id
            st = self.screen_state(s)
            cards = [None] * (max(offer["idx"] for offer in offers) + 1)
            for offer in offers:
                cards[offer["idx"]] = {**offer, "kind": "item", "price": 0}
            st["match"].update(sp={"cards": cards, "taken": {}}, spRound=True)
            action, row = self.decide(st, "card")
            offer = cards[action - ACT["CARD"]]
            decision = {**row, **decision}
        else:
            offer = max(offers, key=lambda card: (
                not (card["kind"] or "").startswith("consume_on_equip"), card["tier"] or 0, -card["idx"],
            ))
        with device_action(self.state, self.save, "supply", ("temp",)):
            fast = self.state.mode_id in MULTI_MODES
            receipt = self.flow("select-equipment", slot=offer["idx"], expected_id=offer["id"], expected_round=rnd,
                                **({"draft_card": offer, "inspection_reader": self.reader} if fast else {}))
            self.state.round = receipt["round"]
            self.mark_holdings_dirty("temp")
        self.log({**decision, "result": receipt})
