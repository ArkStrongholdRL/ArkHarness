"""Collect one match stop into a local zip the user can send. Nothing is uploaded."""

import json
import platform
import re
import time
import zipfile

GROUP_URL = "https://qm.qq.com/q/UStKTtlhGa"
ISSUES_URL = "https://github.com/ArkStrongholdRL/ArkHarness/issues"
LIVE_KEYS = ("policy", "commander", "bond", "multi", "room", "loop", "backend", "use_mumu")
TAIL_BYTES = 2 * 1024 * 1024
DIAGNOSTIC_SHOTS = 8  # newest of each kind, so a long loop still makes a sendable zip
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
    for path in recent(root, "**/maafw.log", since):
        texts[path.relative_to(root).as_posix()] = tail(path)
    folder = root / "logs/reports"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"ArkHarness-report-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, text in texts.items():
            bundle.writestr(name, scrub(text, secrets))
        for path in recent(root, "live/*/game*/decisions.jsonl", since):
            # A byte tail can begin inside a decision or drop a failed input from the same round.
            with path.open(encoding="utf-8") as src, bundle.open(path.relative_to(root).as_posix(), "w") as dst:
                for line in src:
                    dst.write(scrub(line, secrets).encode("utf-8"))
            if settings.get("live", {}).get("bench_frames"):
                for frame in path.parent.glob("prep-*.png"):
                    if frame.is_file() and frame.stat().st_mtime >= since:
                        bundle.write(frame, frame.relative_to(root).as_posix())
        # Diagnostic mode keeps these for refusals, loops and shop warnings that never stopped the run.
        for pattern in ("live/*/game*/failures/*.png", "live/*/game*/shop-issues/*.png"):
            kept = sorted(recent(root, pattern, since), key=lambda p: p.stat().st_mtime)[-DIAGNOSTIC_SHOTS:]
            for shot in kept:
                bundle.write(shot, shot.relative_to(root).as_posix())
                detail = shot.with_suffix(".json")
                if detail.is_file():
                    bundle.writestr(detail.relative_to(root).as_posix(),
                                    scrub(detail.read_text(encoding="utf-8"), secrets))
        for pattern in ("live/*/game*/stops/*", "live/*/retries/*.png"):
            for path in recent(root, pattern, since)[-DIAGNOSTIC_SHOTS * 4:]:
                bundle.write(path, path.relative_to(root).as_posix())
        shots = recent(root, "**/on_error/*.png", since)
        # MaaFramework leaves tiny placeholders for nodes that captured nothing.
        shots = [p for p in shots if p.stat().st_size > 1024]
        if shots:
            latest = max(shots, key=lambda p: p.stat().st_mtime)
            bundle.write(latest, "screenshot.png")
    return target


if __name__ == "__main__":
    if __package__:
        from .triage import main
    else:
        from triage import main
    raise SystemExit(main())
