"""Check Pipeline references, flow cycles and navigation across device profiles.

Each device overlay may only override nodes already defined in resource/pipeline."""

import json
import re
import sys
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1] / "assets/resource/pipeline"
# Each overlay inherits the base pipeline or an earlier device profile.
OVERLAYS = {"resource_avd": "resource", "resource_pc": "resource", "resource_pc_keys": "resource_pc", "resource_macos": "resource"}
PC_CALIBRATION = {
    "roi", "roi_offset", "template", "threshold", "count", "color_filter", "expected", "replace",
    "only_rec", "recognition", "all_of", "any_of", "box_index", "attach",
    "action", "key", "target", "target_offset", "begin", "end", "duration", "end_hold",
    "pre_delay", "post_delay", "post_wait_freezes",
}
ATTRIBUTES = re.compile(r"^(\[[A-Za-z]+\])+")

# Only these lifecycle inputs may repeat. A guarded retry shares the
# three-input budget with the original click.
LIFECYCLE_INPUTS = {
    "Entry.StartScreen", "Entry.WakeForEntrance", "Entry.DailySupply", "Entry.Calendar",
    "Entry.Announcement", "Entry.OpenTerminal", "Entry.OpenRequestedEvent",
    "Entry.SwitchToSolo", "Entry.SwitchToMulti", "Recovery.Acknowledge",
    "Scene.ReturnFromResult", "Interrupt.ReturnHome", "Multi.OpenSearch",
    "Scene.OpenAlliance", "Entry.ResumeTerminated",
}
# The cards deal in after a refresh; the offers are read from that strip, so it has to hold still first.
FREEZE_ONLY_INPUTS = {"Shop.RefreshKnown", "Shop.ClickRefresh"}
# Opening a prompt is reversible. Confirming a transaction never belongs here.
PANEL_INPUTS = {
    "Hand.CloseToken", "Interrupt.OpenAbandon", "Interrupt.OpenLeave", "Interrupt.OpenQuit",
    "Panel.OpenBondDetail", "Panel.OpenEnemyPreview", "Panel.OpenMatchInfo",
    "Scene.CloseBond", "Scene.CloseEnemyPreview", "Scene.CloseEquipmentFull", "Scene.CloseMatchInfo", "Scene.CloseOperator",
    "Scene.FoldShop", "Scene.FoldForBoardRead", "Scene.FoldForHandRead", "Scene.ReopenHandDetails", "Scene.OpenRack", "Scene.ResumeFacing", "Scene.ReturnToField",
}
RETRY_GUARDS = {
    "Entry.StartStalled": ("Entry.ClickStart", "Entry.ClickStartAgain", "Entry.StartLeft",
                           ["Lifecycle.Difficulty", "Entry.StartButton"],
                           {"Entry.StartToBriefing", "Entry.StartToSquad", "Entry.StartToLayout"}),
    "Recovery.ResumeStalled": ("Recovery.Resume", "Recovery.ResumeAgain", "Recovery.ResumeLeft",
                              ["Lifecycle.Entrance", "Recovery.ResumeButton"], {"Recovery.Resume"}),
    "Multi.LaunchStalled": ("Multi.LaunchPrivate", "Multi.LaunchAgain", "Multi.LaunchLeft",
                            ["Multi.HostRoom", "Multi.PrivateEnabled", "Multi.PrivateButton"], {"Multi.AfterLaunch"}),
    "Entry.TerminalStalled": ("Entry.OpenTerminal", "Entry.OpenTerminalAgain", "Entry.TerminalLeft",
                              ["Scene.GameHome", "Entry.TerminalButton"], {"Entry.OpenTerminal"}),
    "Battle.ReadyStalled": ("Battle.ClickReady", "Battle.ReadyAgain", "Battle.ReadyLeft",
                            ["Rest.Active", "Prep.ReadyText"], {"Battle.ClickReady"}),
}
TIMEOUT_GROUPS = {
    (0, 300): {"Entry.StartStalled", "Recovery.ResumeStalled", "Multi.LaunchStalled", "Battle.ReadyStalled",
               "Entry.TerminalStalled"},
    (2000, 3000): {
        "BoardRead.Inspect", "BoardRead.Pick", "Hand.ScanBare", "Hand.Inspect", "Hand.Pick",
        "Panel.WaitEnemyPreview", "Panel.WaitEnemyPreviewForScroll", "Panel.ScrollEnemyPreview",
        "Panel.WaitMatchInfo", "Panel.WaitBondDetail",
        "Scene.Navigate", "Scene.ShopChoice", "Scene.PrepAccess", "Scene.BoardAccess", "Scene.BoardReadAccess",
        "Scene.RackAccess",
        "Screen.ReadPreparation", "Shop.ExpandedAccess", "Shop.SetView", "Shop.ResumeUpgrade", "Shop.WaitRewardOffer",
    },
    (5000, 10000): {
        "Entry.Navigate", "Entry.HomeRoute", "Entry.SoloLanding", "Entry.MultiLanding", "Entry.EventLanding", "Entry.ResumeLanding",
        "Entry.StartToBriefing", "Entry.StartToSquad", "Entry.StartToLayout", "Scene.AwaitPreparation",
    },
    (30000, 60000): {"Entry.StartGame", "Entry.Login", "Entry.WaitLayout", "Recovery.Route", "Recovery.Resume",
                     "Scene.AwaitHome", "Result.Exit", "Interrupt.WaitHome"},
}


