"""Read and validate project settings from config.yaml."""

import os
import sys
from functools import cache
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / os.environ.get("ARK_HARNESS_CONFIG", "config.yaml")
PROJECT_PYTHON = ROOT / ".venv" / ("bin/python" if sys.platform == "darwin" else "Scripts/python.exe")

try:
    import yaml
except ModuleNotFoundError as error:
    if error.name != "yaml":
        raise
    prefix = "" if sys.platform == "darwin" else "& "
    raise SystemExit(
        f"PyYAML is missing from {sys.executable}. Use the project environment:\n"
        f'  {prefix}"{PROJECT_PYTHON}" -X utf8 -m <module>\n'
        "If the project environment is missing, see the setup steps in README.md."
    ) from error

SCHEMA = {
    "paths": dict(fallback_policy=Path, models=Path),
    "device": dict(adb=Path, address=str, mumu=Path, ocr_provider=("cpu", "default"),
                   controller=("adb", "avd", "modavd", "win32", "macos"), modavd=Path | None,
                   win32_input=("seize", "window_pos", "anchored_touch"), win32_ipc=bool),
    "live": dict(
        mode=("observe", "confirm", "auto"),
        backend=("local", "mcp", "endpoint"),
        mcp_command=str | None, mcp_url=str | None, mcp_tool=str | None,
        endpoint_format=("openai", "anthropic", "gemini"),
        endpoint_url=str | None, endpoint_model=str | None, endpoint_key_env=str | None,
        games=int, policy=Path | None, overrides=bool, lenient=bool, bench_frames=bool,
        save_battle_layout=bool, field_check=bool, recognition_overlay=bool, observe_record=bool, ledger_samples=bool, use_mumu=bool, multi=bool, search=bool, loop=bool, web_room=bool, restart=bool,
        commander=str | None, bond=str | None, route=list, regulation=(None, "highest", *range(1, 21)), room=("manual", "create", "join"),
    ),
    "recording": dict(enabled=bool),
    "doctor": dict(enabled=bool, agent=("local", "codex", "claude"), auto_fix=bool, babysit=bool),
    "hud": dict(
        enabled=bool,
        danmaku_room=int | None,
        danmaku_control=bool,
        danmaku_primary=bool,
        danmaku_wait_seconds=int,
    ),
}

RETIRED_PATHS = ("engine", "newsim_engine", "catalog")
ALLIANCE_KEY_ENV = "ARK_ALLIANCE_KEY"  # the launcher passes a joint-room key here, never through config or argv
ALLIANCE_KEY_PATTERN = r"[0-9a-z]{6,32}"


@cache
def _read_config():
    try:
        data = yaml.safe_load(CONFIG.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise SystemExit(f"{CONFIG}: {error}") from error
    if isinstance(data, dict):
        device = data.get("device")
        macos = isinstance(device, dict) and device.get("controller") == "macos"
        data.setdefault("recording", {"enabled": not macos})
        data.setdefault("doctor", {})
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
        if any(type(value) is type(option) and value == option for option in expected):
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
    if section == "doctor" and isinstance(values, dict):
        values = {"enabled": False, "agent": "local", "auto_fix": False, "babysit": False, **values}
    if section == "device" and isinstance(values, dict):
        if values.get("controller") == "macos":
            # Desktop capture uses the mobile HUD without an Android device.
            values = {"adb": "adb", "address": "", "mumu": ".", "ocr_provider": "cpu", **values}
        elif values.get("controller") == "avd":
            values = {"mumu": ".", "ocr_provider": "cpu", **values}
        values = {"controller": "adb", "modavd": None, "win32_input": "seize", "win32_ipc": False, **values}
    if section == "paths" and isinstance(values, dict):
        # Settings from older releases still name the Node engine and its data.
        values = {"models": "models", **{k: v for k, v in values.items() if k not in RETIRED_PATHS}}
    if section == "live" and isinstance(values, dict):
        values = {"backend": "local", "mcp_command": None, "mcp_url": None, "mcp_tool": "decide_action",
                  "endpoint_format": "openai", "endpoint_url": None, "endpoint_model": None,
                  "endpoint_key_env": None,
                  "save_battle_layout": False, "recognition_overlay": False, "observe_record": False, "multi": False, "loop": False, "web_room": False,
                  "restart": False, "commander": None, "bond": None, "route": [], "field_check": False, "ledger_samples": False,
                  "bench_frames": False,
                  "room": "manual", "search": False, "lenient": False, "regulation": None, **values}
    elif section == "hud" and isinstance(values, dict):
        values = {"danmaku_room": None, "danmaku_control": False, "danmaku_primary": False,
                  "danmaku_wait_seconds": 8, **values}
    _check_keys(values, schema, section)
    return SimpleNamespace(**{
        key: _value(values[key], expected, f"{section}.{key}")
        for key, expected in schema.items()
    })
