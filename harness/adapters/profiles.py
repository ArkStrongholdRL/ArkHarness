"""Opening choices shared by the desktop launcher and local decision backends.

Keep discovery independent of torch, MaaFramework and the worker's config.
"""
from dataclasses import dataclass, replace
from pathlib import Path

from . import LIFTED_WEIGHT, R4_WEIGHT, STRONG_WEIGHT
from .opening import NEWSIM_TRAINING_COMMANDERS
from .alpha_assets import ALPHA_WEIGHT, alpha_source

BAND = "band_bonus"
ROUTES = ("ursusShip", "lethaniaShip", "yanShip", "victoriaShip", "kjeragShip", "siracusaShip")
FUZOU_ROUTES = ("ursusShip", "lethaniaShip", "siracusaShip", "victoriaShip", "yanShip")
FUZOU_HASHES = {
    "fuzou-multi.pt": "a917652a853295f4ce6b7ee075e8fd8dc62f7968694ecb106b7b3e5cbdfb84c1",
    "fuzou-latest.pt": "6d4f9725810704482ba7f3438f26af93816deae2d8f3b21612e41b7a88199a89",
}
NATIONS = (*ROUTES, "egirShip", "iberiaShip", "kazimierzShip", "sargonShip")


@dataclass(frozen=True)
class Profile:
    label: str
    path: str | None
    log_dir: str
    # None means the adapter accepts the catalog's passive commanders.
    choices: dict[str, tuple[str, ...]] | None
    primary: bool = False

    def openings(self, gd):
        choices = self.choices
        if choices is None:
            choices = {key: NATIONS for key in gd.band_ids()
                       if (skills := gd.band(key).get("skills"))
                       and all(skill.get("type") == "PASSIVE" for skill in skills)}
        return {band: tuple(b for b in bonds if gd.bond(b) and b not in gd.mode_inactive_bonds)
                for band, bonds in choices.items() if gd.band_allowed(band)}


MCP_PROFILE = Profile("MCP", None, "mcp", None)
PROFILES = {
    ALPHA_WEIGHT: Profile("AlphaArk", f"models/alpha-ark/{ALPHA_WEIGHT}", "alpha-ark", {BAND: NATIONS}),
    LIFTED_WEIGHT: Profile("Lifted", f"models/lifted/{LIFTED_WEIGHT}", "lifted", {BAND: ROUTES}, primary=True),
    STRONG_WEIGHT: Profile("Strong", f"models/strong/{STRONG_WEIGHT}", "strong", None),
    R4_WEIGHT: Profile("R4", f"models/r4/{R4_WEIGHT}", "r4", dict.fromkeys(NEWSIM_TRAINING_COMMANDERS, NATIONS)),
    **{name: Profile(label, f"models/adapter/models/{name}", Path(name).stem,
                     {BAND: FUZOU_ROUTES}, primary=True)
       for name, label in (("fuzou-multi.pt", "复奏"), ("fuzou-latest.pt", "复奏β"))},
}
LOG_DIRS = tuple(profile.log_dir for profile in PROFILES.values())


def checkpoint_name(path):
    """ONNX exports share their source checkpoint's adapter and opening contract."""
    if path is None:
        return None
    path = Path(path)
    if path.suffix == ".onnx" and path.with_suffix(".pt").name in (LIFTED_WEIGHT, *FUZOU_HASHES):
        return path.with_suffix(".pt").name
    return path.name


def installed_profiles(root):
    installed = {}
    for name, profile in PROFILES.items():
        path = Path(profile.path)
        if name == ALPHA_WEIGHT and not all((root / file).is_file() for file in (
            alpha_source(root) / "training/econ/full/attn/attn.mjs", path.with_name(name + ".json"),
            path.with_name("placement.onnx"), path.with_name("scorer.onnx"),
            alpha_source(root) / "training/train/gen/online_numpy.py",
        )):
            continue
        if not (root / path).is_file() and name in (LIFTED_WEIGHT, *FUZOU_HASHES):
            path = path.with_suffix(".onnx")
            if not (root / path.with_suffix(".spec.json")).is_file():
                continue
            profile = replace(profile, path=path.as_posix())
        if (root / path).is_file():
            installed[profile.label] = profile
    return installed


def routes_for(targets, commander):
    """For automatic commander selection, expose only routes valid for every candidate."""
    if commander or not targets:
        return targets.get(commander, ())
    return tuple(b for b in next(iter(targets.values())) if all(b in row for row in targets.values()))