def references(node):
    yield from node.get("anchor", {}).values()
    args = node.get("custom_action_param")
    if (node.get("custom_action") == "ArkLive" and isinstance(args, list) and len(args) >= 2
            and args[0] in ("navigate", "enter_briefing", "draft_candidates", "fixed_squad", "attach_roster")):
        yield args[1]
    for key in ("next", "on_error"):
        for item in node.get(key) or []:
            yield item if isinstance(item, str) else item.get("name")
    for key in ("all_of", "any_of"):
        for item in node.get(key) or []:
            if isinstance(item, str):
                yield item
            elif isinstance(item, dict):
                yield from references(item)


def node_type(value):
    return value.get("type") if isinstance(value, dict) else value


def valid_freeze(name, wait):
    if name not in LIFECYCLE_INPUTS | FREEZE_ONLY_INPUTS or not isinstance(wait, dict):
        return False
    rect = wait.get("target")
    if (type(wait.get("time")) is not int or wait["time"] <= 0 or not isinstance(rect, list)
            or len(rect) != 4 or not all(type(v) is int for v in rect)):
        return False
    x, y, w, h = rect
    return 0 <= x < x + w <= 1280 and 0 <= y < y + h <= 720 and w * h < 1280 * 720


def same_input(initial, repeat):
    """A retry must send the exact original input in every controller profile."""
    action = initial.get("action")
    aim = "key" if action == "LongPressKey" else "target"
    return (action in ("Click", "LongPress", "LongPressKey") and repeat.get("action") == action
            and repeat.get("duration") == initial.get("duration")
            and initial.get(aim) is not None and repeat.get(aim) == initial[aim]
            and repeat.get("target_offset") == initial.get("target_offset"))


def valid_retry(nodes, parent, guard):
    first, again, left, anchors, parents = RETRY_GUARDS[guard]
    initial, gate, click, cancel = (nodes.get(key, {}) for key in (first, guard, again, left))
    return (parent in parents and gate.get("next") == [again, left]
            and type(gate.get("post_delay")) is int and gate["post_delay"] > 0 and gate.get("max_hit") in (1, 2)
            and initial.get("max_hit") == 1 and not click.get("pre_delay")
            and all(n.get("recognition") == "And" and n.get("all_of") == anchors
                    for n in (initial, gate, click, cancel))
            and not any(n.get("inverse") for n in (initial, gate, click)) and cancel.get("inverse") is True
            and not gate.get("action") and not cancel.get("action")
            and same_input(initial, click)
            and not any(n.get("next") or n.get("on_error") for n in (click, cancel)))


