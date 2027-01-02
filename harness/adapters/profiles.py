"""Opening choices shared by the desktop launcher and local decision backends.

Keep discovery independent of torch, MaaFramework and the worker's config.
"""
from collections.abc import Callable
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path

from ..planning.commands import CLICK_BANDS, DRAG_BANDS
from .alpha_ark.assets import ALPHA_MULTI, ALPHA_WEIGHT, FORMATION, MULTI_PATH, alpha_source
from .alpha_ark_v040 import assets as alpha_v040
from .siracusa import assets as siracusa
from .solo20.assets import SOLO20

BAND = "band_bonus"
ALPHA_NAMES = (ALPHA_WEIGHT, ALPHA_MULTI)
ALPHA_BANDS = {
    'band_bonus': ('复奏', 'ada427681431824c859ba67b968232b29745b1d8f49114aec7ba2be34098b131', 'b64b91aad4e715c2234b2abe6691124f7758ac757077980a92ee06dbd1fc7de6'),
    'band_gain': ('铃兰', 'e3d36e734bba4c73a4555e138f732c929f3586a590d5833581166a02ab58ada4', 'b64b91aad4e715c2234b2abe6691124f7758ac757077980a92ee06dbd1fc7de6'),
    'band_mech': ('森蚺', '7c92fa2bb3324bcf09cb9d7f586ad4e87767dde346be343f428e86f670e89c4d', 'b64b91aad4e715c2234b2abe6691124f7758ac757077980a92ee06dbd1fc7de6'),
    'band_lmlee': ('老鲤', '9c54642b51e1275f8364f82a95e7e810c5024c2c9fecfb01838b6e41e3b93ea4', 'b64b91aad4e715c2234b2abe6691124f7758ac757077980a92ee06dbd1fc7de6'),
    'band_sarkazb': ('歌利亚', 'e42ef8bb068c93046b8aa17abd63eefd7fa54b3361e3bedcba3b44c408f5d967', 'b64b91aad4e715c2234b2abe6691124f7758ac757077980a92ee06dbd1fc7de6'),
    'band_cannot': ('坎诺特', '57b006cbf870b691357ad6f7406e78736a781b5d710f55c2a4b4929de6d4dbfa', 'b64b91aad4e715c2234b2abe6691124f7758ac757077980a92ee06dbd1fc7de6'),
    'band_pith': ('Pith', 'e1203793c05fb9d2d24d8d61b3d8a1d6aa2b43e3971fddbdcff22baaf20f050a', 'b64b91aad4e715c2234b2abe6691124f7758ac757077980a92ee06dbd1fc7de6'),
    'band_damaztic': ('变形者集群', '678e0ee561ed3a03b19abc8e3e695c75c936be2b168c7ad4322a69c82d77e827', 'b64b91aad4e715c2234b2abe6691124f7758ac757077980a92ee06dbd1fc7de6'),
}
NATIONS = ("ursusShip", "lethaniaShip", "yanShip", "victoriaShip", "kjeragShip", "siracusaShip",
           "egirShip", "iberiaShip", "kazimierzShip", "sargonShip")


@dataclass(frozen=True)
class Profile:
    label: str
    path: str | None
    log_dir: str
    # None means the adapter accepts passive commanders and supported live skills.
    choices: dict[str, tuple[str, ...]] | None
    # Optional factory for a Core Placement or Formation, loaded only by the worker.
    placement: Callable[[], object] | None = None
    # Optional models are discovered locally but omitted from the standard package.
    bundled: bool = True
    # The regulations of a solo match it can play.
    levels: tuple[int, int] = (20, 20)
    # Automatic routing knows its weights by this name, which is also the key of their component. None keeps them out.
    route: str | None = None
    # Place in the default order. A model without one joins at the end, and only once it is installed.
    rank: int | None = None

    def openings(self, gd):
        choices = self.choices
        if choices is None:
            choices = {key: NATIONS for key in gd.band_ids()
                       if key in CLICK_BANDS or key in DRAG_BANDS
                       or ((skills := gd.band(key).get("skills")) and all(s.get("type") == "PASSIVE" for s in skills))}
        return {band: tuple(b for b in bonds if gd.bond(b) and b not in gd.mode_inactive_bonds)
                for band, bonds in choices.items() if gd.band_allowed(band)}


