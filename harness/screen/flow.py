"""Run the anchored MaaFramework navigation pipeline."""

import argparse
import json
from pathlib import Path

import numpy as np
from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..core.wave import match_preview
from .bounty import MULTI_SLOTS, SLOTS as BOUNTY_SLOTS
from .boss_timing import BossTiming
from .briefing import choose_bond_group, confirm_multi_briefing, inspect_briefing, is_multi_roster, read_multi_bonds
from .capture import OCR_RESOURCE, add_session_args, session
from .commander import select as select_commander
from .native import MIN_NAME_SCORE, Frame, recognition_data
from .names import match_name
from .read import CATALOG, ROOT, Reader, clean, integer, read_json, read_screen
from .session import run as run_task, task_recognition
from .state import (
    BATTLE_ACTIONS, BRIEFING_ACTIONS, DRAFT_SCREENS, INSPECTIONS, RESULT_SCREENS,
    require_action, require_return,
    screen_snapshot,
)


ENTRIES = {
    "observe": ("Observe.Scene", "Observe.ScenedScreen"),
    "enter-layout": ("Entry.EnterLayout", "Rest.ReturnedRest"),
    "open-entrance": ("Entry.OpenEvent", "Entry.EventEntrance"),
    "close-panel": ("Panel.ClosePanel", "Rest.ReturnedRest"),
    "inspect-info": ("Panel.InspectMatchInfo", "Panel.CloseMatchInfo"),
    "inspect-enemies": ("Panel.InspectEnemies", "Panel.CloseEnemyPreview"),
    "inspect-bond": ("Panel.InspectBond", "Panel.CloseBondDetail"),
    "start-battle": ("Battle.StartBattle", "Battle.ReadySubmitted"),
    "ready-battle": ("Battle.ReadyBattle", "Battle.ReadySubmitted"),
    "wait-battle": ("Battle.WaitBattle", "Battle.RestAfterBattle"),
    "return-home": ("Result.Exit", "Result.ReturnedHome"),
    "leave-match": ("Interrupt.Leave", "Interrupt.SavedEntrance"),
    "interrupt-match": ("Interrupt.End", "Interrupt.NewEntrance"),
    "select-bounty": ("Bounty.Select", "Draft.Submitted"),
    "select-equipment": ("Supply.Select", "Draft.Submitted"),
    "select-tactic": ("Tactic.Select", "Draft.Submitted"),
    "recover-match": ("Recovery.Route", "Recovery.Returned"),
}
DRAFT_ACTIONS = {"select-bounty", "select-equipment", "select-tactic"}


def navigate_event_entrance(tasker: Tasker, *, multiplayer: bool, launch: bool = False) -> None:
    mode = "Multi" if multiplayer else "Solo"
    entry = f"Entry.{'Launch' if launch else 'Navigate'}{mode}Entrance"
    terminal = "Lifecycle.MultiEntrance" if multiplayer else "Lifecycle.Entrance"
    job = run_task(tasker, entry)
    if not job.finished(terminal):
        raise RuntimeError(f"Event entrance navigation stopped at {job.last or entry}")


ERRORS = {
    "Entry.SavedMatch": "A saved match is displayed at the entrance; no opening input was sent",
    "Observe.UnexpectedScreen": "Expected the preparation anchor or a supported panel for close-panel",
    "Panel.PanelNotFound": "Panel did not open after one click",
    "Rest.ActiveNotRecovered": "Panel close clicked once; the preparation anchor was not recovered",
    "Battle.WaitExpired": "The requested battle or post-battle phase was not verified",
}
ENTRY_CHECKPOINTS = {"briefing": "Entry.BriefingCheckpoint", "squadSelection": "Entry.SquadCheckpoint"}
READY_TRANSITION_MS = 8_000