# Panel.CloseMatchInfo has already sent the initial close.
MATCH_INFO_RETRY = "Scene.RetryCloseMatchInfo"
READY_RETRY = "Scene.RetryReady"
CONFIRM_RETRY = "Scene.RetryConfirmReady"
CONFIRM_TAP = "__ScenePrivate.Battle.ConfirmReady"
CONFIRM_TAPS = ("Battle.ConfirmReady", "Battle.ResumeReady")
BOUNTY_ENTRY = "Scene.EnterBountyConfirmation"
BOUNTY_PICK = "__ScenePrivate.Bounty.SelectSlot"
SHOP_REOPEN = "Scene.ReopenPurchase"
SHOP_OPEN_SLOT = "__ScenePrivate.Shop.OpenSlot"
BOARD_REOPEN = "Scene.ReopenBoardDetails"
BOARD_OPEN_DETAILS = "__ScenePrivate.Board.OpenDetails"
SALE_REOPEN = "Scene.ReopenSaleDetails"
SALE_OPEN_DETAILS = "__ScenePrivate.Board.OpenSaleDetails"
SALE_TAPS = {"Board.OpenSellDetails", "Board.OpenSellDetailsExpanded"}
# The PC client drops taps more often. Its overlay may raise only these registered budgets, to five inputs in all.
PC_RETRY_BUDGET = {
    **dict.fromkeys(("Entry.StartStalled", "Recovery.ResumeStalled", "Multi.LaunchStalled", "Battle.ReadyStalled",
                     "Entry.TerminalStalled", "Scene.ReopenPurchase", "Scene.ReopenBoardDetails",
                     "Scene.ReopenSaleDetails", "Scene.ReopenHandDetails", "Scene.RetryCloseMatchInfo",
                     "Scene.RetryConfirmReady", "Scene.RetryReady", "HandSale.Reopen"), 4),
    **dict.fromkeys(("Entry.StartScreen", "Entry.WakeForEntrance", "Entry.DailySupply", "Entry.Calendar",
                     "Entry.Announcement", "Entry.OpenRequestedEvent", "Entry.SwitchToSolo", "Entry.SwitchToMulti",
                     "Multi.OpenSearch", "Recovery.Acknowledge", "Scene.OpenAlliance", "Scene.ReturnFromResult",
                     "Interrupt.ReturnHome", "Scene.EnterBountyConfirmation"), 5),
}


def valid_sale_reopen(nodes, parent):
    initial, gate, tap = (nodes.get(key, {}) for key in (parent, SALE_REOPEN, SALE_OPEN_DETAILS))
    target = nodes.get("Board.SaleTargetOccupied", {})
    return (initial.get("next") == ["Board.ClickSell", "[JumpBack]" + SALE_REOPEN]
            and initial.get("action") == "Click" and initial.get("post_delay", 0) >= 350
            and gate.get("recognition") == "And" and not gate.get("inverse") and not gate.get("action")
            and gate.get("all_of") == [PREP_BOARD, "Board.SaleTargetOccupied"]
            and gate.get("box_index") == 1 and gate.get("max_hit") == 2
            and gate.get("next") == [SALE_OPEN_DETAILS] and not gate.get("on_error")
            and target.get("custom_recognition") == "ArkSell" and not target.get("inverse")
            and tap.get("action") == "Click" and tap.get("target") == SALE_REOPEN
            and tap.get("post_delay", 0) >= 400 and not tap.get("next") and not tap.get("on_error"))
# Details open from either camera; the business target binds the one its tile points belong to.
PREP_BOARD = {"recognition": "Or", "any_of": ["Scene.BoardVisible", "Scene.RackVisible"]}


def valid_board_reopen(nodes):
    initial = nodes.get("BoardRead.Pick", {})
    gate = nodes.get(BOARD_REOPEN, {})
    target = nodes.get("BoardRead.OccupiedTarget", {})
    params = target.get("custom_recognition_param")
    tap = nodes.get(BOARD_OPEN_DETAILS, {})
    return (initial.get("next") == ["BoardRead.ReadDetails", "BoardRead.Empty", "Scene.ActionBoundary",
                                    "[JumpBack]" + BOARD_REOPEN]
            and initial.get("post_delay", 0) >= 350 and initial.get("action") == "Click"
            and initial.get("custom_recognition") == "ArkBoardRead" and initial.get("custom_recognition_param") == "pick"
            and "target" not in initial
            and gate.get("recognition") == "And" and not gate.get("inverse") and not gate.get("action")
            and gate.get("all_of") == [PREP_BOARD, "BoardRead.OccupiedTarget"]
            and gate.get("box_index") == 1 and gate.get("max_hit") == 2
            and gate.get("next") == [BOARD_OPEN_DETAILS] and not gate.get("on_error")
            and target.get("recognition") == "Custom" and target.get("custom_recognition") == "ArkBoardRead"
            and not target.get("inverse") and isinstance(params, dict) and params.get("kind") == "occupiedTarget"
            and type(params.get("occupancy")) in (float, int) and 0.5 <= params["occupancy"] <= 1
            and tap.get("action") == "Click" and tap.get("target") == BOARD_REOPEN
            and tap.get("post_delay", 0) >= 400 and not tap.get("next") and not tap.get("on_error"))


