"""Run the anchored MaaFramework navigation pipeline."""

import json
from pathlib import Path
from types import SimpleNamespace

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..core.wave import match_preview
from .navigation.bounty import MULTI_SLOTS, SLOTS as BOUNTY_SLOTS
from .navigation.boss_timing import BossTiming
from .navigation.briefing import (choose_bond_group, confirm_multi_briefing, inspect_briefing, is_multi_roster,
                                  read_multi_bonds)
from .commander import select as select_commander
from .live_bridge import dispatch
from .native import MIN_NAME_SCORE, Frame, recognition_data
from .recognition.names import match_name
from .read import Reader, clean, integer, read_screen
from .session import run as run_task, task_recognition
from .state import BRIEFING_ACTIONS, INSPECTIONS, screen_snapshot


ENTRIES = {
    "observe": "Observe.Scene",
    "before": "Observe.Before",
    "enter-layout": "Entry.EnterLayout",
    "open-entrance": "Entry.OpenEvent",
    "close-panel": "Panel.ClosePanel",
    "inspect-info": "Panel.InspectMatchInfo",
    "inspect-enemies": "Panel.InspectEnemies",
    "inspect-bond": "Panel.InspectBond",
    "start-battle": "Battle.StartBattle",
    "ready-battle": "Battle.ReadyBattle",
    "wait-battle": "Battle.WaitBattle",
    "return-home": "Result.Exit",
    "leave-match": "Interrupt.Leave",
    "interrupt-match": "Interrupt.End",
    "select-bounty": "Bounty.Select",
    "select-equipment": "Supply.Select",
    "select-tactic": "Tactic.Select",
    "recover-match": "Recovery.Route",
}
MULTI_DRAFT_ENTRIES = ("Bounty.MultiSelect", "Tactic.MultiSelect", "Supply.Submit")
DRAFT_ACTIONS = {"select-bounty", "select-equipment", "select-tactic"}


def navigate_event_entrance(tasker: Tasker, *, multiplayer: bool, launch: bool = False) -> None:
    mode = "Multi" if multiplayer else "Solo"
    entry = f"Entry.{'Launch' if launch else 'Navigate'}{mode}Entrance"
    terminal = "Lifecycle.MultiEntrance" if multiplayer else "Lifecycle.Entrance"
    job = run_task(tasker, entry)
    if not job.finished(terminal):
        raise RuntimeError(f"Event entrance navigation stopped at {job.last or entry}")


ERRORS = {
    "Entry.StartTimedOut": "开始模拟超时，未识别到简报、指挥官选择、编队或休整界面",
    "Recovery.TimedOut": "断线重连超时，未识别到对局画面",
    "Entry.SavedMatch": "A saved match is displayed at the entrance; no opening input was sent",
    "Observe.UnexpectedScreen": "Expected the preparation screen or a supported panel",
    "Entry.BriefingPassed": "The opening has already passed briefing",
    "Entry.SquadPassed": "The opening has already passed squad selection",
    "Battle.WaitExpired": "The requested battle or post-battle phase was not verified",
    "Bounty.ConfirmationUnavailable": "Bounty selection interrupted before confirmation: no confirmation button recognized for the chosen card",
}
ENTRY_CHECKPOINTS = ("briefing", "squadSelection")


def draft_binding(source, slot):
    """Encode the selected card layout for the device task. No default confirmation."""
    node = {
        "Bounty.Select": "Scene.PendingBounty", "Bounty.MultiSelect": "Scene.PendingMultiBounty",
        "Tactic.Select": "Scene.PendingTactic", "Tactic.MultiSelect": "Scene.PendingMultiTactic",
        "Supply.Select": "Scene.PendingSupply",
        "Supply.Submit": "Scene.PendingMultiSupply",
    }[source]
    override = {node: {"enabled": True}}
    if source in MULTI_DRAFT_ENTRIES:
        override["Bounty.MultiConfirm"] = {"roi": multi_confirm_roi(slot)}
    return override