class ReadyAction(CustomAction):
    def __init__(self, navigation):
        super().__init__()
        self.navigation = navigation

    def run(self, context, argv):
        round_number = next((data["readyRound"] for data in recognition_data(argv.reco_detail)
                             if "readyRound" in data), None)
        if round_number is None:
            return False
        click = context.run_action("Battle.ClickReady", argv.box)
        if click is None or not click.success:
            return False
        self.navigation.started_round = round_number
        return True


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
                if "snapshot" in data:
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
        boxes = [row.box for row in result.filtered_results if 45 <= row.box[2] <= 70] if result else []
        if len(boxes) != 1:
            return None
        x, _, width, _ = boxes[0]
        return x + width // 2, 89, 1, 1

    def named_bond(self, frame: Frame) -> tuple | None:
        if self.reader is None:
            return None
        candidates = [box[0] + 27 for box in frame.bond_boxes()
                      if match_name(clean(frame.text("Screen.BondName", roi=box, min_score=MIN_NAME_SCORE)),
                                    self.reader.bonds) == self.bond]
        return (candidates[0], 89, 1, 1) if len(candidates) == 1 else None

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
            current = integer(frame.text("Entry.ResumeSoloText"), r"当前回合([0-9]+)")
            return hit if current is not None and self.expected_round in (None, current) else None
        if kind == "recoverySavedRound":
            saved = integer(frame.text("Entry.ResumeSoloText"), r"当前回合([0-9]+)")
            return hit if saved in (self.expected_round, self.expected_round + 1) else None
        if kind == "recoveryReturned":
            snapshot = screen_snapshot(frame)
            current = snapshot["round"]
            screen = snapshot["screen"]
            same_match = (
                screen in {"preparation", "battle", "settlement"}
                and (current in (self.expected_round, self.expected_round + 1) or snapshot.get("leaderBattle"))
            )
            next_draft = screen in DRAFT_SCREENS and current in (None, self.expected_round + 1)
            return self.AnalyzeResult(hit, {"snapshot": snapshot}) if same_match or next_draft else None
        if kind == "bountyConfirm" and self.bounty is not None:
            slot, _ = self.bounty
            labels = frame.rows(f"Bounty.Confirm{BOUNTY_SLOTS[slot]}")
            return tuple(labels[0].box) if len(labels) == 1 else None
        if kind == "bountyTarget" and self.reader is not None and self.bounty is not None:
            slot, card_id = self.bounty
            equipment = self.action == "select-equipment"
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
        if kind in ("expectedRound", "rememberRound", "laterRound", "startedRound"):
            current = integer(frame.text("Round.Number"), r"回合([0-9]+)")
            if kind == "laterRound":
                advancing = current is not None and self.started_round is not None and current > self.started_round
                return hit if advancing else None
            if kind == "startedRound":
                if self.started_round is not None and (
                    current == self.started_round or current is None and frame.hit("Battle.LeaderActive")
                ):
                    snapshot = {"screen": "battle", "round": self.started_round, "canReady": False}
                    if current is None:
                        snapshot["leaderBattle"] = True
                        if self.boss_timing is not None:
                            self.boss_timing.start(frame)
                    return self.AnalyzeResult(hit, {"snapshot": snapshot})
                return None
            if current is None or self.expected_round is not None and current != self.expected_round:
                return None
            if kind == "rememberRound":
                return self.AnalyzeResult(hit, {"readyRound": current})
            return hit

        if kind == "enemyPreviewScrolled":
            first_page_read = any(
                "inspection" in data
                for node in argv.task_detail.nodes if node.name == "Panel.ScrollEnemyPreview" and node.completed
                for data in recognition_data(node.recognition)
            )
            if first_page_read and self.reader is not None and frame.scene() == "enemyPreview":
                return self.AnalyzeResult(self.point("enemyPreview"),
                                          {"scrolledEnemies": self.reader.read_enemy_kinds(frame)})
            return None

        if kind == "namedBond":
            return self.named_bond(frame)
        if kind in ("snapshot", "returnedRest"):
            if kind == "returnedRest" and not frame.hit("Rest.ActiveText"):
                return None
            snapshot = screen_snapshot(frame)
            if kind == "returnedRest" and snapshot["screen"] != "preparation":
                return None
            if snapshot.get("leaderBattle") and self.started_round is not None:
                snapshot["round"] = self.started_round
            stage = None
            if snapshot["screen"] == "preparation":
                if self.action == "observe":
                    snapshot["prepSeconds"] = integer(frame.text("Screen.PrepSeconds", min_score=0.95))
                stage = (self.reader.stage_hint if self.reader else None) or frame.stage_id()
            return self.AnalyzeResult(hit, {"snapshot": snapshot, "stageId": stage})
        if kind == "preparation":
            return hit if frame.hit("Rest.ActiveText") and frame.scene() == "preparation" else None
        screen = frame.scene()
        if kind == "enemyPreview":
            return self.panel_result(frame, "inspect-enemies", self.point(kind)) if screen == kind else None
        if kind == "bondDetail":
            target = self.selected_bond(frame) if screen == kind else None
            return self.panel_result(frame, "inspect-bond", target) if target else None
        return None