def valid_confirm_retry(nodes, parent):
    initial, gate, tap = (nodes.get(key, {}) for key in (parent, CONFIRM_RETRY, CONFIRM_TAP))
    return (initial.get("next") == ["Battle.ReadySubmitted", "[JumpBack]" + CONFIRM_RETRY]
            and initial.get("action") in ("Click", "LongPress") and initial.get("post_delay", 0) >= 350
            and gate.get("recognition") == "And" and not gate.get("inverse") and not gate.get("action")
            and gate.get("all_of") == ["Battle.ReadyPrompt"] and gate.get("max_hit") == 2
            and gate.get("next") == [CONFIRM_TAP] and not gate.get("on_error")
            and tap.get("action") in ("Click", "LongPress") and tap.get("target") == CONFIRM_RETRY
            and tap.get("post_delay", 0) >= 400 and not tap.get("next") and not tap.get("on_error"))


def valid_shop_reopen(nodes):
    initial = nodes.get("Shop.BuySlot", {})
    gate = nodes.get(SHOP_REOPEN, {})
    tap = nodes.get(SHOP_OPEN_SLOT, {})
    confirm = nodes.get("Shop.BuyPopup", {})
    taken = nodes.get("Shop.OfferTaken", {})
    reward = nodes.get("Shop.RewardAfterPurchase", {})
    return (initial.get("next") == ["Shop.BuyPopup", "Shop.RewardAfterPurchase", "Shop.OfferTaken", "[JumpBack]" + SHOP_REOPEN]
            and reward.get("enabled") is False and not reward.get("action")
            and reward.get("all_of") == ["InScene.RecruitmentReward"] and reward.get("next") == ["Shop.Submitted"]
            and taken.get("custom_recognition_param") == "taken" and not taken.get("action")
            and taken.get("next") == ["Shop.Submitted"]
            and initial.get("all_of") == ["Shop.ExpectedOffer"] and initial.get("post_delay", 0) >= 250
            and all(nodes.get(key, {}).get("recognition") == "ColorMatch"
                    and nodes[key].get("roi") == "Shop.BuySlot" and not nodes[key].get("inverse")
                    for key in ("InScene.PurchaseClosed", "InScene.PurchaseConfirmation"))
            and gate.get("enabled") is False and gate.get("max_hit") == 2
            and gate.get("recognition") == "And" and not gate.get("inverse") and not gate.get("action")
            and gate.get("all_of") == ["InScene.PurchaseClosed", "Shop.ExpectedOffer"]
            and gate.get("next") == [SHOP_OPEN_SLOT] and not gate.get("on_error")
            and tap.get("action") in ("Click", "LongPress") and tap.get("target") == SHOP_REOPEN
            and tap.get("post_delay", 0) >= 400 and not tap.get("next") and not tap.get("on_error")
            and confirm.get("recognition") == "And" and not confirm.get("inverse")
            and confirm.get("all_of") == ["InScene.PurchaseConfirmation", "Shop.Expanded"]
            and confirm.get("next") == ["Shop.Submitted"] and not confirm.get("on_error"))


def valid_bounty_navigation(nodes):
    gate = nodes.get(BOUNTY_ENTRY, {})
    pick = nodes.get(BOUNTY_PICK, {})
    edge = nodes.get("InScene.BountyUnselected", {})
    return (nodes["Bounty.Select"].get("next") == ["Bounty.ConfirmSlot", "[JumpBack]" + BOUNTY_ENTRY]
            and edge.get("recognition") == "ColorMatch" and not edge.get("inverse")
            and gate.get("recognition") == "And" and not gate.get("inverse")
            and gate.get("all_of") == ["Bounty.Screen", "InScene.BountyUnselected", "Bounty.ExpectedOffer"]
            and gate.get("box_index") == 2 and not gate.get("action") and "max_hit" in gate
            and gate.get("next") == [BOUNTY_PICK] and not gate.get("on_error")
            and pick.get("action") in ("Click", "LongPress") and pick.get("target") == BOUNTY_ENTRY
            and pick.get("post_delay", 0) >= 400 and not pick.get("next") and not pick.get("on_error"))


