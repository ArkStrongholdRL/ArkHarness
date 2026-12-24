"""Collect one match stop into a local zip the user can send. Nothing is uploaded."""

import json
import platform
import re
import time
import zipfile
from pathlib import Path

GROUP = "1087240380"
GROUP_URL = "https://qm.qq.com/q/UStKTtlhGa"
ISSUES_URL = "https://github.com/ArkStrongholdRL/ArkHarness/issues"
LIVE_KEYS = ("policy", "commander", "bond", "multi", "room", "loop", "backend", "use_mumu")
TAIL_BYTES = 2 * 1024 * 1024
# The account name in Windows paths, including paths escaped inside JSON.
USER_FOLDER = re.compile(r"(?i)([\\/]+Users[\\/]+)[^\\/\"'\r\n]+")


def scrub(text, secrets=()):
    for secret in filter(None, secrets):
        text = text.replace(secret, "<secret>")
    return USER_FOLDER.sub(r"\1<user>", text)


def tail(path):
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - TAIL_BYTES))
        return stream.read().decode("utf-8", errors="replace")


def recent(root, pattern, since):
    """Files under logs/ that this run wrote."""
    return sorted(p for p in (root / "logs").glob(pattern) if p.is_file() and p.stat().st_mtime >= since)


def played(root, since):
    """Whether the run got into a match. Connection and startup failures write no match log."""
    return bool(recent(root, "live/*/game*/decisions.jsonl", since))


def build(root, *, version, settings, console, since, secrets=()):
    """Write logs/reports/*.zip for the run that started at `since` and return its path."""
    info = {
        "version": version,
        "system": platform.platform(),
        "device": settings.get("device"),
        "live": {key: settings.get("live", {}).get(key) for key in LIVE_KEYS},
    }
    texts = {"info.json": json.dumps(info, ensure_ascii=False, indent=1, default=str), "launcher.log": console}
    for pattern in ("**/maafw.log", "live/*/game*/decisions.jsonl"):
        for path in recent(root, pattern, since):
            texts[path.relative_to(root).as_posix()] = tail(path)
    folder = root / "logs/reports"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"ArkHarness-report-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, text in texts.items():
            bundle.writestr(name, scrub(text, secrets))
        shots = recent(root, "**/on_error/*.png", since)
        # MaaFramework leaves tiny placeholders for nodes that captured nothing.
        shots = [p for p in shots if p.stat().st_size > 1024]
        if shots:
            latest = max(shots, key=lambda p: p.stat().st_mtime)
            bundle.write(latest, "screenshot.png")
    return target