def run_navigation(tasker: Tasker, recognition: NavigationRecognition, timeout_ms: int, *,
                   checkpoint: str | None = None, scroll_preview: bool = False, draft_entry: str | None = None,
                   launch: bool = False) -> None:
    entry, terminal = ENTRIES[recognition.action]
    if recognition.action == "inspect-enemies" and scroll_preview:
        entry = "Panel.InspectEnemiesScrolled"
        terminal = "Panel.CloseEnemyPreviewScrolled"
    if recognition.action == "enter-layout" and checkpoint is not None:
        if launch and checkpoint == "briefing":
            entry = "Entry.LaunchSoloBriefing"
        else:
            entry = {"briefing": "Entry.EnterBriefing", "squadSelection": "Entry.EnterSquad",
                     "afterCommander": "Entry.AfterCommander", "afterCommanderSquad": "Entry.AfterCommanderSquad"}[checkpoint]
    ready_timeout = min(timeout_ms, READY_TRANSITION_MS) if recognition.action == "ready-battle" else timeout_ms
    override = {
        "Battle.ReadyOnce": {"timeout": ready_timeout},
        "Battle.ConfirmReady": {"timeout": ready_timeout},
        "Battle.WaitBattle": {"timeout": timeout_ms},
    }
    if draft_entry:
        entry = draft_entry
    if recognition.action in ("select-bounty", "select-equipment"):
        row, col = divmod(recognition.bounty[0], len(BOUNTY_SLOTS))
        x = 317 + 342 * col
        y = 483
        if entry == "Bounty.MultiSelect":
            y = 338 + 297 * row
            override["Bounty.MultiConfirm"] = {"roi": [x - 144, y - 31, 289, 62]}
        confirm = "Supply.SendConfirm" if recognition.action == "select-equipment" else "Bounty.SendConfirm"
        override[confirm] = {"target": [x, y]}
    if recognition.boss_timing is not None:
        override["Battle.BossTiming"] = {"enabled": True}
    ready_action = ReadyAction(recognition) if recognition.action in {"start-battle", "ready-battle"} else None
    with task_recognition(tasker, "ArkNavigation", recognition, ready_action=ready_action):
        job = run_task(tasker, entry, override)
        steps = job.nodes
    recognition.collect_results(steps)
    last = job.last
    recognition.steps = job.names
    if job.finished("Live.StopRequested"):
        return
    if recognition.action in {"inspect-enemies", "inspect-info", "inspect-bond"} and job.finished(terminal):
        return
    if recognition.action == "close-panel" and job.finished(
            "Panel.CloseEnemyPreview", "Panel.CloseMatchInfo", "Panel.CloseBondDetail", "Command.ClosePanel"):
        return
    if recognition.action in DRAFT_ACTIONS and job.finished("Draft.Submitted"):
        return
    if recognition.action in {"start-battle", "ready-battle"}:
        if job.finished("Battle.ReadySubmitted") and recognition.started_round is not None:
            return
        raise RuntimeError("Ready input did not complete")
    message = job.failure(ERRORS)
    if message:
        if last == "Rest.ReturnedRest":
            message += "; returned to the preparation anchor"
        raise RuntimeError(message)
    opening_stop = (
        recognition.action == "enter-layout"
        and recognition.snapshot is not None
        and last == {"strategySelection": "Entry.CommanderRequired", **ENTRY_CHECKPOINTS}.get(
            recognition.snapshot["screen"]
        )
    )
    battle_stop = recognition.action in BATTLE_ACTIONS and last in {
        "Battle.RestAfterBattle", "Battle.BountyAfterBattle", "Battle.MatchEnded", "Battle.Disconnected",
    }
    if not job.succeeded or (last != terminal and not opening_stop and not battle_stop) or recognition.snapshot is None:
        if recognition.action in DRAFT_ACTIONS:
            if any(node.name.endswith((".ClickSlot", ".ConfirmSlot", ".MultiClick", ".MultiConfirm",
                                       ".SubmitClick", ".SubmitConfirm"))
                   and node.action is not None for node in steps):
                where = last or next((node.name for node in reversed(steps) if node.name), entry)
                raise RuntimeError(f"Card selection did not reach its next screen after {where}")
            raise RuntimeError("The card slot and ID did not match again; no input was sent")
        raise RuntimeError(f"Navigation stopped at {last or entry}")
    if (recognition.action not in BATTLE_ACTIONS | {"observe", "open-entrance", "return-home",
                                                   "leave-match", "interrupt-match", "recover-match"}
            and not opening_stop
            and recognition.snapshot["screen"] != "preparation"):
        raise RuntimeError("Navigation did not finish at the preparation anchor")