def check_structure(nodes):
    edges = {}
    errors = []
    retry_owners = {retry[1]: guard for guard, retry in RETRY_GUARDS.items()}
    for (low, high), names in TIMEOUT_GROUPS.items():
        for name in sorted(names & nodes.keys()):
            timeout = nodes[name].get("timeout")
            if type(timeout) is not int or not low <= timeout <= high:
                errors.append(f"{name}: expected timeout in {low}..{high} ms")
    for name, node in nodes.items():
        edges[name] = []
        anchors = node.get("anchor", {})
        choices = node.get("next", [])
        if "Entry.Navigate" in choices or {"Entry.Access", "Entry.Landing"} & anchors.keys():
            if (choices != ["Entry.Navigate"] or not anchors.get("Entry.Landing")
                    or anchors.get("Entry.Access") not in {"Scene.EventAccess", "Scene.OpeningAccess"}):
                errors.append(f"{name}: Entry.Navigate requires Entry.Access and Entry.Landing")
        if "Scene.Navigate" in choices or "Scene.Command" in anchors or "Scene.Access" in anchors:
            if (choices[-1:] != ["Scene.Navigate"] or not anchors.get("Scene.Command")
                    or anchors.get("Scene.Access") not in {"Scene.PrepAccess", "Scene.BoardAccess", "Scene.BoardReadAccess", "Scene.RackAccess"}):
                errors.append(f"{name}: Scene.Navigate requires Scene.Access and Scene.Command")
        if "Scene.ShopChoice" in choices or {"Scene.ShopFirst", "Scene.ShopSecond"} & anchors.keys():
            if choices != ["Scene.ShopChoice"] or not all(anchors.get(key) for key in ("Scene.ShopFirst", "Scene.ShopSecond")):
                errors.append(f"{name}: Scene.ShopChoice requires both shop branches")
        for ref in references(node):
            target = ATTRIBUTES.sub("", ref)
            if target.startswith("__ScenePrivate.") and not name.startswith(("Scene.", "__ScenePrivate.")):
                errors.append(f"{name}: use a public scene interface for {target}")
            if target == "Scene.ReopenHandDetails" and (name != "Hand.Pick" or ref != "[JumpBack]" + target
                    or nodes.get(target, {}).get("all_of") != [PREP_BOARD, "Hand.InspectTarget"]
                    or nodes[target].get("box_index") != 1 or nodes[target].get("max_hit") != 1):
                errors.append(f"{name}: invalid hand detail navigation")
            if target == READY_RETRY and (name != "Battle.ClickReady" or ref != "[JumpBack]" + target):
                errors.append(f"{name}: ready input requires JumpBack from Battle.ClickReady")
            if target == CONFIRM_TAP and name != CONFIRM_RETRY:
                errors.append(f"{name}: ready confirmation input requires {CONFIRM_RETRY}")
            if target == CONFIRM_RETRY and (name not in CONFIRM_TAPS or ref != "[JumpBack]" + target):
                errors.append(f"{name}: ready confirmation retry requires JumpBack from the confirming tap")
            if target == BOUNTY_ENTRY and (name != "Bounty.Select" or ref != "[JumpBack]" + target):
                errors.append(f"{name}: bounty selection requires JumpBack from Bounty.Select")
            if target == BOUNTY_PICK and name != BOUNTY_ENTRY:
                errors.append(f"{name}: bounty input requires {BOUNTY_ENTRY}")
            if target == SHOP_OPEN_SLOT and name != SHOP_REOPEN:
                errors.append(f"{name}: opening a shop slot again requires {SHOP_REOPEN}")
            if target == SHOP_REOPEN and (name != "Shop.BuySlot" or ref != "[JumpBack]" + target):
                errors.append(f"{name}: shop reopening requires JumpBack from Shop.BuySlot")
            if target == BOARD_OPEN_DETAILS and name != BOARD_REOPEN:
                errors.append(f"{name}: board input requires {BOARD_REOPEN}")
            if target == BOARD_REOPEN and (name != "BoardRead.Pick" or ref != "[JumpBack]" + target):
                errors.append(f"{name}: reopening board details requires JumpBack from BoardRead.Pick")
            if target == SALE_OPEN_DETAILS and name != SALE_REOPEN:
                errors.append(f"{name}: sale input requires {SALE_REOPEN}")
            if target == SALE_REOPEN and (name not in SALE_TAPS or ref != "[JumpBack]" + target):
                errors.append(f"{name}: reopening sale details requires JumpBack from the opening tap")
            if target in retry_owners and name != retry_owners[target]:
                errors.append(f"{name}: {target} may only be reached through {retry_owners[target]}")
            if target in RETRY_GUARDS and ref != "[JumpBack]" + target:
                errors.append(f"{name}: lifecycle retry requires JumpBack")
            if target == "Scene.ConfirmPurchase" and name != "Shop.Buy":
                errors.append(f"{name}: purchase confirmation requires Shop.Buy")
            if target == "Scene.ConfirmUpgrade" and name not in {"Shop.Level", "Shop.ResumeUpgrade"}:
                errors.append(f"{name}: upgrade confirmation requires an upgrade request")
        if node.get("post_wait_freezes") and (not valid_freeze(name, node["post_wait_freezes"])
                                              or node_type(node.get("action")) not in
                                              (("Click", "LongPress", "LongPressKey") if name in FREEZE_ONLY_INPUTS
                                               else ("Click", "LongPress"))):
            errors.append(f"{name}: post_wait_freezes requires an approved navigation action and local ROI")
        limit = node.get("max_hit", 1)
        if name in LIFECYCLE_INPUTS and "max_hit" not in node:
            errors.append(f"{name}: lifecycle input requires explicit max_hit")
        ceiling = 3 if name in LIFECYCLE_INPUTS or name == BOUNTY_ENTRY else 1
        if name in RETRY_GUARDS or name in (SHOP_REOPEN, MATCH_INFO_RETRY, BOARD_REOPEN, SALE_REOPEN, CONFIRM_RETRY):
            ceiling = 2
        if type(limit) is not int or not 1 <= limit <= ceiling:
            errors.append(f"{name}: max_hit must be in 1..{ceiling}")
        for key in ("next", "on_error"):
            navigating = False
            for index, item in enumerate(node.get(key) or []):
                ref = item if isinstance(item, str) else item["name"]
                target = ATTRIBUTES.sub("", ref)
                if "[Anchor]" not in ref:
                    edges[name].append(target)
                if "[JumpBack]" in ref or isinstance(item, dict) and item.get("jump_back"):
                    navigating = True
                    if key != "next" or not index or not node.get("timeout") or not node.get("on_error"):
                        errors.append(f"{name}: JumpBack requires a prior target, timeout and on_error")
                    nav = nodes.get(target, {})
                    if target == MATCH_INFO_RETRY:
                        close = nodes.get("Scene.CloseMatchInfo", {})
                        if (name != "Command.Identify" or nav.get("enabled") is not False
                                or nav.get("recognition") != "And" or nav.get("inverse")
                                or nav.get("all_of") != ["Scene.CloseMatchInfo"] or nav.get("max_hit") != 2
                                or nav.get("post_delay", 0) < 250 or nav.get("next") or nav.get("on_error")
                                or close.get("recognition") != "And" or close.get("inverse")
                                or nav.get("action") != "Click" or "target" in nav
                                or close.get("all_of") != ["Screen.MatchInfoPanel", "Screen.MatchInfoCross"]
                                or close.get("box_index") != 1):
                            errors.append(f"{name}: unsafe match info retry")
                    elif target == READY_RETRY:
                        if (choices != ["Battle.ReadySubmitted", "Battle.ConfirmReady", "[JumpBack]" + READY_RETRY,
                                        "[JumpBack]Battle.ReadyStalled"]
                                or nav.get("enabled") is not False or nav.get("max_hit") != 1
                                or nav.get("recognition") != "And" or nav.get("inverse")
                                or nav.get("all_of") != ["InScene.ReadyEnabled", "Prep.ReadyText", "Battle.SameReadyRound"]
                                or nav.get("pre_delay") or not same_input(node, nav)
                                or (nav.get("action") == "Click" and nav.get("target") != [1185, 114])
                                or nav.get("next") or nav.get("on_error")):
                            errors.append(f"{name}: unsafe ready retry")
                    elif target == SALE_REOPEN:
                        if not valid_sale_reopen(nodes, name):
                            errors.append(f"{name}: unsafe sale details retry")
                    elif target == CONFIRM_RETRY:
                        if not valid_confirm_retry(nodes, name):
                            errors.append(f"{name}: unsafe ready confirmation retry")
                    elif target == SHOP_REOPEN:
                        if not valid_shop_reopen(nodes):
                            errors.append(f"{name}: unsafe shop reopening")
                    elif target == BOARD_REOPEN:
                        if not valid_board_reopen(nodes):
                            errors.append(f"{name}: unsafe board detail reopening")
                    elif target == BOUNTY_ENTRY:
                        if name != "Bounty.Select" or not valid_bounty_navigation(nodes):
                            errors.append(f"{name}: unsafe bounty selection")
                    elif target == "Briefing.ScrollToAddons":
                        if (name != "Briefing.ReadSolo" or nav.get("action") != "Swipe"
                                or nav.get("custom_recognition") != "ArkBriefing"
                                or nav.get("custom_recognition_param") != "scrollToAddons"):
                            errors.append(f"{name}: invalid briefing scroll")
                    elif target in ("Entry.ShowHigher", "Entry.ShowLower"):
                        if name != "Entry.SelectRegulation" or nav.get("action") != "Swipe" or nav.get("recognition") != "Custom":
                            errors.append(f"{name}: invalid regulation list navigation")
                    elif target in RETRY_GUARDS:
                        if not valid_retry(nodes, name, target):
                            errors.append(f"{name}: unsafe lifecycle retry via {target}")
                    elif target not in LIFECYCLE_INPUTS and target not in PANEL_INPUTS:
                        errors.append(f"{name}: {target} is not an approved JumpBack action")
                    elif (node_type(nav.get("recognition")) in (None, "DirectHit") or nav.get("inverse")
                            or node_type(nav.get("action")) in (None, "DoNothing", "StopTask")):
                        errors.append(f"{name}: {target} needs positive recognition and a navigation action")
                elif navigating:
                    errors.append(f"{name}: {ref} must precede JumpBack navigation")

    visited, active = set(), []

    def visit(name):
        if name in active:
            errors.append("cycle: " + " -> ".join(active[active.index(name):] + [name]))
        elif name not in visited:
            visited.add(name)
            active.append(name)
            for target in edges.get(name, []):
                visit(target)
            active.pop()

    # Data routers cannot send device input. Each route must finish or publish a continuation.
    for entry, terminals in (("Live.Step", {"Live.Done", "Live.Yield"}),
                             ("Layout.Open", {"Layout.Done"})):
        if entry not in nodes:
            continue
        visited.clear()
        visit(entry)
        continuations = set()
        for name in edges[entry]:
            params = nodes.get(name, {}).get("custom_recognition_param")
            if isinstance(params, dict) and "previous" in params:
                previous = params["previous"]
                continuations.update(previous if isinstance(previous, list) else [previous])
        for name in sorted(visited):
            action = node_type(nodes.get(name, {}).get("action"))
            if action not in (None, "DoNothing", "Custom", "StopTask"):
                errors.append(f"{name}: {entry} cannot send {action} through the data controller")
            if (not edges.get(name) and action in (None, "DoNothing")
                    and name not in terminals and name not in continuations):
                errors.append(f"{name}: missing {entry} continuation")
    for name in nodes:
        visit(name)
    # A popup that can be dismissed mid-route must also be recognized on the first frame.
    if "Entry.HomeRoute" in nodes:
        # The home button overlaps task cards during the terminal transition.
        terminal = nodes.get("Entry.OpenTerminal", {})
        terminal_routes = ["Entry.ProtocolCard", "[JumpBack]Entry.DailySupply",
                           "[JumpBack]Entry.Calendar", "[JumpBack]Entry.Announcement", "[JumpBack]Entry.TerminalStalled"]
        if (terminal.get("max_hit") != 1 or terminal.get("next") != terminal_routes
                or terminal.get("on_error") != ["Observe.UnexpectedScreen"]):
            errors.append("Entry.OpenTerminal: wait for the terminal card and repeat only through Entry.TerminalStalled")
        home = nodes["Entry.HomeRoute"]
        routes = [f"[JumpBack]{name}" for name in home.get("any_of", [])]
        if not routes or home.get("next") != ["[Anchor]Entry.Access", "Entry.AnnouncementLoading", *routes]:
            errors.append("Entry.HomeRoute: recognition and JumpBack branches must agree")
        if nodes.get("Entry.NetworkIdle", {}).get("next") != ["[Anchor]Entry.Access", *routes]:
            errors.append("Entry.NetworkIdle: must resume the same home navigation branches")
        if "Entry.HomeRoute" not in nodes.get("Lifecycle.GameHome", {}).get("any_of", []):
            errors.append("Lifecycle.GameHome: missing initial home navigation recognition")
        for name in ("Recovery.Route", "Multi.Open"):
            if nodes.get(name, {}).get("next", [])[-len(routes):] != routes:
                errors.append(f"{name}: home navigation differs from Entry.HomeRoute")
    for name in nodes.get("Panel.ClosePanel", {}).get("next", []):
        if isinstance(name, str) and not name.startswith("["):
            target = nodes.get(name, {})
            if node_type(target.get("action")) == "Click" and target.get("next"):
                errors.append(f"{name}: panel close must finish without a verification step")
    if "Multi.Spectating" in nodes:
        exits = nodes["Multi.Spectating"].get("next", [])
        if "Scene.SpectatorExit" not in exits or "Scene.BattleExit" in exits:
            errors.append("Multi.Spectating: use Scene.SpectatorExit for spectator results")
    # Phase-specific transitions precede one common exit and navigation suffix.
    if "Battle.WaitBattle" in nodes:
        suffix = None
        for name in ("Battle.WaitBattle", "Battle.WaitingForTeam", "Battle.Wave", "Battle.JointDefense"):
            choices = nodes.get(name, {}).get("next", [])
            if choices.count("Scene.BattleExit") != 1:
                errors.append(f"{name}: expected one Scene.BattleExit")
                continue
            tail = choices[choices.index("Scene.BattleExit"):]
            if suffix is None:
                suffix = tail
            elif suffix != tail:
                errors.append(f"{name}: battle navigation differs from Battle.WaitBattle")
    return errors


