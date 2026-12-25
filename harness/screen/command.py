"""Identify the active commander and resolve equipment command choices."""

from pathlib import Path

from .read import clean, read_json
from .session import run as run_task

# The panels Scene.Navigate closes on the way to the portrait.
SCENE_CLOSERS = ("Scene.CloseMatchInfo", "Scene.CloseEnemyPreview", "Scene.CloseEquipmentFull",
                 "Scene.CloseOperator", "Scene.CloseBond")


def identify_commander(tasker, *, navigate=False):
    """Read the matched portrait ID from the MaaFW task result.

    With navigate, first close a panel still covering the HUD and give the HUD time to return. Observers send no input.
    """
    if navigate:
        # Each closing tap restarts the wait in Scene.Navigate, so a panel that never closes would hold the task forever.
        # The info read has tapped once already: two more make three, then the navigation times out.
        job = run_task(tasker, "Command.ReadPortrait", {
            "Command.Identify": {"timeout": 2500}, **{node: {"max_hit": 2} for node in SCENE_CLOSERS}})
    else:
        job = run_task(tasker, "Command.Identify")
    return job.last.removeprefix("Command.Hud.") if job.succeeded and job.last.startswith("Command.Hud.") else None


def command_choice_names(catalog: Path) -> dict[str, str]:
    effects = read_json(catalog / "effects.json")
    bands = read_json(catalog / "bands.json")
    candidates = {}
    for band in bands.values():
        for skill in band.get("skills") or []:
            effect_id = skill["effectId"]
            for raw in (effects.get(effect_id, {}).get("name"), (skill.get("desc") or "").partition("\n")[0]):
                label = clean(raw or "").strip("【】[]")
                if label:
                    candidates.setdefault(label, {})[effect_id] = skill.get("type")
    ordered = sorted(((label, *next(iter(ids.items()))) for label, ids in candidates.items() if len(ids) == 1),
                     key=lambda row: (row[2] != "PASSIVE", row[0]))
    return {label: effect_id for label, effect_id, _ in ordered}