def observe_snapshot(tasker: Tasker) -> dict:
    """Read one live-loop screen snapshot without sending device input."""
    recognition = NavigationRecognition({}, "observe", None, None)
    try:
        run_navigation(tasker, recognition, 6000)
    except RuntimeError:
        return {"screen": "unknown", "round": None, "canReady": False}
    return recognition.snapshot


def enter_layout(tasker: Tasker, slots: dict, catalog: Path, before: dict, timeout_ms: int, *,
                 commander: str | None, resource_path: Path, stop_at: str | None,
                 bond_group: int | None, commander_fallbacks: tuple[str, ...] = (),
                 expected_groups: list[list[str]] | None = None, launch: bool = False) -> dict:
    screen = before["screen"]
    if stop_at is not None and stop_at not in ENTRY_CHECKPOINTS:
        raise ValueError("Opening checkpoint must be briefing or squadSelection")
    if bond_group is not None and (type(bond_group) is not int or bond_group not in (0, 1)):
        raise ValueError("Bond group must be 0 or 1")
    if stop_at == "briefing" and bond_group is not None:
        raise ValueError("Stopping before briefing confirmation conflicts with choosing a bond group")
    if (stop_at == "briefing" or bond_group is not None) and screen not in {
        "unknown", "title", "gameHome", "multiEntrance", "entrance", "difficultySelection", "briefing",
    }:
        raise RuntimeError(f"Briefing has already been passed on {screen}; no input was sent")
    if stop_at == "squadSelection" and screen == "preparation":
        raise RuntimeError("Squad selection has already been passed; no input was sent")

    result = {"before": before, "after": before, "steps": []}
    if screen == "preparation":
        require_return("enter-layout", before, before)
        return result

    recognition = NavigationRecognition(slots["buttons"], "enter-layout", None, None)
    checkpoint = "briefing" if bond_group is not None else stop_at
    run_navigation(tasker, recognition, timeout_ms, checkpoint=checkpoint, launch=launch)
    result["steps"] = recognition.steps.copy()
    screen = recognition.snapshot["screen"]
    if bond_group is not None:
        if screen != "briefing":
            raise RuntimeError(f"Opening did not reach briefing; stopped on {screen}")
        choice = choose_bond_group(tasker, Reader(catalog, slots), bond_group, expected_groups=expected_groups)
        result["bondChoice"] = choice["bondChoice"]
        result["steps"].extend(choice["steps"])
        screen = choice["after"]
    if screen == "strategySelection" and stop_at != "briefing":
        if not commander:
            raise RuntimeError("At commander selection; pass --commander with the displayed name to continue")
        result["commander"] = select_commander(tasker, slots["commander"], commander, resource_path=resource_path,
                                               fallback_names=commander_fallbacks, catalog=catalog)
        run_navigation(tasker, recognition, timeout_ms,
                       checkpoint="afterCommanderSquad" if stop_at == "squadSelection" else "afterCommander")
        result["steps"].extend(recognition.steps)
        screen = recognition.snapshot["screen"]

    result["after"] = recognition.snapshot
    if stop_at is not None:
        if screen != stop_at:
            raise RuntimeError(f"Opening did not reach {stop_at}; stopped on {screen}")
    else:
        require_return("enter-layout", before, result["after"])
    return result


