"""Read and validate project settings from config.yaml."""

import os
import sys
from functools import cache
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / os.environ.get("ARK_HARNESS_CONFIG", "config.yaml")
PROJECT_PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"

try:
    import yaml
except ModuleNotFoundError as error:
    if error.name != "yaml":
        raise
    raise SystemExit(
        f"PyYAML is missing from {sys.executable}. Use the project environment:\n"
        f'  & "{PROJECT_PYTHON}" -X utf8 -m <module>\n'
        "If the project environment is missing, see the setup steps in README.md."
    ) from error

SCHEMA = {
    "paths": dict(engine=Path, catalog=Path, fallback_policy=Path, newsim_engine=Path | None, models=Path),
    "device": dict(adb=Path, address=str, mumu=Path, ocr_provider=("cpu", "default")),
    "live": dict(
        mode=("observe", "confirm", "auto"),
        backend=("local", "mcp"),
        mcp_command=str | None, mcp_url=str | None, mcp_tool=str | None,
        games=int, seed=int, policy=Path | None, overrides=bool, normal_layout=bool,
        save_battle_layout=bool,
        use_mumu=bool, stage=str | None, probe=bool, inspect_panels=bool, once=bool,
        rescan_holdings=bool, holding_ids=dict, multi=bool, loop=bool, restart=bool, entrance_only=bool,
        board_occupancy_model=Path | None,
    ),
    "recording": dict(enabled=bool),
    "hud": dict(
        enabled=bool,
        danmaku_room=int | None,
        danmaku_control=bool,
        danmaku_wait_seconds=int,
    ),
    "sim": dict(
        obs=("env", "full", "info"), matches=int, seed=int, procs=int, policy=Path | None,
        zeroed=list, kc=("live", "engine"), rebuild=bool, legacy_off=bool,
        b7_truth_holdings=bool, b7_engine_rng=bool, b7_legacy_end=bool,
        b7_legacy_start=bool, b7_end_compare=bool, out=Path | None,
    ),
}


@cache
def _read_config():
    try:
        data = yaml.safe_load(CONFIG.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise SystemExit(f"{CONFIG}: {error}") from error
    if isinstance(data, dict):
        data.setdefault("recording", {"enabled": True})
        data.setdefault("hud", {"enabled": False})
    _check_keys(data, SCHEMA, "")
    return data


def _check_keys(values, schema, prefix):
    if not isinstance(values, dict):
        raise SystemExit(f"{CONFIG}: {prefix or 'root'} must be a mapping")
    missing = schema.keys() - values.keys()
    unknown = values.keys() - schema.keys()
    if missing or unknown:
        raise SystemExit(f"{CONFIG}: {prefix or 'root'} missing {sorted(missing)}, unknown {sorted(unknown, key=str)}")


def _value(value, expected, key):
    if isinstance(expected, tuple):
        if value in expected:
            return value
        description = "one of " + ", ".join(map(str, expected))
    else:
        if expected in (Path | None, str | None, int | None) and value is None:
            return None
        if expected in (Path, Path | None) and isinstance(value, str) and value:
            return ROOT / value
        if type(value) is expected or (expected == str | None and isinstance(value, str)) or (
            expected == int | None and type(value) is int
        ):
            return value
        description = str(expected)
    raise SystemExit(f"{CONFIG}: {key} must be {description}")


def settings(section):
    schema = SCHEMA[section]
    values = _read_config()[section]
    if section == "paths" and isinstance(values, dict):
        values = {"newsim_engine": None, "models": "models", **values}
    if section == "live" and isinstance(values, dict):
        values = {"backend": "local", "mcp_command": None, "mcp_url": None, "mcp_tool": "decide_action",
                  "save_battle_layout": False, "multi": False, "loop": False,
                  "restart": False, "entrance_only": False, "board_occupancy_model": None, **values}
    elif section == "hud" and isinstance(values, dict):
        values = {"danmaku_room": None, "danmaku_control": False, "danmaku_wait_seconds": 8, **values}
    _check_keys(values, schema, section)
    return SimpleNamespace(**{
        key: _value(values[key], expected, f"{section}.{key}")
        for key, expected in schema.items()
    })


def require_config_only():
    if sys.argv[1:]:
        message = f"Set launch options in {CONFIG}."
        if sys.argv[1:] in (["-h"], ["--help"]):
            print(message)
            raise SystemExit(0)
        print(message, file=sys.stderr)
        raise SystemExit(2)