def main() -> int:
    nodes, owner, errors = {}, {}, []
    for path in sorted(PIPELINE.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError as error:
            errors.append(f"{path.name}: invalid JSON: {error}")
            continue
        for name, node in data.items():
            if name in nodes:
                errors.append(f"{name}: defined in both {owner[name]} and {path.name}")
            nodes[name], owner[name] = node, path.name
    for name, node in nodes.items():
        for ref in references(node):
            if not ref or ref.startswith("[Anchor]"):
                continue
            if ATTRIBUTES.sub("", ref) not in nodes:
                errors.append(f"{owner[name]}: {name} references missing node {ref}")
    errors.extend(check_structure(nodes))
    overrides = 0
    profiles = {"resource": nodes}
    for profile, parent in OVERLAYS.items():
        folder = PIPELINE.parents[1] / profile / "pipeline"
        effective = profiles[parent].copy()
        for path in sorted(folder.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except ValueError as error:
                errors.append(f"{path.parents[1].name}/{path.name}: invalid JSON: {error}")
                continue
            for name, node in data.items():
                overrides += 1
                if profile in ("resource_pc", "resource_pc_keys", "resource_avd"):
                    extra = node.keys() - PC_CALIBRATION
                    if extra - ({"max_hit"} if name in PC_RETRY_BUDGET and profile != "resource_avd" else set()):
                        errors.append(f"{profile}: {name} cannot override {sorted(extra)}")
                    if "max_hit" in node and profile in ("resource_pc", "resource_pc_keys"):
                        if node["max_hit"] != PC_RETRY_BUDGET.get(name):
                            errors.append(f"{profile}: {name} is not a registered retry budget")
                        # Structure is checked with the shared budget; the overlay changes nothing else here.
                        node = {key: value for key, value in node.items() if key != "max_hit"}
                        extra -= {"max_hit"}
                    if "action" in node:
                        # A PC window already exists when the controller connects.
                        allowed = {"DoNothing"} if name == "Entry.StartGame" else {"Click", "LongPress", "LongPressKey"}
                        if node["action"] not in allowed:
                            errors.append(f"{profile}: {name} must keep the shared action")
                effective[name] = {**effective.get(name, {}), **node}
                if name not in nodes:
                    errors.append(f"{path.parents[1].name}/{path.name}: {name} overrides no base node")
                for ref in references(node):
                    if ref and not ref.startswith("[Anchor]") and ATTRIBUTES.sub("", ref) not in nodes:
                        errors.append(f"{path.parents[1].name}/{path.name}: {name} references missing node {ref}")
        profiles[profile] = effective
        errors.extend(f"{profile}: {error}" for error in check_structure(effective))
    for error in errors:
        print(error, file=sys.stderr)
    print(f"{len(nodes)} nodes, {overrides} device overrides, {len(errors)} problems")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
