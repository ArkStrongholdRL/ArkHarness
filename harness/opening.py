"""Match opening, multiplayer briefing/attach, and combat draft flows for Live."""

import time

from .bond_derive import merge_disabled_bonds
from .checkpoint import GameState
from .encode.encoder import ACT
from .execution import device_action
from .ledger import Retry, Stop
from .track import Track
from .strong import opening_view

MULTI_MODES = {"mode_multi_funny", "mode_multi_normal", "mode_multi_hard", "mode_multi_abyss"}
NEWSIM_TRAINING_COMMANDERS = ("band_jesica", "band_takecare", "band_bonus")
NEWSIM_COMMANDER_SOURCE = "newsim-training-band-rule"


class LiveOpeningMixin:
    """Match start, multiplayer opening, commander selection, and combat drafts for Live."""

    def io_enter_briefing(self, entry):
        from .screen.flow import NavigationRecognition
        from .screen.session import run, task_recognition

        navigation = NavigationRecognition(self.slots["buttons"], "enter-layout", None, None)
        with task_recognition(self.tasker, "ArkNavigation", navigation):
            job = run(self.tasker, entry)
        if not job.finished("Entry.BriefingCheckpoint"):
            raise Stop(f"Briefing stopped at {job.last or entry}")
        self.facts["screen"] = "briefing"

    def io_read_briefing(self):
        from .screen.briefing import inspect_solo_briefing
        self._briefing = inspect_solo_briefing(self.tasker, self.reader)

    def io_encode_opening(self):
        b = self._briefing
        if b.get("modeId"):
            self.use_mode(b["modeId"])
        groups = (b.get("bondChoice") or {}).get("groups") or b.get("groups")
        if not groups or len(groups) != 2:
            raise Stop(f"briefing groups not read: {b}")
        cfg = {"modeId": self.gd.mode_id, "difficulty": self.gd.difficulty, "lastRound": self.gd.last_round,
               "bossRound": self.gd.boss_round, "hiddenRound": self.gd.hidden_round,
               "hasHiddenBossPool": any(w > 0 for w in (self.gd.mode.get("hiddenBossWeights") or {}).values())}
        addon_off = b["disabledAddonBonds"]
        s = {"config": cfg, "match": {"round": 0, "disabledBonds": merge_disabled_bonds(b.get("disabledBonds"), addon_off),
                                     "bossId": b.get("bossId"),
                                     "bondChoice": {"groups": groups, "picked": None}}, "self": opening_view(self.gd)}
        opening = self.opening_bond_choice(s, b.get("previewSelected"))
        group = opening["group"]
        s["match"]["bondChoice"] = {"groups": groups, "picked": group}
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
        self.facts.update(group=group, preview=b.get("previewSelected"), noMode=False, jointOpening=False)

    def io_resume_briefing(self):
        from .screen.briefing import choose_bond_group
        opening = self.state.pending_opening
        choose_bond_group(self.tasker, self.reader, opening["group"], expected_groups=opening["groups"])

    def io_solo_commander(self):
        from .screen.commander import select
        opening = self.state.pending_opening
        choice = select(self.tasker, self.slots["commander"], opening["name"], catalog=self.catalog_dir,
                        fallback_names=self.opening_commander_fallbacks(opening["passive"]))
        selected = choice["commander"]
        self.state.band_id = (opening["band"] if selected == opening["name"] else opening["passive"][selected])
        self.facts["noBand"] = False
        self.save()

    def io_solo_roster(self):
        opening = self.state.pending_opening
        self.use_mode(opening["modeId"])
        self.state.bond_choice = {"groups": opening["groups"], "picked": opening["group"]}
        self.state.addon_disabled_bonds = opening["addonDisabled"]
        self.state.boss_id = opening["bossId"]

    def io_multi_briefing(self):
        from .screen.briefing import confirm_multi_briefing
        self.facts.update(start="current", noMode=False, jointOpening=True, noBand=True)
        briefing = confirm_multi_briefing(self.tasker, self.reader)
        self.use_mode(briefing["modeId"])
        game = max((index for index, _ in self.game_checkpoints()), default=-1) + 1
        self.state = GameState(game=game, mode_id=self.gd.mode_id, boss_id=briefing["bossId"],
                               incomplete_bonds=briefing["incompleteBonds"])
        self.track = Track(self.gd, legacy_equip_snapshot=False)
        self.state.pending_opening = {"modeId": self.gd.mode_id}
        self.save()

    def io_joint_attach(self):
        self.facts.update(jointOpening=True, noBand=True)
        game = max((index for index, _ in self.game_checkpoints()), default=-1) + 1
        self.state = GameState(game=game)
        self.track = Track(self.gd, legacy_equip_snapshot=False)

    def io_joint_commander(self):
        from .screen.commander import select
        opening = {"config": {"modeId": self.gd.mode_id, "difficulty": self.gd.difficulty},
                   "match": {"round": 0, "bossId": self.state.boss_id}, "self": opening_view(self.gd)}
        band, options, _ = self.opening_commander_options(opening, self.state.game)
        choice = select(self.tasker, self.slots["commander"], self.gd.band(band)["name"],
                        fallback_names=tuple(options), catalog=self.catalog_dir, multiplayer=True)
        self.state.band_id = next((key for key in self.gd.band_ids()
                                   if self.gd.band(key)["name"] == choice["commander"]), None)
        self.facts["noBand"] = self.state.band_id is None
        self.log({"screen": "strategySelection", "decision": "commander", "action": choice["commander"]})
        if self.state.pending_opening:
            self.save()

    def io_joint_roster(self):
        observed = self.read()
        mode, rnd = observed["config"].get("modeId"), observed["match"]["round"]
        if rnd != 1 or mode not in MULTI_MODES:
            raise Stop(f"Joint attach needs round 1, got {rnd}, {mode}")
        self.use_mode(mode)
        self.state.round, self.state.stage_id = rnd, observed["match"]["stageId"]

    def io_joint_info(self):
        result = self.flow("inspect-info", inspection_reader=self.reader, expected_round=self.state.round)
        roster = result["inspection"]["match"].get("bondRoster")
        if not roster:
            raise Stop("Joint roster unavailable")
        self.state.boss_id = roster["bossId"]
        self.state.incomplete_bonds = roster["incompleteBonds"]

    def io_opening_finish(self):
        opening = self.state.pending_opening or {}
        self.state.lp0 = self.gd.start_lp(self.state.band_id)
        self.state.shop_level = self.state.shop_level_round = 1
        self.state.command_price_unknown = False
        self.state.pending_opening = None
        self.reader.stage_hint = None
        self.reader.deploy_cap_floor = 0
        self.reader.reward_kind_hint = None
        self._fresh_opening = True
        self._match_start_owed = False
        self.log({"screen": "briefing", "decision": "match start",
                  "action": {"mode": self.gd.mode_id, "band": self.state.band_id,
                             "requestedBand": opening.get("band"), "weights": opening.get("weights"),
                             "group": opening.get("group"), "priorityBond": opening.get("priorityBond"),
                             "disabledAddon": self.state.addon_disabled_bonds,
                             "incompleteBonds": self.state.incomplete_bonds}})
        self.save()
        if self.hud is not None:
            self.hud.phase(self.state.game, 1, "new_game", "新对局")

    def opening_bond_choice(self, state, highlighted):
        if hasattr(self.policy, "opening"):
            match = state["match"]
            groups = match["bondChoice"]["groups"]
            # The unhighlighted group is only disabled in the UI preview.
            base = set(match["disabledBonds"]).difference(*groups)
            info = {**state, "match": {**match, "disabledBonds": sorted(base)}}
            actions = [dict(t="g.bondGroup", idx=i) for i in range(len(groups))]
            actions.append(dict(t="g.infoReady"))
            choice = self.policy.opening(info, "INFO_CHECK", actions)
            group = highlighted if choice["t"] == "g.infoReady" else choice["idx"]
            if group not in (0, 1):
                raise Stop("Cannot resolve the selected briefing group")
            return {"group": group, "bond": None, "disabledBonds": sorted(base.union(groups[1 - group]))}
        return self.rules.opening_bond_choice(state, highlighted)

    def opening_commander_options(self, state, game):
        if hasattr(self.policy, "opening"):
            allowed = self.gd.band_ids()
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
    def io_bounty_turn(self):
        from .screen.session import run
        turn = run(self.tasker, "Multi.WaitBountyTurn")
        if not turn.succeeded:
            raise Stop("Joint bounty turn not recognized")
        self.facts["localTurn"] = turn.finished("Multi.BountyTurn")

    def draft_round(self, match, kind):
        """The last prepared round stays put across a submitted draft and its resume."""
        if match.get("round") is not None:
            return match["round"]
        saved = self.state.round
        if saved is None:
            raise Stop(f"The {kind} draft covers the round HUD and the previous round is unknown")
        if self.state.holdings_round == saved - 1 and self.state.preview_round == saved - 1:
            return saved
        return saved + 1

    def io_draft_encode(self, kind):
        entered_at = time.perf_counter()
        s = self.read()
        if s["config"].get("modeId") is not None:
            self.use_mode(s["config"]["modeId"])
        s["match"]["round"] = self.draft_round(s["match"], kind)
        self.start_prep_timer(s["match"]["round"], entered_at)
        self.apply_round_promotions(s["match"]["round"])
        s["match"]["stageId"] = self.state.stage_id
        st = self.screen_state(s)
        cards = (st["match"].get("sp") or {}).get("cards") or []
        if not any(cards) or (kind == "tactic" and not all(cards)):
            raise Retry(f"The {kind} cards could not be read")
        self.action, self.row = self.decide(st, "card")
        self.offer, self.model_state = cards[self.action - ACT["CARD"]], st

    def io_draft_submit(self, kind, entry):
        st, row, card = self.model_state, self.row, self.offer
        tactic = kind == "tactic"
        buffs = self.gd.raw.get("effects", {}).get(card["id"], {}).get("buffs", []) if tactic else []
        keys = {buff["key"] for buff in buffs}
        areas = ()
        if "single_special_choice_gain_bond_chess" in keys:
            areas = ("hand", "board", "temp")
        elif "global_special_choice_gain_equip" in keys:
            areas = ("temp",)
        with device_action(self.state, self.save, kind, areas):
            rec = self.flow(f"select-{kind}", slot=card["idx"], expected_id=card["id"], expected_round=st["match"]["round"],
                            draft_entry=entry, draft_card=card, inspection_reader=self.reader)
            if tactic:
                bond = self.single_tactic_grant_bond(buffs)
                if (bond and "board" not in self.state.dirty_areas
                        and self.state.holdings_round == rec["round"] - 1
                        and not self.grant_can_merge_on_board(bond)):
                    areas = ("hand", "temp")
                self.mark_holdings_dirty(*areas)
                for buff in buffs:
                    count = buff.get("bb", {}).get("count", 1)
                    if buff["key"] == "global_special_choice_refresh_free":
                        self.state.tactic_free_refreshes += count
                    elif buff["key"] == "single_special_choice_gloden_char_chess":
                        self.state.tactic_upgrades["chess"] = count
                    elif buff["key"] == "single_special_choice_gloden_equip_chess":
                        self.state.tactic_upgrades["item"] = count
            else:
                self.track.record_bounty(rec)
            self.state.round = rec["round"]
        self.log({**row, "decision": "tactic draft" if tactic else row["decision"], "result": rec})

    def io_supply_encode(self):
        entered_at = time.perf_counter()
        s = self.read()
        offers = s.get("equipmentOffers") or []
        if not offers:
            raise Retry("No equipment offer could be identified")
        rnd = self.draft_round(s["match"], "supply")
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
        self.offer, self.row = offer, decision

    def io_supply_submit(self, entry):
        offer, decision = self.offer, self.row
        rnd = decision["round"]
        with device_action(self.state, self.save, "supply", ("temp",)):
            receipt = self.flow("select-equipment", slot=offer["idx"], expected_id=offer["id"], expected_round=rnd,
                                draft_entry=entry, draft_card=offer, inspection_reader=self.reader)
            self.state.round = receipt["round"]
            self.mark_holdings_dirty("temp")
        self.log({**decision, "result": receipt})