def wait_battle_result(tasker, buttons, battle_round, timeout_ms, boss_timing):
    """Enter the native result wait with the round from the ready receipt or battle entry."""
    action = "wait-battle"
    recognition = NavigationRecognition(buttons, action, None, None)
    recognition.started_round = battle_round
    recognition.boss_timing = boss_timing
    run_navigation(tasker, recognition, timeout_ms)
    if recognition.steps[-1:] == ["Live.StopRequested"]:
        return None
    require_return(action, {"round": battle_round}, recognition.snapshot)
    if boss_timing is not None:
        boss_timing.finish(recognition.snapshot)
    return {"startedRound": battle_round, "after": recognition.snapshot}


def execute(tasker: Tasker, slots: dict, action: str, catalog: Path, bond: str | None,
            timeout_ms: int, *, commander: str | None = None, resource_path: Path = OCR_RESOURCE,
            slot: int | None = None, bond_group: int | None = None, stop_at: str | None = None,
            battle_round: int | None = None, confirm_interrupt: bool = False,
            expected_round: int | None = None, scroll_preview: bool = False, expected_id: str | None = None,
            commander_fallbacks: tuple[str, ...] = (),
            expected_groups: list[list[str]] | None = None,
            boss_timing: BossTiming | None = None, inspection_reader: Reader | None = None,
            draft_card: dict | None = None, draft_entry: str | None = None, launch: bool = False) -> dict:
    buttons = slots["buttons"]
    if action == "enter-layout" and launch and stop_at == "briefing":
        before = {"screen": "unknown", "round": None, "canReady": False}
    elif action in DRAFT_ACTIONS and draft_card is not None and type(expected_round) is int and expected_round > 0:
        before = {"screen": {"select-bounty": "bountySelection", "select-equipment": "equipmentSelection",
                             "select-tactic": "tacticSelection"}[action], "round": expected_round}
    elif action == "ready-battle" and type(expected_round) is int and expected_round > 0:
        # Battle.ReadyOnce recognizes the ready button and reads this round before clicking.
        before = {"screen": "preparation", "round": expected_round, "canReady": True}
    elif (action in {"inspect-enemies", "inspect-info"} and inspection_reader is not None
            and inspection_reader.stage_hint and type(expected_round) is int and expected_round > 0):
        # Both panel-opening nodes check the preparation anchor and round before clicking.
        before = {"screen": "preparation", "round": expected_round, "canReady": True}
        stage_id = inspection_reader.stage_hint
    else:
        probe = NavigationRecognition(buttons, "observe", None, None)
        run_navigation(tasker, probe, timeout_ms)
        before, stage_id = probe.snapshot, probe.stage_id
    if action == "observe":
        return before

    require_action(action, before)
    if action in {"recover-match", "return-home"}:
        if action == "recover-match" and (type(expected_round) is not int or expected_round < 1):
            raise ValueError("Reconnection requires the last known round")
        recognition = NavigationRecognition(buttons, action, None, None, expected_round)
        run_navigation(tasker, recognition, timeout_ms)
        return {"before": before, "after": recognition.snapshot, "steps": recognition.steps}
    if action in {"leave-match", "interrupt-match", "restart-match"}:
        if action != "leave-match" and confirm_interrupt is not True:
            raise ValueError("Pass confirm_interrupt=True to settle the current saved match")
        if action == "restart-match":
            if stop_at not in (None, *ENTRY_CHECKPOINTS):
                raise ValueError("Opening checkpoint must be briefing or squadSelection")
            if stop_at == "briefing" and bond_group is not None:
                raise ValueError("Stopping at briefing and confirming a bond group are mutually exclusive")
            if stop_at != "briefing" and not clean(commander or ""):
                raise ValueError("Supply the new commander name or stop at briefing")
            if bond_group is not None and (type(bond_group) is not int or bond_group not in (0, 1)):
                raise ValueError("Bond group must be 0 or 1")
        nav_action = "leave-match" if action == "leave-match" else "interrupt-match"
        recognition = NavigationRecognition(buttons, nav_action, None, None, before["round"])
        run_navigation(tasker, recognition, timeout_ms)
        interruption = {"before": before, "after": recognition.snapshot, "steps": recognition.steps}
        if action != "restart-match":
            return interruption
        try:
            opening = enter_layout(tasker, slots, catalog, recognition.snapshot, timeout_ms,
                                   commander=commander, resource_path=resource_path, stop_at=stop_at,
                                   bond_group=bond_group)
        except RuntimeError as error:
            raise RuntimeError(f"The fresh entrance was verified; continue opening with enter-layout: {error}") from error
        if stop_at is None and opening["after"]["round"] != 1:
            raise RuntimeError("Restart did not reach round 1")
        return {"interruption": interruption, "opening": opening, "after": opening["after"]}
    if action in BRIEFING_ACTIONS:
        reader = Reader(catalog, slots)
        if action == "inspect-briefing":
            return inspect_briefing(tasker, reader)
        if action == "confirm-multi-briefing":
            return confirm_multi_briefing(tasker, reader)
        if bond_group is None:
            raise ValueError("select-bond-group requires group 0 or 1")
        return choose_bond_group(tasker, reader, bond_group)
    if action == "close-panel" and before["screen"] == "preparation":
        return before
    if action == "enter-layout":
        return enter_layout(tasker, slots, catalog, before, timeout_ms, commander=commander,
                            resource_path=resource_path, stop_at=stop_at, bond_group=bond_group,
                            commander_fallbacks=commander_fallbacks, expected_groups=expected_groups,
                            launch=launch)
    if action == "wait-battle":
        if type(battle_round) is not int or battle_round < 1:
            raise ValueError("wait-battle requires a positive battle round")
        if before["screen"] in DRAFT_SCREENS | RESULT_SCREENS | {"preparation", "disconnect"}:
            require_return(action, {"round": battle_round}, before)
            if boss_timing is not None:
                boss_timing.finish(before)
            return {"startedRound": battle_round, "after": before}
        transition = before["screen"] in {"roundHud", "unknown"} and before["round"] in (
            None, battle_round, battle_round + 1)
        if not (before["round"] == battle_round or before.get("leaderBattle") or transition):
            raise RuntimeError("The current battle round does not match the requested round")
        return wait_battle_result(tasker, buttons, battle_round, timeout_ms, boss_timing)

    if action in DRAFT_ACTIONS:
        capacity = MULTI_SLOTS if draft_entry == "Bounty.MultiSelect" else len(BOUNTY_SLOTS)
        if type(slot) is not int or not 0 <= slot < capacity:
            raise ValueError(f"Card selection requires a slot in 0..{capacity - 1}")
        if expected_round is not None:
            if before["round"] not in (None, expected_round):
                raise RuntimeError("The card draft round differs from the live match")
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
        run_navigation(tasker, recognition, timeout_ms, draft_entry=draft_entry)
        return {"slot": slot, "cardId": card_id, "card": card, "round": before["round"],
                "before": before, "submitted": True, "steps": recognition.steps}

    reader = (inspection_reader or Reader(catalog, slots)) if action in INSPECTIONS else None
    recognition = NavigationRecognition(buttons, action, bond, reader, before["round"])
    recognition.boss_timing = boss_timing
    run_navigation(tasker, recognition, timeout_ms, scroll_preview=action == "inspect-enemies" and scroll_preview)
    after = recognition.snapshot
    if action == "open-entrance":
        if after["screen"] != "entrance":
            raise RuntimeError("The event entrance was not verified")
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
    if action == "close-panel" and recognition.steps[-1:] in (
            ["Panel.CloseEnemyPreview"], ["Panel.CloseMatchInfo"], ["Panel.CloseBondDetail"], ["Command.ClosePanel"]):
        return {"submitted": True}
    if action not in {"inspect-info", "inspect-bond"}:
        require_return(action, before, after)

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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=(*ENTRIES, *BRIEFING_ACTIONS, "restart-match"))
    parser.add_argument("--bond", help="Displayed bond name for inspect-bond")
    parser.add_argument("--commander", help="Displayed commander name for a new run with enter-layout")
    parser.add_argument("--slot", type=int, help="Zero-based draft slot from left to right")
    parser.add_argument("--expected-id", help="Verified offer ID for card selection")
    parser.add_argument("--expected-round", type=int, help="Last known round for recover-match")
    parser.add_argument("--bond-group", type=int, choices=(0, 1), help="Briefing group from left to right")
    parser.add_argument("--stop-at", choices=ENTRY_CHECKPOINTS, help="Stop before confirming an opening page")
    parser.add_argument("--battle-round", type=int, help="Original round for wait-battle")
    parser.add_argument("--confirm-interrupt", action="store_true",
                        help="Allow the current saved simulation to settle and be removed")
    parser.add_argument("--timeout", type=float, default=95, help="Seconds to verify a later preparation round")
    add_session_args(parser, catalog=CATALOG)
    args = parser.parse_args()
    if not np.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be positive and finite")
    bond = clean(args.bond) if args.bond else None
    commander = clean(args.commander) if args.commander else None
    if args.action == "inspect-bond" and not bond:
        parser.error("inspect-bond requires --bond")
    if args.commander is not None and (args.action not in {"enter-layout", "restart-match"} or not commander):
        parser.error("--commander requires enter-layout or restart-match and a displayed name")
    card_action = args.action in DRAFT_ACTIONS
    if card_action and args.slot not in range(len(BOUNTY_SLOTS)):
        parser.error("Card selection requires --slot 0, 1 or 2")
    if not card_action and args.slot is not None:
        parser.error("--slot requires a card selection action")
    if args.action in {"select-equipment", "select-tactic"} and not args.expected_id:
        parser.error("--expected-id is required for select-equipment and select-tactic")
    if args.expected_id and not card_action:
        parser.error("--expected-id requires a card selection action")
    if (args.action == "recover-match") != (args.expected_round is not None):
        parser.error("--expected-round is required for recover-match")
    if args.action == "select-bond-group" and args.bond_group is None:
        parser.error("--bond-group is required for select-bond-group")
    if args.bond_group is not None and args.action not in {"select-bond-group", "enter-layout", "restart-match"}:
        parser.error("--bond-group requires select-bond-group, enter-layout or restart-match")
    if args.stop_at is not None and args.action not in {"enter-layout", "restart-match"}:
        parser.error("--stop-at requires enter-layout or restart-match")
    if args.confirm_interrupt != (args.action in {"interrupt-match", "restart-match"}):
        parser.error("--confirm-interrupt is required for interrupt-match or restart-match")
    if (args.action == "wait-battle") != (args.battle_round is not None):
        parser.error("--battle-round is required for wait-battle")
    try:
        tasker = session(args.adb, args.address, args.ocr_resource).tasker
        slots = read_json(ROOT / "calib/slots.json")
        result = execute(tasker, slots, args.action, args.catalog, bond, max(1, round(args.timeout * 1000)),
                         commander=commander, resource_path=args.ocr_resource, slot=args.slot,
                         bond_group=args.bond_group, stop_at=args.stop_at, battle_round=args.battle_round,
                         confirm_interrupt=args.confirm_interrupt, expected_id=args.expected_id,
                         expected_round=args.expected_round)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