def multi_confirm_roi(slot):
    row, col = divmod(slot, len(BOUNTY_SLOTS))
    return [173 + 342 * col, 307 + 297 * row, 289, 62]


class NavigationRecognition(CustomRecognition):
    def __init__(self, buttons: dict, action: str, bond: str | None, reader: Reader | None,
                 expected_round: int | None = None, *, bounty: tuple[int, str] | None = None):
        super().__init__()
        self.buttons = buttons
        self.action = action
        self.bond = bond
        self.reader = reader
        self.expected_round = expected_round
        self.bounty = bounty
        self.started_round = None
        self.ready_round = None
        self.snapshot = None
        self.stage_id = None
        self.inspection = None
        self.inspection_error = None
        self.steps = []
        self.boss_timing = None

    def point(self, name: str) -> tuple[int, int, int, int]:
        x, y = self.buttons[name]["center"]
        return x, y, 1, 1

    def panel_result(self, frame: Frame, action: str, target: tuple):
        if self.action == action and self.reader is not None:
            try:
                if action == "inspect-info" and is_multi_roster(frame, overlay=True):
                    roster = read_multi_bonds(frame, self.reader, overlay=True,
                                              mode_id=getattr(self.reader, "mode_id_hint", None))
                    if roster is None:
                        raise RuntimeError("The cooperative bond roster was incomplete or unreadable")
                    inspection = {"match": {"bossId": roster["bossId"], "bondRoster": roster}}
                else:
                    inspection = self.reader.read(frame)
                return self.AnalyzeResult(target, {"inspection": inspection})
            except (OSError, RuntimeError, ValueError) as error:
                return self.AnalyzeResult(target, {"inspectionError": str(error)})
        return target

    def collect_results(self, nodes):
        self.snapshot = self.stage_id = self.inspection = self.inspection_error = None
        for node in nodes:
            if not node.completed:
                continue
            for data in recognition_data(node.recognition):
                if "readyRound" in data:
                    self.started_round = data["readyRound"]
                if node is nodes[-1] and "snapshot" in data:
                    self.snapshot = data["snapshot"]
                    self.stage_id = data.get("stageId")
                if "inspection" in data:
                    self.inspection = data["inspection"]
                if "inspectionError" in data:
                    self.inspection_error = data["inspectionError"]
                if "scrolledEnemies" in data and self.inspection is not None:
                    kinds, ambiguous = data["scrolledEnemies"]
                    self.inspection["enemyKinds"] = sorted(set(self.inspection["enemyKinds"]) | set(kinds))
                    self.inspection["ambiguousEnemyNames"].update(ambiguous)

    @staticmethod
    def selected_bond(frame: Frame) -> tuple[int, int, int, int] | None:
        result = frame.node("Screen.BondUnderline")
        low, high = frame.attach("Screen.BondUnderline")["widths"]
        boxes = [row.box for row in result.filtered_results if low <= row.box[2] <= high] if result else []
        if len(boxes) != 1:
            return None
        x, _, width, _ = boxes[0]
        return x + width // 2, frame.attach("Screen.BondRing")["clickY"], 1, 1

    def named_bond(self, frame: Frame) -> tuple | None:
        if self.reader is None:
            return None
        ring = frame.attach("Screen.BondRing")
        candidates = [box[0] + ring["centerOffset"] for box in self.reader.bond_boxes(frame)
                      if match_name(clean(frame.text("Screen.BondName", roi=box, min_score=MIN_NAME_SCORE)),
                                    self.reader.bonds) == self.bond]
        return (candidates[0], ring["clickY"], 1, 1) if len(candidates) == 1 else None

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult | tuple | None:
        if argv.image.shape != (720, 1280, 3):
            return None
        frame = Frame(context, argv.image)
        kind = json.loads(argv.custom_recognition_param)
        hit = (0, 0, 1, 1)
        if kind == "bossTiming":
            if self.boss_timing is not None:
                self.boss_timing.sample(frame)
            return None
        if kind == "savedRound":
            # A readable saved round marks a resumable record; the caller reads which round it is.
            return hit if integer(frame.text("Entry.ResumeSoloText"), r"当前回合([0-9]+)") is not None else None
        if isinstance(kind, dict) and "screens" in kind:
            snapshot = screen_snapshot(frame)
            if snapshot["screen"] not in kind["screens"]:
                return None
            if kind.get("round") == "expected":
                current = snapshot["round"]
                if current is None or (self.expected_round is not None and current != self.expected_round):
                    return None
            if "battleRound" in kind:
                current = snapshot["round"]
                if current is None:
                    relation = "unreadable"
                elif self.started_round is not None and current > self.started_round:
                    relation = "later"
                else:
                    relation = "notLater"
                if relation not in kind["battleRound"]:
                    return None
            return self.AnalyzeResult(hit, {"snapshot": snapshot})
        if kind == "bountyConfirm" and self.bounty is not None:
            slot, _ = self.bounty
            multi = self.action == "select-equipment" and frame.hit("Bounty.MultiTurn")
            labels = frame.rows("Bounty.MultiConfirm" if multi else f"Bounty.Confirm{BOUNTY_SLOTS[slot]}")
            return tuple(labels[0].box) if len(labels) == 1 else None
        if kind == "bountyTarget" and self.reader is not None and self.bounty is not None:
            slot, card_id = self.bounty
            equipment = self.action == "select-equipment"
            if not equipment and frame.hit("Bounty.MultiTurn"):
                # A teammate's pick can finish fading out after the decision frame.
                if not 0 <= slot < MULTI_SLOTS or frame.hit(f"Bounty.MultiTaken{slot}"):
                    return None
            if equipment:
                offer = self.reader.equipment_offer(frame, slot)
            elif self.action == "select-tactic":
                offer = self.reader.tactic_offer(frame, slot)
            else:
                offer = self.reader.bounties.offer(frame, slot)
            if offer is None or offer[0]["id" if equipment else "effectId"] != card_id:
                return None
            return offer[1]
        if kind == "matchInfo":
            return self.point(kind) if frame.hit("Screen.MatchInfoButton") else None
        if kind == "enemyPreviewButton":
            return self.point("enemyPreview") if frame.hit("Screen.EnemyPreviewButton") else None
        if kind == "closeMatchInfo":
            if not frame.hit("Screen.MatchInfoCross"):
                return None
            return self.panel_result(frame, "inspect-info", self.point(kind))
        if kind == "sameReadyRound":
            if not self.expected_round or self.ready_round != self.expected_round:
                return None
            snapshot = screen_snapshot(frame)
            return hit if snapshot["canReady"] and snapshot["round"] == self.expected_round else None
        if kind == "rememberRound":
            current = integer(frame.text("Round.Number"), r"回合([0-9]+)")
            self.ready_round = current
            return self.AnalyzeResult(hit, {"readyRound": current}) if current is not None else None

        if kind == "enemyPreviewScrolled":
            first_page_read = any(
                "inspection" in data
                for node in argv.task_detail.nodes if node.name == "Panel.ScrollEnemyPreview" and node.completed
                for data in recognition_data(node.recognition)
            )
            if first_page_read and self.reader is not None and frame.hit("Screen.EnemyPanel"):
                return self.AnalyzeResult(self.point("enemyPreview"),
                                          {"scrolledEnemies": self.reader.read_enemy_kinds(frame)})
            return None

        if kind == "namedBond":
            return self.named_bond(frame)
        if kind == "snapshot":
            snapshot = screen_snapshot(frame)
            if snapshot.get("leaderBattle") and self.started_round is not None:
                snapshot["round"] = self.started_round
            stage = None
            if snapshot["screen"] == "preparation":
                stage = (self.reader.stage_hint if self.reader else None) or frame.stage_id()
                if self.action == "observe":
                    snapshot["prepSeconds"] = integer(frame.text("Screen.PrepSeconds", min_score=0.95))
            return self.AnalyzeResult(hit, {"snapshot": snapshot, "stageId": stage})
        if kind == "preparation":
            return hit if frame.hit("Rest.Text") and frame.in_preparation() else None
        if kind == "enemyPreview":
            # Ask for this panel alone; classifying every screen costs far longer.
            return (self.panel_result(frame, "inspect-enemies", self.point(kind))
                    if frame.hit("Screen.EnemyPanel") else None)
        screen = frame.scene()
        if kind == "bondDetail":
            target = self.selected_bond(frame) if screen == kind else None
            return self.panel_result(frame, "inspect-bond", target) if target else None
        return None