WOLF243 = "wolf6-243.pt"
MCP_PROFILE = Profile("MCP", None, "mcp", None, levels=(1, 20))
PROFILES = {
    ALPHA_WEIGHT: Profile("AlphaArk", f"models/alpha-ark/{ALPHA_WEIGHT}", "alpha-ark", {BAND: NATIONS}),
    ALPHA_MULTI: Profile("AlphaArk 多指挥官", MULTI_PATH, "alpha-ark", {k: NATIONS for k in (*ALPHA_BANDS, *CLICK_BANDS)},
                         route="alpha", rank=2),
    alpha_v040.WEIGHT: Profile("AlphaArk v0.4.0", f"{alpha_v040.DIRECTORY}/{alpha_v040.WEIGHT}", "alpha-ark-v040", {BAND: NATIONS},
                               route="alpha040"),
    siracusa.WEIGHT: Profile("Siracusa V23", f"{siracusa.DIRECTORY}/{siracusa.WEIGHT}", "siracusa-ai",
                             {siracusa.BAND: (siracusa.BOND,)}, route="siracusa", rank=1),
    **{name: Profile(f"Solo20 · {label}", f"models/solo20/{name}", Path(name).stem, dict.fromkeys(bands, (bond,)),
                     levels=(1, 20), route="solo20", rank=3)
       for name, (label, bond, bands, _) in SOLO20.items()},
    WOLF243: Profile("Master-Wolf 6-243", f"models/master-wolf/{WOLF243}", "wolf6-243", {BAND: NATIONS}, bundled=False, route="wolf243"),
}
# A launcher choice, never a checkpoint. Every opening choice is left to the routed model.
AUTO_PROFILE = Profile("自动路由", "auto", "auto", {})
# What automatic routing can pick from, in its default order. live.route holds the player's own order.
ROUTES = {}
for _name, _profile in sorted(PROFILES.items(), key=lambda item: item[1].rank or len(PROFILES)):
    if _profile.route:
        ROUTES[_profile.route] = (*ROUTES.get(_profile.route, ()), _name)
LOG_DIRS = tuple(dict.fromkeys(p.log_dir for p in (*PROFILES.values(), AUTO_PROFILE)))


def checkpoint_name(path):
    return None if path is None else Path(path).name


def installed_profiles(root):
    if not (find_spec("arkguardrl_core") and (alpha_source(root) / "engine/diy_v3_1_2_all.json").is_file()):
        return {}
    installed = {}
    for name, profile in PROFILES.items():
        if profile.placement is None and not (root / "models/alpha-ark" / FORMATION).is_file():
            continue
        path = Path(profile.path)
        if name == ALPHA_WEIGHT and not (root / path.with_name(name + ".json")).is_file():
            continue
        if name == siracusa.WEIGHT and not (root / path.with_name(siracusa.SPEC)).is_file():
            continue
        if name == alpha_v040.WEIGHT and not (root / path.with_name(alpha_v040.ENGINE)).is_file():
            continue
        if (root / path).is_file():
            installed[profile.label] = profile
    if sum(any(PROFILES[key].label in installed for key in weights) for weights in ROUTES.values()) > 1:
        installed[AUTO_PROFILE.label] = AUTO_PROFILE
    return installed


def route_order(saved):
    """The saved order without unknown or repeated names. Routes it does not mention follow in the default order."""
    return list(dict.fromkeys([key for key in saved or () if key in ROUTES] + list(ROUTES)))


def routes_for(targets, commander):
    """For automatic commander selection, expose only routes valid for every candidate."""
    if commander or not targets:
        return targets.get(commander, ())
    return tuple(b for b in next(iter(targets.values())) if all(b in row for row in targets.values()))
