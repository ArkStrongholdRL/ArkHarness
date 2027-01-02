"""Where static assets live: assets/ in a source checkout, the root itself in a release package."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def assets(root: Path = ROOT) -> Path:
    nested = root / "assets"
    return nested if nested.is_dir() else root


ASSETS = assets()
# Game catalogs and commander portraits, from the ArkHarness-static submodule.
STATIC = ASSETS / "static"


def template_index(local: Path) -> Path:
    """A local build overrides the distribution. An empty .disabled file opts out of the latter."""
    if local.is_file() or local.with_suffix(".disabled").is_file():
        return local
    return STATIC / "recognition" / local.name