def run_navigation(tasker: Tasker, recognition: NavigationRecognition, timeout_ms: int | None = None, *,
                   entry: str | None = None, scroll_preview: bool = False, retry_ready: bool = False,
                   solo: bool = False) -> None:
    entry = entry or ENTRIES[recognition.action]
    if recognition.action == "inspect-enemies" and scroll_preview:
        entry = "Panel.InspectEnemiesScrolled"
    override = {}
    if recognition.action == "ready-battle" and retry_ready:
        override["Battle.ClickReady"] = {"post_delay": 900}
        # On solo AVD use only the same-round retry, never both retry budgets.
        override["Scene.RetryReady"] = {"enabled": True}
        override["Battle.ReadyStalled"] = {"enabled": False}
        # On the solo AVD, a short tap at the edge of the OCR box can
        # leave the funds warning open. Submit the matched prompt once.
        for node in ("Battle.ConfirmReady", "Battle.ResumeReady"):
            override[node] = {"action": "LongPress", "target": [960, 485], "duration": 150}
    if recognition.action == "wait-battle":
        if timeout_ms is not None:
            override["Battle.WaitBattle"] = {"timeout": timeout_ms}
        if solo:
            # Scope these overrides to this wait. Unknown modes, spectators and
            # match recovery still need the complete set of scene transitions.
            for node in ("Multi.Spectating", "Battle.JointDefense", "Battle.WaitingForTeam"):
                override[node] = {"enabled": False}
            override["Result.EndPanel"] = {"any_of": ["Lifecycle.Completed", "Lifecycle.Interrupted"]}
            override["Result.HomeButton"] = {"any_of": ["Interrupt.HomeText"]}
            if recognition.boss_timing is None:
                override["Battle.Wave"] = {"rate_limit": 2500}
    if entry in MULTI_DRAFT_ENTRIES:
        override["Bounty.MultiConfirm"] = {"roi": multi_confirm_roi(recognition.bounty[0])}
    if entry == "Bounty.Select":
        # The raised card no longer has its top edge in this strip (ADB and PC).
        override["InScene.BountyUnselected"] = {"roi": [341 + 311 * recognition.bounty[0], 239, 95, 20]}
    if recognition.action == "select-equipment" and entry == "Supply.Select":
        override["Supply.SendConfirm"] = {"target": [317 + 342 * recognition.bounty[0], 483]}
    if recognition.boss_timing is not None:
        override["Battle.BossTiming"] = {"enabled": True}
        # The boss clock samples short-lived result text on these same frames.
        if recognition.action == "wait-battle":
            for node in ("Battle.Wave", "Battle.JointDefense"):
                override[node] = {"rate_limit": 650}
    with task_recognition(tasker, "ArkNavigation", recognition):
        job = run_task(tasker, entry, override)
        steps = job.nodes
    recognition.collect_results(steps)
    last = job.last
    recognition.steps = job.names
    if job.finished("Live.StopRequested"):
        return
    message = job.failure(ERRORS)
    if message:
        raise RuntimeError(message)
    if recognition.action in DRAFT_ACTIONS:
        if job.finished("Draft.Submitted"):
            return
        if any(node.action is not None and node.action.action != "DoNothing" for node in steps):
            raise RuntimeError(f"Card selection interrupted after {last or entry}")
        raise RuntimeError("The card slot and ID did not match again; no input was sent")
    if recognition.action in {"start-battle", "ready-battle"}:
        if job.finished("Battle.ReadySubmitted") and recognition.started_round is not None:
            return
        raise RuntimeError("Ready input did not complete")
    # Pipeline selects the exit. Only reads need a snapshot, panel actions return a receipt.
    if not job.succeeded or (recognition.snapshot is None and recognition.action not in INSPECTIONS
                             and recognition.action != "close-panel"):
        raise RuntimeError(f"Navigation stopped at {last or entry}")


