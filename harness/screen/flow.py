"""Run the anchored MaaFramework navigation pipeline."""

import json
from pathlib import Path
from types import SimpleNamespace

from maa.context import Context
from maa.custom_recognition import CustomRecognition
from maa.tasker import Tasker

from ..core.errors import CardNotConfirmed, Stop
from ..core.wave import match_preview
from .navigation.bounty import draft_slots, slot_taken
from .navigation.boss_timing import BossTiming
from .navigation.briefing import choose_bond_group, confirm_multi_briefing, inspect_briefing, read_roster_panel
from .commander import select as select_commander
from .live_bridge import dispatch
from .native import MIN_NAME_SCORE, Frame, recognition_data
from .recognition.names import match_name
from .read import Reader, clean, integer, read_screen
from .session import run as run_task, task_recognition
from .state import INSPECTIONS, screen_snapshot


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
DRAFT_ACTIONS = {"select-bounty", "select-equipment", "select-tactic"}
BRIEFING_ACTIONS = {"inspect-briefing": inspect_briefing, "confirm-multi-briefing": confirm_multi_briefing}


PHASE_ERRORS = {"Scene.MultiRestrictionNotice": "游戏提示将限制联合模拟，已停止匹配，请查看游戏内通知"}
ENTRANCE_ERRORS = {
    **PHASE_ERRORS,
    "Entry.SavedMatch": "个人模拟尚未结束，联合模拟入口已锁定。请先重连继续或手动结束个人模拟。",
}


def navigate_event_entrance(tasker: Tasker, *, multiplayer: bool) -> None:
    def enter(entry, terminal):
        job = run_task(tasker, entry)
        if not job.finished(terminal):
            raise Stop(ENTRANCE_ERRORS.get(job.last, f"Event entrance navigation stopped at {job.last or entry}"))

    dispatch(SimpleNamespace(tasker=tasker, io_enter=enter), "Session.Entrance", {"multi": multiplayer})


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


