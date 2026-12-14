"""Match opening, multiplayer briefing/attach, and combat draft flows for Live."""

import re
import time
from functools import lru_cache

from ..core.bond_derive import disabled_bonds_from_choice, merge_disabled_bonds
from ..core.checkpoint import GameState
from ..core.execution import device_action
from ..core.errors import Retry, Stop
from ..core.modes import MULTI_MODES
from ..core.track import Track
from ..adapters.opening import NEWSIM_TRAINING_COMMANDERS, opening_view


@lru_cache(maxsize=2)
def squad_catalog(catalog):
    from ..screen.read import read_json
    operators = read_json(catalog / "backups.json")["diy"]["operators"]
    return {op["name"]: op for op in operators.values()}


class LiveOpeningMixin:
    """Match start, multiplayer opening, commander selection, and combat drafts for Live."""

    def io_enter_briefing(self, entry):
        from ..screen.flow import NavigationRecognition
        from ..screen.session import run, task_recognition

        navigation = NavigationRecognition(self.slots["buttons"], "enter-layout", None, None)
        with task_recognition(self.tasker, "ArkNavigation", navigation):
            job = run(self.tasker, entry)
        if not job.finished("Entry.BriefingCheckpoint"):
            raise Stop(f"Briefing stopped at {job.last or entry}")
        self.facts["screen"] = "briefing"

    def io_read_briefing(self):
        from ..screen.briefing import inspect_solo_briefing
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
        vote = self.take_primary_vote()
        highlighted = b.get("previewSelected")
        opening = (self.backend.opening_bond_choice(s, highlighted, self.rules, vote=vote)
                   if vote else self.opening_bond_choice(s, highlighted))
        opening = self.apply_target_bond(s, opening)
        group = opening["group"]
        s["match"]["bondChoice"] = {"groups": groups, "picked": group}
        s["match"]["disabledBonds"] = opening["disabledBonds"]
        game = max((index for index, _ in self.game_checkpoints()), default=-1) + 1
        band, passive, bw = self.apply_target_commander(*self.opening_commander_options(s, game))
        name = (self.gd.band(band) or {}).get("name")
        if not name:
            name = next(iter(passive), None)
        if not name:
            raise Stop("No catalog commander is available")
        self.state = GameState(game=game, mode_id=self.gd.mode_id, primary_vote=vote, pending_opening={
            "groups": groups, "group": group, "priorityBond": opening["bond"],
            "band": band, "name": name, "passive": passive, "weights": bw,
            "addonDisabled": addon_off, "bossId": b.get("bossId"), "modeId": self.gd.mode_id,
        })
        self.track = Track(self.gd, legacy_equip_snapshot=False)
        self.save()
        self.facts.update(group=group, preview=b.get("previewSelected"), noMode=False, jointOpening=False)

    def io_resume_briefing(self):
        from ..screen.briefing import choose_bond_group
        opening = self.state.pending_opening
        choose_bond_group(self.tasker, self.reader, opening["group"], expected_groups=opening["groups"])

    def io_solo_commander(self):
        from ..screen.commander import select
        opening = self.state.pending_opening
        choice = select(self.tasker, self.slots["commander"], opening["name"], catalog=self.catalog_dir,
                        fallback_names=self.opening_commander_fallbacks(opening["passive"]))
        selected = choice["commander"]
        self.state.band_id = (opening["band"] if selected == opening["name"] else opening["passive"][selected])
        self.facts["noBand"] = False
        self.save()

    def io_squad(self):
        # The final roster is recorded only after the squad screen.
        pending = self.state.pending_opening or {}
        choice = ({"groups": pending["groups"], "picked": pending["group"]}
                  if "groups" in pending else self.state.bond_choice)
        drawn = (self.state.incomplete_bonds if self.facts["jointOpening"]
                 else disabled_bonds_from_choice(choice))
        addon = pending.get("addonDisabled", self.state.addon_disabled_bonds)
        off = self.gd.mode_inactive_bonds.union(drawn or (), addon or ())
        picks = self.backend.capabilities.squad_picks
        catalog = squad_catalog(self.catalog_dir) if picks else {}
        self.facts.update(squadAvailable1=False, squadAvailable2=False)
        override = {}
        for i, name in enumerate(picks, 1):
            op = catalog.get(name)
            self.facts[f"squadAvailable{i}"] = (
                drawn is not None and op is not None and not self.rules.plan.excluded(op, off))
            override[f"Entry.SquadName{i}"] = {"expected": [f"^{re.escape(name)}$"]}
        self.io_phase_entry("Entry.LiveSquad", override)

    def io_solo_roster(self):
        opening = self.state.pending_opening
        self.use_mode(opening["modeId"])
        self.state.bond_choice = {"groups": opening["groups"], "picked": opening["group"]}
        self.state.addon_disabled_bonds = opening["addonDisabled"]
        self.state.boss_id = opening["bossId"]

    def io_multi_briefing(self):
        from ..screen.briefing import confirm_multi_briefing
        self.facts.update(start="current", noMode=False, jointOpening=True, noBand=True)
        briefing = confirm_multi_briefing(self.tasker, self.reader)
        self.use_mode(briefing["modeId"])
        game = max((index for index, _ in self.game_checkpoints()), default=-1) + 1
        self.state = GameState(game=game, mode_id=self.gd.mode_id, boss_id=briefing["bossId"],
                               primary_vote=self.take_primary_vote(),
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
        from ..screen.commander import select
        opening = {"config": {"modeId": self.gd.mode_id, "difficulty": self.gd.difficulty},
                   "match": {"round": 0, "bossId": self.state.boss_id}, "self": opening_view(self.gd)}
        band, options, _ = self.apply_target_commander(*self.opening_commander_options(opening, self.state.game))
        choice = select(self.tasker, self.slots["commander"], self.gd.band(band)["name"],
                        fallback_names=tuple(options), catalog=self.catalog_dir, multiplayer=True)
        self.state.band_id = next((key for key in self.gd.band_ids()
                                   if self.gd.band(key)["name"] == choice["commander"]), None)
        self.facts["noBand"] = self.state.band_id is None
        self.log({"screen": "strategySelection", "decision": "commander", "action": choice["commander"]})
        if self.state.pending_opening:
            self.save()

    def io_joint_roster(self):
        entered_at = time.perf_counter()
        observed = self.read()
        mode, rnd = observed["config"].get("modeId"), observed["match"]["round"]
        if rnd != 1 or mode not in MULTI_MODES:
            raise Stop(f"Joint attach needs round 1, got {rnd}, {mode}")
        self.use_mode(mode)
        self.state.round, self.state.stage_id = rnd, observed["match"]["stageId"]
        self.start_prep_timer(rnd, entered_at)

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
        return self.backend.commander_options(state, game, self.rules, self.SEED, self.rng)

    def opening_commander_fallbacks(self, options):
        return tuple(options) if self.mode == "auto" else ()

    # ---------- configured opening targets (live.commander / live.bond) ----------
    def target_id(self, kind):
        """Resolve live.commander or live.bond, given as an id or a displayed name, against the catalog."""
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
        """A configured bond outranks the danmaku poll in the primary-route order (Lifted)."""
        vote = self.primary_poll.take() if self.primary_poll else None
        bond = self.target_id("bond")
        if bond and "primaryVote" in self.backend.capabilities.controls:
            return {"counts": {bond: 1}, "source": "config"}
        return vote

    def apply_target_bond(self, state, opening):
        bond = self.target_id("bond")
        if not bond:
            return opening
        match = state["match"]
        groups = match["bondChoice"]["groups"]
        fixed = set(match.get("disabledBonds") or []).difference(*groups)
        keep = [i for i in (0, 1) if bond not in fixed.union(groups[1 - i])]
        if not keep:
            raise Stop(f"Target bond {bond} is disabled in this briefing")
        group = opening["group"] if opening["group"] in keep else keep[0]
        return {"group": group, "bond": bond, "disabledBonds": sorted(fixed.union(groups[1 - group]))}

    def apply_target_commander(self, band, options, weights):
        target = self.target_id("band")
        if not target:
            return band, options, weights
        name = self.gd.band(target)["name"]
        return target, {name: target, **options}, {**(weights or {}), "source": "config", "forced": target}

    # ---------- combat drafts ----------
    def io_bounty_turn(self):
        from ..screen.session import run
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
        self.offer, self.model_state = cards[self.command["slot"]], st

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

    def io_supply_submit(self, entry):
        offer, decision = self.offer, self.row
        rnd = decision["round"]
        with device_action(self.state, self.save, "supply", ("temp",)):
            receipt = self.flow("select-equipment", slot=offer["idx"], expected_id=offer["id"], expected_round=rnd,
                                draft_entry=entry, draft_card=offer, inspection_reader=self.reader)
            self.state.round = receipt["round"]
            self.mark_holdings_dirty("temp")
        self.log({**decision, "result": receipt})
