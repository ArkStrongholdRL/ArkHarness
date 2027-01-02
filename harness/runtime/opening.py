"""Match opening, multiplayer briefing/attach, and combat draft flows for Live."""

import re
from functools import lru_cache

from ..core.bond_derive import disabled_bonds_from_choice, merge_disabled_bonds
from ..core.checkpoint import GameState
from ..core.execution import device_action
from ..core.errors import CommanderMissing, Retry, Stop
from ..core.modes import MULTI_MODES
from ..core.track import Track
from ..core.opening import commander_options, group_options, opening_view, select_option, solo_view, squad_options


@lru_cache(maxsize=2)
def squad_catalog(catalog):
    from ..screen.read import read_json
    operators = read_json(catalog / "backups.json")["diy"]["operators"]
    return {op["name"]: op for op in operators.values()}


class LiveOpeningMixin:
    """Match start, multiplayer opening, commander selection, and combat drafts for Live."""

    def io_enter_briefing(self, entry):
        from ..screen.flow import NavigationRecognition, run_navigation

        navigation = NavigationRecognition(self.slots["buttons"], "enter-layout", None, None)
        if not self.a.multi:
            navigation.regulation = self.a.regulation or "current"
            navigation.regulation_range = self.regulation_range()
        run_navigation(self.tasker, navigation, entry=entry)
        self.facts["screen"] = navigation.snapshot["screen"]

    def io_read_briefing(self):
        from ..screen.navigation.briefing import inspect_solo_briefing
        self.reader.mode_id_hint = None
        self._briefing = inspect_solo_briefing(self.tasker, self.reader)

    def io_encode_opening(self):
        b = self._briefing
        if b.get("modeId"):
            self.use_mode(b["modeId"])
        s = solo_view(self.gd, b)
        if self.router:
            # Either solo group can still be chosen. Ignore the preview's temporary exclusions.
            fixed, _ = group_options(s["match"])
            self.route_opening(fixed)
        band = self.target_id("band")
        self.backend.capabilities.validate_opening(band, self.target_id("bond"))
        if band:
            s["self"]["bandId"] = band
        self._opening_input = s, self.take_primary_vote(), max(
            (index for index, _ in self.game_checkpoints()), default=-1) + 1
        self.facts["soloDraft"] = self.backend.capabilities.solo_draft

    def io_draft_opening(self):
        s, _, _ = self._opening_input
        self._record_opening(*self.draft_solo(s))

    def io_plan_opening(self):
        s, vote, game = self._opening_input
        highlighted = self._briefing.get("previewSelected")
        opening = (self.backend.opening_bond_choice(s, highlighted, self.rules, vote=vote)
                   if vote else self.opening_bond_choice(s, highlighted))
        opening = self.apply_target_bond(s, opening)
        groups = s["match"]["bondChoice"]["groups"]
        s["match"]["bondChoice"] = {"groups": groups, "picked": opening["group"]}
        s["match"]["disabledBonds"] = opening["disabledBonds"]
        commander = self.apply_target_commander(*self.opening_commander_options(s, game))
        self._record_opening(opening, commander)

    def _record_opening(self, opening, commander):
        s, vote, game = self._opening_input
        self._opening_input = None
        groups = s["match"]["bondChoice"]["groups"]
        b = self._briefing
        group = opening["group"]
        band, passive, bw = commander
        name = (self.gd.band(band) or {}).get("name")
        if not name:
            name = next(iter(passive), None)
        if not name:
            raise Stop("No catalog commander is available")
        self.state = GameState(game=game, mode_id=self.gd.mode_id, primary_vote=vote, pending_opening={
            "groups": groups, "group": group, "priorityBond": opening["bond"],
            "band": band, "name": name, "passive": passive, "weights": bw,
            "addonDisabled": b["disabledAddonBonds"], "bossId": b.get("bossId"), "modeId": self.gd.mode_id,
        })
        self.track = Track(self.gd)
        self.save()
        self.facts.update(group=group, preview=b.get("previewSelected"), noMode=False, jointOpening=False)

    def draft_solo(self, state):
        from ..screen.commander import available_portraits

        match = state["match"]
        target = self.target_id("bond")
        band = state["self"].get("bandId")
        if target:
            match["priorityBond"] = target
        match["disabledBonds"], options = group_options(match, target)
        group = select_option(self.backend, "bondGroup", state, options)
        state = {**state, "match": {**match, "disabledBonds": group["disabledBonds"],
                                    "bondChoice": {**match["bondChoice"], "picked": group["group"]}}}
        if not band:
            names = (self.gd.band(key)["name"] for key in self.gd.band_ids())
            options = commander_options(self.gd, available_portraits(names), self.backend.capabilities.targets)
            band = select_option(self.backend, "commander", state, options)["bandId"]
        weights = {"source": "config" if state["self"].get("bandId") else self.backend.capabilities.adapter,
                   "forced": band}
        # Never substitute a different commander for the model's choice.
        return {**group, "bond": target}, (band, {}, weights)

    def io_resume_briefing(self):
        from ..screen.navigation.briefing import choose_bond_group
        opening = self.state.pending_opening
        choose_bond_group(self.tasker, self.reader, opening["group"], expected_groups=opening["groups"])

    def io_solo_commander(self, resume=False):
        from ..screen.commander import select
        while True:
            opening = self.state.pending_opening
            fallbacks = self.opening_commander_fallbacks(opening["passive"])
            try:
                choice = select(self.tasker, opening["name"], fallback_names=fallbacks, resume=resume)
                break
            except CommanderMissing as error:
                if not self.reroute_opening():
                    raise Stop(self.commander_missing(opening["name"], *fallbacks)) from error
                resume = True  # The grid was left at its end.
        selected = choice["commander"]
        self.state.band_id = (opening["band"] if selected == opening["name"] else opening["passive"][selected])
        self.facts["noBand"] = False
        self.save()

    def next_backend(self, bands, disabled):
        """None of these commanders can be had. Let the router pick a model that plays another one."""
        if not self.router or self.mode != "auto":
            return False
        previous = self.backend
        self.router.locked.update(bands)
        try:
            self.route_opening(disabled)
        except Stop:
            return False
        return self.backend is not previous

    def reroute_opening(self):
        """Switch models for the bond group already picked."""
        opening = self.state.pending_opening
        groups = opening["groups"]
        disabled = merge_disabled_bonds(groups[1 - opening["group"]], opening.get("addonDisabled"))
        if not self.next_backend((opening["band"], *opening["passive"].values()), disabled):
            return False
        state = {"config": {"modeId": self.gd.mode_id, "difficulty": self.gd.difficulty},
                 "match": {"round": 0, "bossId": opening.get("bossId"), "disabledBonds": disabled},
                 "self": opening_view(self.gd)}
        band, passive, weights = self.opening_commander_options(state, self.state.game)
        self.log({"screen": "strategySelection", "decision": "reroute",
                  "result": {"locked": opening["name"], "model": self.backend.checkpoint_ref().name}})
        opening.update(band=band, name=self.gd.band(band)["name"], passive=passive, weights=weights)
        self.save()
        return True

    def commander_missing(self, *names, note=""):
        """Explain why none of these commanders was found in the grid, and what can be picked instead."""
        from ..screen.commander import available_portraits
        unlock = {band["name"]: band.get("unlockDesc") for band in map(self.gd.band, self.gd.band_ids())}
        tried = {name: unlock.get(name) for name in names}
        listed = "、".join(f"「{name}」（{condition or '无需解锁'}）" for name, condition in tried.items())
        portraits = available_portraits(tried)
        if unseen := "、".join(f"「{name}」" for name in tried if name not in portraits):
            # The scan could not have found these, so it says nothing about the account.
            reason = f"脚本缺少{unseen}的头像模板，无法在列表中识别"
        else:
            reason = "账号可能尚未解锁" if all(tried.values()) else "可能是头像未能识别"
            reason += note
        supported = [self.gd.band(key)["name"] for key in self.backend.capabilities.targets or ()]
        others = [name for name in supported if name not in tried]
        # Matching a portrait takes 0.3 s per page, time the player needs to pick by hand, so the account's own list
        # stays unread. A commander without an unlock condition is on every account.
        if free := "、".join(f"「{name}」" for name in others if not unlock.get(name)):
            advice = f"当前模型还支持无需解锁的{free}，可在启动器或 live.commander 中改选，新局生效"
        elif others:
            advice = "可在启动器或 live.commander 中改选其他已解锁的指挥官，新局生效"
        else:
            advice = "当前模型没有其他可选的指挥官，请先解锁，或换用支持其他指挥官的模型"
        return f"策略列表中未找到指挥官{listed}，{reason}。{advice}。对局仍在进行，请到游戏中手动处理。"

    def io_solo_profile(self, mode_hint):
        self._mode_hint, self._clock_field = mode_hint, None
        self._discount_bonds = lambda: self.state.addon_disabled_bonds
        self._match_bonds = self._choice_bonds

    def io_joint_profile(self, mode_hint, clock_field):
        self._mode_hint, self._clock_field = mode_hint, clock_field
        self._discount_bonds = lambda: self.state.incomplete_bonds
        self._match_bonds = self._roster_bonds

    def _choice_bonds(self, match):
        if self.state.incomplete_bonds is not None:
            match["disabledBonds"] = self.state.incomplete_bonds
        if self.state.bond_choice:
            match["bondChoice"] = self.state.bond_choice
        derived = disabled_bonds_from_choice(match.get("bondChoice"))
        if derived is not None and not match.get("disabledBonds"):
            match["disabledBonds"] = derived
        if self.state.addon_disabled_bonds:
            match["disabledBonds"] = merge_disabled_bonds(match.get("disabledBonds"), self.state.addon_disabled_bonds)

    def _roster_bonds(self, match):
        static = self.gd.mode_inactive_bonds
        incomplete = self.state.incomplete_bonds
        drawn = sorted(set(incomplete) - static) if incomplete is not None else None
        match.update(bondChoice=None, drawnDisabledBonds=drawn, disabledBonds=sorted(static.union(drawn or ())))

    def io_joint_squad(self):
        self._squad_disabled = self.gd.mode_inactive_bonds.union(self.state.incomplete_bonds or ())
        self.facts["squadKnown"] = self.state.incomplete_bonds is not None

    def io_solo_squad(self):
        # The final roster is recorded only after the squad screen.
        pending = self.state.pending_opening or {}
        choice = ({"groups": pending["groups"], "picked": pending["group"]}
                  if "groups" in pending else self.state.bond_choice)
        drawn = disabled_bonds_from_choice(choice)
        addon = pending.get("addonDisabled", self.state.addon_disabled_bonds)
        self._squad_disabled = self.gd.mode_inactive_bonds.union(drawn or (), addon or ())
        self.facts.update(soloDraft=self.backend.capabilities.solo_draft,
                          squadKnown=drawn is not None, squadGroups=bool(pending.get("groups")))

    def io_fixed_squad(self, entry):
        picks = self.backend.capabilities.squad_picks
        catalog = squad_catalog(self.catalog_dir) if picks else {}
        self.facts.update(squadAvailable1=False, squadAvailable2=False)
        override = {}
        for i, name in enumerate(picks, 1):
            op = catalog.get(name)
            self.facts[f"squadAvailable{i}"] = (
                self.facts["squadKnown"] and op is not None and not self.rules.plan.excluded(op, self._squad_disabled))
            override[f"Entry.SquadName{i}"] = {"expected": [f"^{re.escape(name)}$"]}
        result = self.io_phase_entry(entry, override)
        if result.finished("Entry.SquadConfirm"):
            clicked = {node.name for node in result.nodes if node.completed and node.action and node.action.success}
            self.state.pending_squad_clicks = [
                i for i in range(1, len(picks) + 1) if f"Entry.SquadPick{i}" in clicked
            ]
            if self.state.pending_opening is not None:
                self.state.pending_opening["squadPicks"] = [picks[i - 1] for i in self.state.pending_squad_clicks]
            self.save()

    def io_draft_candidates(self, entry):
        from ..screen.navigation.squad import read_candidates

        catalog = squad_catalog(self.catalog_dir)
        eligible = [name for name, op in catalog.items() if not self.rules.plan.excluded(op, self._squad_disabled)]
        self.facts["phaseNode"], self._squad_page = read_candidates(self.tasker, entry, eligible)

    def io_draft_submit_squad(self):
        from ..screen.navigation.squad import submit_squad

        pending, off, page = self.state.pending_opening, self._squad_disabled, self._squad_page
        if page is None:
            raise Stop("Squad candidates missing from the opening receipt")
        catalog = squad_catalog(self.catalog_dir)
        candidates = [dict(name=name, profession=catalog[name].get("profession"),
                           bonds=[b for b in catalog[name].get("bonds") or [] if b not in off])
                      for name in page["positions"]]
        state = solo_view(self.gd, dict(groups=pending["groups"], bossId=pending.get("bossId"),
                                        disabledAddonBonds=sorted(off)))
        state["match"]["bondChoice"]["picked"] = pending["group"]
        state["match"]["priorityBond"] = pending.get("priorityBond")
        state["self"].update(bandId=self.state.band_id or pending["band"], squadCandidates=candidates)
        options = squad_options(page["positions"])
        selected = select_option(self.backend, "squad", state, options)
        submit_squad(self.tasker, page, selected["picks"])
        pending["squadPicks"] = selected["picks"]
        self.save()

    def io_solo_roster(self):
        opening = self.state.pending_opening
        self.use_mode(opening["modeId"])
        self.state.bond_choice = {"groups": opening["groups"], "picked": opening["group"]}
        self.state.addon_disabled_bonds = opening["addonDisabled"]
        self.state.boss_id = opening["bossId"]

    def io_multi_briefing(self):
        from ..screen.navigation.briefing import confirm_multi_briefing
        self.reader.mode_id_hint = None
        self.facts.update(start="current", noMode=False, jointOpening=True, noBand=True)
        briefing = confirm_multi_briefing(self.tasker, self.reader)
        self.use_mode(briefing["modeId"])
        self.route_opening(briefing["incompleteBonds"])
        game = max((index for index, _ in self.game_checkpoints()), default=-1) + 1
        self.state = GameState(game=game, mode_id=self.gd.mode_id, boss_id=briefing["bossId"],
                               primary_vote=self.take_primary_vote(),
                               incomplete_bonds=briefing["incompleteBonds"])
        self.track = Track(self.gd)
        self.state.pending_opening = {"modeId": self.gd.mode_id}
        self.save()

    def io_attach(self):
        self.reader.mode_id_hint = None
        self.facts.update(start="attach", jointOpening=self.facts["multi"], noBand=True)
        game = max((index for index, _ in self.game_checkpoints()), default=-1) + 1
        self.state = GameState(game=game)
        self.route_opening(None)
        self.reader.bind_stand_ins(self.state.stand_ins)
        self.track = Track(self.gd)

    def io_joint_commander(self, entry, resume=False):
        from ..screen.commander import select
        locked = set(self.router.locked) if self.router else None
        try:
            while True:
                opening = {"config": {"modeId": self.gd.mode_id, "difficulty": self.gd.difficulty},
                           "match": {"round": 0, "bossId": self.state.boss_id}, "self": opening_view(self.gd)}
                band, options, _ = self.apply_target_commander(
                    *self.opening_commander_options(opening, self.state.game))
                name = self.gd.band(band)["name"]
                try:
                    choice = select(self.tasker, name, fallback_names=tuple(options), entry=entry, resume=resume)
                    break
                except CommanderMissing as error:
                    if not self.next_backend((band, *options.values()), self.state.incomplete_bonds):
                        raise Stop(self.commander_missing(name, *options, note="，或已被队友选走")) from error
                    resume = True  # The grid was left at its end.
        finally:
            if self.router:
                self.router.locked = locked  # A teammate holds a commander for this match only.
        self.state.band_id = next((key for key in self.gd.band_ids()
                                   if self.gd.band(key)["name"] == choice["commander"]), None)
        self.facts["noBand"] = self.state.band_id is None
        self.log({"screen": "strategySelection", "decision": "commander", "action": choice["commander"]})
        if self.state.pending_opening:
            self.save()

    def io_attach_roster(self, entry):
        observed = self._attach_observation = self.read_observation(entry=entry)
        mode = observed["config"].get("modeId")
        rnd = self.state.round = observed["match"]["round"]  # a refused takeover reports the round it read
        record = self.reader.mode_records.get(mode, {})
        self.facts.update(observedMulti=mode in MULTI_MODES,
                          knownRound=type(rnd) is int and str(rnd) in record.get("rounds", {}))
        supplied = getattr(self.a, "attach_stage", None)
        stage = f"act3autochess_{supplied}" if supplied else observed["match"].get("stageId")
        self.facts["knownStage"] = stage in (record.get("stages") or ())
        observed["match"]["stageId"] = stage

    def io_attach_state(self):
        observed = self._attach_observation
        self._attach_observation = None
        self.use_mode(observed["config"]["modeId"])
        self.apply_observation(observed)

    def io_attach_info(self):
        result = self.flow("inspect-info", inspection_reader=self.reader, expected_round=self.state.round)
        self._attach_info = result["inspection"]["match"]
        self.state.boss_id = self._attach_info.get("bossId")

    def io_joint_info(self):
        roster = self._attach_info.get("bondRoster")
        if not roster:
            raise Stop("Joint roster unavailable")
        self.state.boss_id = roster["bossId"]
        self.state.incomplete_bonds = roster["incompleteBonds"]

    def io_solo_info(self):
        self.state.incomplete_bonds = self._attach_info.get("disabledBonds")

    def io_attach_finish(self):
        rnd = self.state.round
        self.route_opening(self.state.incomplete_bonds, self.state.band_id)
        if self.facts["screen"] == "preparation":
            self.start_prep_timer(rnd, self._snapshot_at)
        self._fresh_opening = self._match_start_owed = False
        self.facts.update(start="current", noMode=False, noBand=False)
        self.log({"screen": "preparation", "round": rnd, "decision": "match attached",
                  "result": {"mode": self.state.mode_id, "band": self.state.band_id,
                             "stage": self.state.stage_id, "shopLevel": self.state.shop_level}})
        self.save()
        self.events.emit("phase", self.state.game, rnd, phase="preparation")
        if self.primary_poll:
            self.primary_poll.start()

    def io_opening_finish(self):
        opening = self.state.pending_opening or {}
        self.state.lp0 = self.gd.start_lp(self.state.band_id)
        self.state.shop_level = self.state.shop_level_round = 1
        self.state.command_price_unknown = False
        self.state.pending_opening = None
        self.reader.bind_stand_ins(self.state.stand_ins)
        self.reader.stage_hint = None
        self.reader.deploy_cap_floor = 0
        self.reader.reward_kind_hint = None
        self._fresh_opening = True
        self._match_start_owed = False
        self.log({"screen": "briefing", "decision": "match start",
                  "action": {"mode": self.gd.mode_id, "band": self.state.band_id,
                             "requestedBand": opening.get("band"), "weights": opening.get("weights"),
                             "squadPicks": opening.get("squadPicks"),
                             "group": opening.get("group"), "priorityBond": opening.get("priorityBond"),
                             "primaryVote": self.state.primary_vote,
                             "disabledAddon": self.state.addon_disabled_bonds,
                             "incompleteBonds": self.state.incomplete_bonds}})
        self.save()
        self.events.emit("phase", self.state.game, 1, phase="new_game")
        if self.primary_poll:
            self.primary_poll.start()

    def opening_bond_choice(self, state, highlighted):
        return self.backend.opening_bond_choice(state, highlighted, self.rules)

    def opening_commander_options(self, state, game):
        return self.backend.commander_options(state, game, self.rules, self.SEED)

    def opening_commander_fallbacks(self, options):
        return tuple(options) if self.mode == "auto" else ()

    # ---------- configured opening targets (live.commander / live.bond) ----------
    def target_id(self, kind):
        """Resolve live.commander or live.bond, given as an id or a displayed name, against the catalog."""
        if self.router:
            return None
        value = getattr(self.a, "commander" if kind == "band" else "bond", None)
        if not value:
            return None
        table = self.gd.raw.get(kind + "s") or {}
        if value in table:
            return value
        found = [key for key, info in table.items() if (info or {}).get("name") == value]
        if len(found) != 1:
            raise Stop(f"Unknown target {'commander' if kind == 'band' else 'bond'} {value!r}")
        return found[0]

    def take_primary_vote(self):
        """A configured bond outranks the danmaku poll."""
        vote = self.primary_poll.take() if self.primary_poll else None
        bond = self.target_id("bond")
        if bond and "primaryVote" in self.backend.capabilities.controls:
            return {"counts": {bond: 1}, "source": "config"}
        return vote

    def apply_target_bond(self, state, opening):
        bond = self.target_id("bond")
        if not bond:
            return opening
        _, options = group_options(state["match"], bond)
        selected = next((opt for opt in options if opt["group"] == opening["group"]), options[0])
        return {"group": selected["group"], "bond": bond, "disabledBonds": selected["disabledBonds"]}

    def apply_target_commander(self, band, options, weights):
        target = self.target_id("band")
        if not target:
            return band, options, weights
        name = self.gd.band(target)["name"]
        return target, {name: target}, {**(weights or {}), "source": "config", "forced": target}

    # ---------- combat drafts ----------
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
        s = self.read()
        if self.state.mode_id is None and s["config"].get("modeId") is not None:
            self.use_mode(s["config"]["modeId"])
        s["match"]["round"] = self.draft_round(s["match"], kind)
        s["match"]["stageId"] = self.state.stage_id
        st = self.screen_state(s)
        cards = (st["match"].get("sp") or {}).get("cards") or []
        self.model_state = st
        self.facts.update(draftKind=kind, cardsVisible=any(cards), cardsComplete=bool(cards) and all(cards))

    def io_draft_unread(self):
        raise Retry(f"The {self.facts['draftKind']} cards could not be read")

    def io_draft_decide(self):
        st = self.model_state
        cards = st["match"]["sp"]["cards"]
        self.action, self.row = self.decide(st, "card")
        self.offer = cards[self.command["slot"]]

    def io_blind_pick(self):
        """Take the middle card when none can be read. Its effect is unknown, so reread the holdings."""
        from ..screen.session import run
        kind = self.facts["draftKind"]
        with device_action(self.state, self.save, kind, ("hand", "board", "temp")):
            if not run(self.tasker, "Draft.BlindPick").succeeded:
                raise Stop(f"The {kind} cards could not be read and the middle card could not be confirmed")
        self.mark_holdings_dirty("hand", "board", "temp")
        self.log({"screen": "draft", "round": self.state.round, "decision": "blind pick", "result": {"kind": kind}})

    def io_draft_reread(self):
        self.log({"screen": "specialSelection", "round": self.state.round, "decision": "card not taken",
                  "error": self.facts["draftError"], "result": {"attempt": self.facts["draftAttempt"]}})

    def io_draft_failed(self):
        self.facts["screen"] = "specialSelection"
        raise Stop(self.facts["draftError"])

    def io_draft_submit(self, kind, entry, pending):
        st, row, card = self.model_state, self.row, self.offer
        tactic = kind == "tactic"
        areas = ("hand", "board", "temp") if tactic else ()
        with device_action(self.state, self.save, kind, areas):
            rec = self.flow(f"select-{kind}", slot=card["idx"], expected_id=card["id"], expected_round=st["match"]["round"],
                            draft_entry=entry, draft_card=card, inspection_reader=self.reader)
            if tactic:
                if self.state.session is None:
                    self.start_simulation(st)
                self._issue(dict(op="choice", card=dict(kind="tactic", id=card["id"])))
            else:
                self.track.record_bounty(rec)
            self.state.round = rec["round"]
        self._draft_binding = (entry, pending, f"select-{kind}", card["idx"], card["id"], rec["round"])
        self.log({**row, "decision": "tactic draft" if tactic else row["decision"], "result": rec})

    def io_draft_phase(self, entry):
        """Expose the preceding command only to its own next phase entrance."""
        from ..screen.flow import NavigationRecognition, draft_positions
        from ..screen.session import task_recognition

        source, pending, action, slot, card_id, rnd = self._draft_binding
        self._draft_binding = None
        recognition = NavigationRecognition(self.slots["buttons"], action, None, self.reader, rnd,
                                            bounty=(slot, card_id))
        with task_recognition(self.tasker, "ArkNavigation", recognition):
            binding = draft_positions(self.tasker, source)[slot]["bind"]
            self.io_phase_entry(entry, {pending: {"enabled": True}, **binding})

    def io_supply_encode(self):
        s = self.read()
        offers = s.get("equipmentOffers") or []
        if not offers:
            raise Retry("No equipment offer could be identified")
        rnd = self.draft_round(s["match"], "supply")
        decision = {"screen": "equipmentSelection", "round": rnd, "decision": "supply draft"}
        if self.backend.capabilities.supply == "model":
            s["match"]["round"] = rnd
            s["match"]["stageId"] = self.state.stage_id
            st = self.screen_state(s)
            cards = [None] * (max(offer["idx"] for offer in offers) + 1)
            for offer in offers:
                cards[offer["idx"]] = {**offer, "kind": "item", "price": 0}
            st["match"].update(sp={"cards": cards, "taken": {}}, spRound=True)
            action, row = self.decide(st, "card")
            offer = cards[self.command["slot"]]
            decision = {**row, **decision}
        else:
            offer = max(offers, key=lambda card: (
                not (card["kind"] or "").startswith("consume_on_equip"), card["tier"] or 0, -card["idx"],
            ))
        self.offer, self.row = offer, decision

    def io_supply_submit(self, entry, pending):
        offer, decision = self.offer, self.row
        rnd = decision["round"]
        with device_action(self.state, self.save, "supply", ("temp",)):
            receipt = self.flow("select-equipment", slot=offer["idx"], expected_id=offer["id"], expected_round=rnd,
                                draft_entry=entry, draft_card=offer, inspection_reader=self.reader)
            self.state.round = receipt["round"]
            if self.state.session is not None:
                self._issue(dict(op="gain", source="choice", grants=[dict(kind="item", id=receipt["cardId"])]),
                            affected=("temp",))
            else:
                self.mark_holdings_dirty("temp")
        self._draft_binding = (entry, pending, "select-equipment", offer["idx"], offer["id"], receipt["round"])
        self.log({**decision, "result": receipt})