def observe_snapshot(tasker: Tasker) -> dict:
    """Read one live-loop screen snapshot without sending device input."""
    recognition = NavigationRecognition({}, "observe", None, None)
    try:
        run_navigation(tasker, recognition, 6000)
    except RuntimeError:
        return {"screen": "unknown", "round": None, "canReady": False}
    return recognition.snapshot


def enter_layout(tasker: Tasker, slots: dict, catalog: Path, timeout_ms: int, *,
                 commander: str | None, stop_at: str | None,
                 bond_group: int | None, commander_fallbacks: tuple[str, ...] = (),
                 expected_groups: list[list[str]] | None = None, launch: bool = False,
                 restart: bool = False, confirm_interrupt: bool = False) -> dict:
    if restart and confirm_interrupt is not True:
        raise ValueError("Pass confirm_interrupt=True to settle the current saved match")
    if restart and stop_at != "briefing" and not clean(commander or ""):
        raise ValueError("Supply the new commander name or stop at briefing")
    if stop_at is not None and stop_at not in ENTRY_CHECKPOINTS:
        raise ValueError("Opening checkpoint must be briefing or squadSelection")
    if bond_group is not None and (type(bond_group) is not int or bond_group not in (0, 1)):
        raise ValueError("Bond group must be 0 or 1")
    if stop_at == "briefing" and bond_group is not None:
        raise ValueError("Stopping before briefing confirmation conflicts with choosing a bond group")

    facts = {"launch": launch, "restart": restart, "stopAt": stop_at, "chooseGroup": bond_group is not None}
    result = {"before": {"screen": "unknown", "round": None, "canReady": False}, "steps": []}
    expected_round = None
    interruption = None

    def observe_before():
        nonlocal expected_round
        nav = NavigationRecognition(slots["buttons"], "before", None, None)
        run_navigation(tasker, nav, timeout_ms)
        result["before"] = nav.snapshot
        expected_round = nav.snapshot["round"]

    def interrupt(first_round):
        nonlocal interruption, expected_round
        before = result["before"]
        nav = NavigationRecognition(slots["buttons"], "interrupt-match", None, None, before["round"])
        run_navigation(tasker, nav, timeout_ms)
        interruption = {"before": before, "after": nav.snapshot, "steps": nav.steps}
        result["before"] = nav.snapshot
        expected_round = first_round

    def navigate(entry):
        nav = NavigationRecognition(slots["buttons"], "enter-layout", None, None, expected_round)
        run_navigation(tasker, nav, timeout_ms, entry=entry)
        facts["phaseNode"] = nav.steps[-1]
        result["steps"].extend(nav.steps)
        result["after"] = nav.snapshot

    def choose_group():
        choice = choose_bond_group(tasker, Reader(catalog, slots), bond_group, expected_groups=expected_groups)
        result["bondChoice"] = choice["bondChoice"]
        result["steps"].extend(choice["steps"])

    def choose_commander():
        if not commander:
            raise RuntimeError("At commander selection; pass --commander with the displayed name to continue")
        result["commander"] = select_commander(tasker, commander, fallback_names=commander_fallbacks)

    port = SimpleNamespace(tasker=tasker, io_before=observe_before, io_interrupt=interrupt, io_navigate=navigate,
                           io_choose_group=choose_group, io_choose_commander=choose_commander)
    try:
        dispatch(port, "Layout.Open", facts)
    except RuntimeError as error:
        if interruption is not None:
            raise RuntimeError(f"The fresh entrance was verified; continue opening with enter-layout: {error}") from error
        raise
    if interruption is not None:
        return {"interruption": interruption, "opening": result, "after": result["after"]}
    return result


