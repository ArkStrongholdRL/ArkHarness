"""Where static assets live: assets/ in a source checkout, the root itself in a release package."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def assets(root: Path = ROOT) -> Path:
    nested = root / "assets"
    return nested if nested.is_dir() else root


ASSETS = assets()
# Game catalogs, commander portraits and recognition indexes, from the ArkHarness-static submodule.
STATIC = ASSETS / "static"
RECOGNITION = STATIC / "recognition"
