"""State contracts for tool calls made through the live screen entry point."""

from typing import Literal

from .native import Frame
from .read import integer


INSPECTIONS = {"inspect-info", "inspect-enemies", "inspect-bond"}
DRAFT_SCREENS = {"bountySelection", "equipmentSelection", "tacticSelection"}
RESULT_SCREENS = {"matchInterrupted", "matchCompleted"}
ENTRY_STATES = {
    "Recovery.Notice": "disconnect",
    "Lifecycle.Title": "title",
    "Lifecycle.GameHome": "gameHome",
    "Lifecycle.Entrance": "entrance",
    "Lifecycle.MultiEntrance": "entrance",
    "Lifecycle.Difficulty": "difficultySelection",
    "Lifecycle.PrivateRoom": "privateRoom",
    "InScene.AllianceChoice": "allianceChoice",
    "Lifecycle.Briefing": "briefing",
    "Lifecycle.Strategy": "strategySelection",
    "Lifecycle.Squad": "squadSelection",
    "Lifecycle.LeaveConfirm": "leaveConfirm",
    "Lifecycle.AbandonConfirm": "abandonConfirm",
    "Lifecycle.QuitConfirm": "quitConfirm",
    "Lifecycle.Interrupted": "matchInterrupted",
    "Lifecycle.Completed": "matchCompleted",
    "Multi.Interrupted": "matchInterrupted",
    "Multi.Completed": "matchCompleted",
    "Multi.PersonalCompleted": "matchCompleted",
    "Multi.StillRunning": "matchInterrupted",  # We are out, teammates are still playing.
    "Battle.MultiReadyWaiting": "readyWaiting",
    "InScene.ReadyConfirm": "readyConfirm",
    "InScene.SpectatorNameBar": "battle",  # Eliminated: watching a teammate until the alliance finishes.
}

LiveScreen = Literal[
    "briefing", "strategySelection", "squadSelection", "specialSelection", "preparation", "enemyPreview", "rewardSelection",
    "personalSelection", "equipmentSelection", "tacticSelection", "battle", "readyConfirm", "readyWaiting", "settlement", "matchEnded", "disconnect",
    "title", "gameHome", "entrance", "difficultySelection", "operatorDetails", "matchInfo",
    "commandDetails", "bondDetail", "directionPicker", "privateRoom", "allianceChoice", "transition", "decisionCollapsed", "quitConfirm", "unknown",
]
LIVE_SCREENS: dict[str, LiveScreen] = {
    "briefing": "briefing",
    "privateRoom": "privateRoom",
    "allianceChoice": "allianceChoice",
    "decisionCollapsed": "decisionCollapsed",
    "strategySelection": "strategySelection",
    "squadSelection": "squadSelection",
    "bountySelection": "specialSelection",
    "equipmentSelection": "equipmentSelection",
    "tacticSelection": "tacticSelection",
    "preparation": "preparation",
    "enemyPreview": "enemyPreview",
    "operatorDetails": "operatorDetails",
    "matchInfo": "matchInfo",
    "commandDetails": "commandDetails",
    "directionPicker": "directionPicker",
    "bondDetail": "bondDetail",
    "battle": "battle",
    "readyConfirm": "readyConfirm",
    "readyWaiting": "readyWaiting",
    "settlement": "settlement",
    "matchInterrupted": "matchEnded",
    "matchCompleted": "matchEnded",
    "disconnect": "disconnect",
    "title": "title",
    "gameHome": "gameHome",
    "entrance": "entrance",
    "difficultySelection": "difficultySelection",
    "quitConfirm": "quitConfirm",
}


def screen_snapshot(frame: Frame) -> dict:
    screen = frame.scene()
    if ((screen == "drag" and frame.hit("Board.FacingCancel"))
            or (screen in (None, "preparation", "drag") and frame.hit("Board.FacingCancelIcon"))):
        screen = "directionPicker"
    anchored = screen == "preparation"
    if screen in {None, "preparation"}:
        if frame.hit("Screen.MatchInfoPanel"):
            screen = "matchInfo"
            anchored = False
        elif anchored and frame.hit("Screen.OperatorDetailsVisible"):
            screen = "operatorDetails"
            anchored = False
    lifecycle = None
    if screen is None:
        lifecycle = frame.first_hit("Screen.Lifecycle")
        screen = ENTRY_STATES.get(lifecycle)
    current_round = None
    if screen is None or screen in {"preparation", "enemyPreview", "bondDetail", "commandDetails", "drag", "directionPicker",
                                   *DRAFT_SCREENS, "battle", "readyWaiting", "settlement"}:
        current_round = integer(frame.text("Round.Number"), r"回合([0-9]+)")
    if screen is None and current_round is None and frame.hit("Screen.ObjectiveBanner"):
        screen = "transition"  # The match-start objective banner covers the HUD for a few seconds.
    if screen is None and current_round is not None and frame.hit("Screen.ReturnToDecision"):
        screen = "decisionCollapsed"  # The decision panel was folded away; its button returns to it.
    if screen is None and current_round is not None and frame.hit("Rest.Text"):
        # On reconnect the header appears before the preparation controls.
        # A missing button alone cannot establish that Ready was submitted.
        # Wait for an anchored scene, including same-round preparation.
        screen = "transition"
    snapshot = {
        "screen": screen or ("roundHud" if current_round is not None else "unknown"),
        "round": current_round,
        "canReady": anchored,
    }
    if anchored and current_round in (14, 15):
        snapshot["bossRight"] = frame.hit("Screen.BossRight")
    if screen in {"battle", "settlement"} and current_round is None and frame.hit("Battle.LeaderActive"):
        snapshot["leaderBattle"] = True
    if screen == "entrance":
        snapshot["savedRound"] = integer(frame.text("Entry.ResumeSoloText"), r"当前回合([0-9]+)")
    if screen in RESULT_SCREENS:
        outcome = "completed" if screen == "matchCompleted" else "interrupted"
        rounds = {"Lifecycle.Completed": "Result.CompletedRounds", "Lifecycle.Interrupted": "Result.PassedRounds",
                  "Multi.PersonalCompleted": "Result.CompletedRounds",
                  "Multi.Completed": "Multi.PassedRounds", "Multi.Interrupted": "Multi.PassedRounds"}
        snapshot["result"] = {"outcome": outcome, "passedRounds": integer(frame.text(rounds[lifecycle])) if lifecycle in rounds else None}
    return snapshot