def draft_positions(tasker: Tasker, entry: str) -> list[dict]:
    calibration = tasker.screen_recognizers.calibration
    return calibration(calibration(entry)["layout"])["slots"]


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
        self.regulation: int | str | None = None
        self.regulation_range = (1, 20)
        self.regulation_error = None
        self.scroll_edges = {}
        self.top_stalls = 0

    def regulation_row(self, frame: Frame, kind: str):
        """Levels increase upwards. Only scroll while the visible range approaches the requested row."""
        target = self.regulation
        if target is None or not frame.hit("Lifecycle.Difficulty"):
            return None
        rows = []
        for row in frame.rows("Entry.RegulationRows"):
            level = integer(row.text, r"规程等级([1-9]|1[0-9]|20)")
            if level is not None and row.score >= 0.9:
                rows.append((level, list(row.box)))
        rows.sort(reverse=True)
        if not rows or any(a != b + 1 or first[1] >= second[1]
                           for (a, first), (b, second) in zip(rows, rows[1:])):
            return None
        self.regulation_error = None
        if target == "current":
            # The label under the map names the selected level. Reject it before a match is created.
            target = integer(clean(frame.text("Entry.CurrentRegulation")), r"规程等级([1-9]|1[0-9]|20)")
            if target is None:
                return None
            low, high = self.regulation_range
            if not low <= target <= high:
                self.regulation_error = f"当前选中规程 {target}，所选模型只支持规程 {low}–{high}。请换难度或换模型。"
                return None
        # The list is a wheel: rows above the selected one are drawn grey whether or not they are unlocked,
        # so the colour says nothing about how far it can be dragged.
        if target == "highest":
            if rows[0][0] < 20 and self.top_stalls < 2:
                return self.seek_top(rows, kind)
            # Only a list that will not move any further can hold locked rows above the highest unlocked one.
            for level, box in rows:
                if frame.hit("Entry.RegulationInk", roi=box):
                    target = level
                    break
                if not frame.hit("Entry.LockedRegulationInk", roi=box):
                    return None
            else:
                return self.scroll_regulations(rows, kind, higher=False)
        for level, box in rows:
            if level == target:
                low, high = self.regulation_range
                if not low <= level <= high:
                    supported = str(low) if low == high else f"{low}–{high}"
                    self.regulation_error = f"已识别到规程 {level}，当前模型仅支持规程 {supported}，请更换模型。"
                    return None
                # Only bind a coloured label. A grey one above the selection is reached by dragging on.
                if frame.hit("Entry.RegulationInk", roi=box):
                    return tuple(box) if kind == "pickRegulation" else None
                return self.scroll_regulations(rows, kind, higher=True)
        return self.scroll_regulations(rows, kind, higher=target > rows[0][0])

    def seek_top(self, rows, kind):
        """Drag upwards until two drags in a row show nothing higher."""
        if len(rows) < 2 or kind != "higherRegulation":
            return None
        level, edge = rows[0]
        self.top_stalls = self.top_stalls + 1 if level <= self.scroll_edges.get(kind, 0) else 0
        self.scroll_edges[kind] = level
        return tuple(edge) if self.top_stalls < 2 else None

    def scroll_regulations(self, rows, kind, *, higher):
        if len(rows) < 2 or kind != ("higherRegulation" if higher else "lowerRegulation"):
            return None
        level, edge = rows[0 if higher else -1]
        progress = level if higher else -level
        if kind in self.scroll_edges and progress <= self.scroll_edges[kind]:
            return None
        self.scroll_edges[kind] = progress
        return tuple(edge)

    def point(self, name: str) -> tuple[int, int, int, int]:
        x, y = self.buttons[name]["center"]
        return x, y, 1, 1

    def panel_result(self, frame: Frame, action: str, target: tuple, *, read=None):
        if self.action == action and self.reader is not None:
            try:
                inspection = read(frame, self.reader) if read else self.reader.read(frame)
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
        if kind in ("pickRegulation", "higherRegulation", "lowerRegulation"):
            return self.regulation_row(frame, kind)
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
            positions = draft_slots(frame)
            if not 0 <= slot < len(positions) or "confirm" not in positions[slot]:
                return None
            labels = frame.rows(positions[slot]["confirm"])
            return tuple(labels[0].box) if len(labels) == 1 else None
        if kind == "bountyTarget" and self.reader is not None and self.bounty is not None:
            slot, card_id = self.bounty
            equipment = self.action == "select-equipment"
            positions = draft_slots(frame)
            if not 0 <= slot < len(positions):
                return None
            position = positions[slot]
            if equipment:
                offer = self.reader.equipment_offer(frame, slot, position)
            elif slot_taken(frame, position):
                return None
            elif self.action == "select-tactic":
                offer = self.reader.tactic_offer(frame, position)
            else:
                offer = self.reader.bounties.offer(frame, position)
            if offer is None or offer[0]["id" if equipment else "effectId"] != card_id:
                return None
            return offer[1]
        if kind == "matchInfo":
            return self.point(kind) if frame.hit("Screen.MatchInfoButton") else None
        if kind == "enemyPreviewButton":
            return self.point("enemyPreview") if frame.hit("Screen.EnemyPreviewButton") else None
        if kind == "closeRoster":
            return self.panel_result(frame, "inspect-info", self.point("closeMatchInfo"), read=read_roster_panel)
        if kind == "closeMatchInfo":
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
                   entry: str | None = None, scroll_preview: bool = False, retry_ready: bool = False) -> None:
    entry = entry or ENTRIES[recognition.action]
    if recognition.action == "inspect-enemies" and scroll_preview:
        entry = "Panel.InspectEnemiesScrolled"
    override = {}
    if recognition.regulation is not None:
        override["Entry.RouteBriefing"] = {"anchor": {"Entry.DifficultyAction": "Entry.SelectRegulation"}}
    if recognition.action == "ready-battle" and retry_ready:
        override["Battle.ClickReady"] = {"post_delay": 900}
        # A known round allows only the guarded same-round retry.
        override["Scene.RetryReady"] = {"enabled": True}
        override["Battle.ReadyStalled"] = {"enabled": False}
    if recognition.action == "wait-battle" and timeout_ms is not None:
        override["Battle.WaitBattle"] = {"timeout": timeout_ms}
    if recognition.action in DRAFT_ACTIONS:
        override.update(draft_positions(tasker, entry)[recognition.bounty[0]]["bind"])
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
    if job.finished("Entry.RegulationUnavailable"):
        if recognition.regulation_error:
            raise Stop(recognition.regulation_error)
        if recognition.regulation == "highest":
            raise Stop("无法确定当前最高难度，请检查规程列表或手动指定难度。")
        raise Stop(f"未找到可选的规程等级 {recognition.regulation}，请确认游戏内已解锁并停在难度选择界面。")
    message = job.failure(ERRORS)
    if message:
        raise RuntimeError(message)
    if recognition.action in DRAFT_ACTIONS:
        if job.finished("Draft.Submitted"):
            return
        if last == "Draft.NotConfirmed":
            raise CardNotConfirmed(f"No confirmation was sent for {entry}")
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


def wait_battle_result(tasker, buttons, battle_round, timeout_ms, boss_timing):
    """Enter the native result wait with the round from the ready receipt or battle entry."""
    recognition = NavigationRecognition(buttons, "wait-battle", None, None)
    recognition.started_round = battle_round
    recognition.boss_timing = boss_timing
    run_navigation(tasker, recognition, timeout_ms)
    if recognition.steps[-1:] == ["Live.StopRequested"]:
        return None
    if boss_timing is not None:
        boss_timing.finish(recognition.snapshot)
    return {"startedRound": battle_round, "after": recognition.snapshot}


def execute(tasker: Tasker, slots: dict, action: str, catalog: Path, bond: str | None,
            timeout_ms: int, *, commander: str | None = None,
            slot: int | None = None, page: int | None = None, bond_group: int | None = None, stop_at: str | None = None,
            battle_round: int | None = None, confirm_interrupt: bool = False,
            expected_round: int | None = None, scroll_preview: bool = False, expected_id: str | None = None,
            commander_fallbacks: tuple[str, ...] = (),
            expected_groups: list[list[str]] | None = None,
            boss_timing: BossTiming | None = None, inspection_reader: Reader | None = None,
            draft_card: dict | None = None, draft_entry: str | None = None, launch: bool = False,
            retry_ready: bool = False) -> dict:
    if action == "send-emote":
        from .emote import send_emote
        return send_emote(tasker, slot, page=page)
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
        return BRIEFING_ACTIONS[action](tasker, Reader(catalog, slots))
    if action == "select-bond-group":
        if bond_group is None:
            raise ValueError("select-bond-group requires group 0 or 1")
        return choose_bond_group(tasker, Reader(catalog, slots), bond_group)
    if action in DRAFT_ACTIONS:
        capacity = len(draft_positions(tasker, draft_entry or ENTRIES[action]))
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
