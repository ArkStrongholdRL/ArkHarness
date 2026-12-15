"""Check Pipeline references, flow cycles and navigation across device profiles.

resource_pc and resource_pc_keys only override base nodes, so each of its names must already exist in resource/pipeline."""

import json
import re
import sys
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1] / "resource/pipeline"
OVERLAYS = [PIPELINE.parents[1] / name / "pipeline" for name in ("resource_pc", "resource_pc_keys")]
ATTRIBUTES = re.compile(r"^(\[[A-Za-z]+\])+")


def references(node):
    yield from node.get("anchor", {}).values()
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


def check_structure(nodes):
    edges = {}
    errors = []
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
                    or anchors.get("Scene.Access") not in {"Scene.PrepAccess", "Scene.BoardAccess", "Scene.RackAccess"}):
                errors.append(f"{name}: Scene.Navigate requires Scene.Access and Scene.Command")
        if "Scene.ShopChoice" in choices or {"Scene.ShopFirst", "Scene.ShopSecond"} & anchors.keys():
            if choices != ["Scene.ShopChoice"] or not all(anchors.get(key) for key in ("Scene.ShopFirst", "Scene.ShopSecond")):
                errors.append(f"{name}: Scene.ShopChoice requires both shop branches")
        for ref in references(node):
            target = ATTRIBUTES.sub("", ref)
            if target == "Scene.ConfirmPurchase" and name != "Shop.Buy":
                errors.append(f"{name}: purchase confirmation requires Shop.Buy")
            if target == "Scene.ConfirmUpgrade" and name not in {"Shop.Level", "Shop.ResumeUpgrade"}:
                errors.append(f"{name}: upgrade confirmation requires an upgrade request")
        if node.get("post_wait_freezes"):
            errors.append(f"{name}: post_wait_freezes is forbidden")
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
                    if (node_type(nav.get("recognition")) in (None, "DirectHit") or nav.get("inverse")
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

    for name in nodes:
        visit(name)
    # A popup that can be dismissed mid-route must also be recognized on the first frame.
    if "Entry.HomeRoute" in nodes:
        home = nodes["Entry.HomeRoute"]
        routes = [f"[JumpBack]{name}" for name in home.get("any_of", [])]
        if not routes or home.get("next") != ["[Anchor]Entry.Access", *routes]:
            errors.append("Entry.HomeRoute: recognition and JumpBack branches must agree")
        if "Entry.HomeRoute" not in nodes.get("Lifecycle.GameHome", {}).get("any_of", []):
            errors.append("Lifecycle.GameHome: missing initial home navigation recognition")
        for name in ("Recovery.Route", "Multi.Open"):
            if nodes.get(name, {}).get("next", [])[-len(routes):] != routes:
                errors.append(f"{name}: home navigation differs from Entry.HomeRoute")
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
    effective = nodes.copy()
    for folder in OVERLAYS:
        for path in sorted(folder.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except ValueError as error:
                errors.append(f"{path.parents[1].name}/{path.name}: invalid JSON: {error}")
                continue
            for name, node in data.items():
                overrides += 1
                effective[name] = {**effective.get(name, {}), **node}
                if name not in nodes:
                    errors.append(f"{path.parents[1].name}/{path.name}: {name} overrides no base node")
                for ref in references(node):
                    if ref and not ref.startswith("[Anchor]") and ATTRIBUTES.sub("", ref) not in nodes:
                        errors.append(f"{path.parents[1].name}/{path.name}: {name} references missing node {ref}")
        errors.extend(f"{folder.parent.name}: {error}" for error in check_structure(effective))
    for error in errors:
        print(error, file=sys.stderr)
    print(f"{len(nodes)} nodes, {overrides} PC overrides, {len(errors)} problems")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