def wait_battle_result(tasker, buttons, battle_round, timeout_ms, boss_timing, *, solo=False):
    """Enter the native result wait with the round from the ready receipt or battle entry."""
    recognition = NavigationRecognition(buttons, "wait-battle", None, None)
    recognition.started_round = battle_round
    recognition.boss_timing = boss_timing
    run_navigation(tasker, recognition, timeout_ms, solo=solo)
    if recognition.steps[-1:] == ["Live.StopRequested"]:
        return None
    if boss_timing is not None:
        boss_timing.finish(recognition.snapshot)
    return {"startedRound": battle_round, "after": recognition.snapshot}


def execute(tasker: Tasker, slots: dict, action: str, catalog: Path, bond: str | None,
            timeout_ms: int, *, commander: str | None = None,
            slot: int | None = None, bond_group: int | None = None, stop_at: str | None = None,
            battle_round: int | None = None, confirm_interrupt: bool = False,
            expected_round: int | None = None, scroll_preview: bool = False, expected_id: str | None = None,
            commander_fallbacks: tuple[str, ...] = (),
            expected_groups: list[list[str]] | None = None,
            boss_timing: BossTiming | None = None, inspection_reader: Reader | None = None,
            draft_card: dict | None = None, draft_entry: str | None = None, launch: bool = False,
            retry_ready: bool = False) -> dict:
    buttons = slots["buttons"]
    if action == "close-panel":
        recognition = NavigationRecognition(buttons, action, None, None)
        run_navigation(tasker, recognition, timeout_ms)
        return recognition.snapshot if recognition.snapshot is not None else {"submitted": True}
    if action == "wait-battle":
        if type(battle_round) is not int or battle_round < 1:
            raise ValueError("wait-battle requires a positive battle round")
        return wait_battle_result(tasker, buttons, battle_round, timeout_ms, boss_timing)
    if action in {"enter-layout", "restart-match"}:
        return enter_layout(tasker, slots, catalog, timeout_ms, commander=commander,
                            stop_at=stop_at, bond_group=bond_group,
                            commander_fallbacks=commander_fallbacks, expected_groups=expected_groups,
                            launch=launch, restart=action == "restart-match", confirm_interrupt=confirm_interrupt)
    if action in DRAFT_ACTIONS and draft_card is not None and type(expected_round) is int and expected_round > 0:
        before = {"screen": {"select-bounty": "bountySelection", "select-equipment": "equipmentSelection",
                             "select-tactic": "tacticSelection"}[action], "round": expected_round}
    elif (type(expected_round) is int and expected_round > 0 and
          (action in {"ready-battle", "start-battle"} or
           action in INSPECTIONS and inspection_reader is not None)):
        # The device entry owns the current scene and round. A separate probe can race the timer.
        before = {"screen": "preparation", "round": expected_round, "canReady": True}
    else:
        # A receipt may start on an unknown overlay. The task owns navigation.
        probe = NavigationRecognition(buttons, "observe" if action == "observe" else "before", None, None)
        run_navigation(tasker, probe, timeout_ms)
        before, stage_id = probe.snapshot, probe.stage_id
    if action == "observe":
        return before

    if action in {"recover-match", "return-home"}:
        recognition = NavigationRecognition(buttons, action, None, None, expected_round)
        run_navigation(tasker, recognition, timeout_ms)
        return {"before": before, "after": recognition.snapshot, "steps": recognition.steps}
    if action in {"leave-match", "interrupt-match"}:
        if action == "interrupt-match" and confirm_interrupt is not True:
            raise ValueError("Pass confirm_interrupt=True to settle the current saved match")
        recognition = NavigationRecognition(buttons, action, None, None, before["round"])
        run_navigation(tasker, recognition, timeout_ms)
        return {"before": before, "after": recognition.snapshot, "steps": recognition.steps}
    if action in BRIEFING_ACTIONS:
        reader = Reader(catalog, slots)
        if action == "inspect-briefing":
            return inspect_briefing(tasker, reader)
        if action == "confirm-multi-briefing":
            return confirm_multi_briefing(tasker, reader)
        if bond_group is None:
            raise ValueError("select-bond-group requires group 0 or 1")
        return choose_bond_group(tasker, reader, bond_group)
    if action in DRAFT_ACTIONS:
        capacity = MULTI_SLOTS if draft_entry in MULTI_DRAFT_ENTRIES else len(BOUNTY_SLOTS)
        if type(slot) is not int or not 0 <= slot < capacity:
            raise ValueError(f"Card selection requires a slot in 0..{capacity - 1}")
        if expected_round is not None:
            before = {**before, "round": expected_round}
        reader = inspection_reader or Reader(catalog, slots)
        if draft_card is not None:
            card = draft_card
            if card.get("idx") != slot or card.get("id") != expected_id or not expected_id:
                raise ValueError("The supplied draft card must match the requested slot and ID")
        elif expected_id is not None:
            card = {"idx": slot, "id": expected_id}
        elif action == "select-equipment":
            raise ValueError("Selecting equipment requires an expected offer ID")
        else:
            state = read_screen(tasker, reader)
            draft = state["match"]["sp"]
            cards = (draft or {}).get("cards") or []
            card = cards[slot] if slot < len(cards) else None
            if not card:
                raise RuntimeError("The requested draft offer could not be read; no input was sent")
        card_id = card["id"]
        recognition = NavigationRecognition(buttons, action, None, reader, before["round"], bounty=(slot, card_id))
        run_navigation(tasker, recognition, timeout_ms, entry=draft_entry)
        return {"slot": slot, "cardId": card_id, "card": card, "round": before["round"],
                "before": before, "submitted": True, "steps": recognition.steps}

    reader = (inspection_reader or Reader(catalog, slots)) if action in INSPECTIONS else None
    recognition = NavigationRecognition(buttons, action, bond, reader, before["round"])
    recognition.boss_timing = boss_timing
    run_navigation(tasker, recognition, timeout_ms, retry_ready=retry_ready,
                   scroll_preview=action == "inspect-enemies" and scroll_preview)
    after = recognition.snapshot
    if action == "open-entrance":
        return {"before": before, "after": after, "steps": recognition.steps}
    if action in {"start-battle", "ready-battle"}:
        return {"startedRound": recognition.started_round, "submitted": True}
    if action == "inspect-enemies":
        inspection = recognition.inspection
        if inspection is None:
            raise RuntimeError(recognition.inspection_error or "Enemy preview frame was not read")
        result = {"inspection": inspection, "submitted": True, "steps": recognition.steps,
                  "kinds": inspection.pop("enemyKinds"), "ambiguousEnemyNames": inspection.pop("ambiguousEnemyNames")}
        if inspection_reader is None:
            result["wave"] = match_preview(inspection, stage_id, before["round"])
        return result

    if reader is not None:
        inspection = recognition.inspection
        if inspection is None:
            raise RuntimeError(recognition.inspection_error or "Inspection frame was not recognized")
        if action == "inspect-bond":
            ids = {key for key, _ in reader.bonds.get(bond, [])}
            actual = {row["bondId"] for row in inspection["self"]["bonds"] or []}
            if not ids.intersection(actual):
                raise RuntimeError("Bond detail did not match the requested bond; returned to preparation")
        return {"inspection": inspection, **({"after": after} if after is not None else {"submitted": True})}
    return after
