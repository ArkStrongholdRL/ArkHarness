"""Entry point of ArkHarness.exe: apply a staged hot update, then run the launcher.

This file belongs to the base package and is never hot-patched, so a broken
update can always be rolled back. tools/updater.py downloads and stages patches
into update/pending; the launcher exits with RESTART to have them applied.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
VERSION = ROOT / "version.json"
UPDATE = ROOT / "update"
PENDING = UPDATE / "pending"
ROLLBACK = UPDATE / "rollback"
RESTART = 75
# A launcher that dies this soon after an update is treated as broken by it.
EARLY_FAILURE = 20
# Base files are covered by the fingerprint and must never come from a patch.
PROTECTED_DIRS = ("runtime", "models", "engines", "update", "logs", "config", "debug", "samples")
PROTECTED_FILES = {"ArkHarness.exe", "version.json", "config.yaml", "uv.lock",
                   "tools/bootstrap.py", "packaging/Launcher.cs"}


def patchable(name):
    """A manifest path is a plain relative POSIX path outside the base package."""
    path = PurePosixPath(name)
    return (bool(name) and not path.is_absolute() and "\\" not in name and ":" not in name
            and all(part not in ("", ".", "..") for part in path.parts)
            and path.parts[0] not in PROTECTED_DIRS and not name.startswith("resource/model/")
            and name not in PROTECTED_FILES)


def digest(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def log(text):
    try:
        (ROOT / "logs").mkdir(exist_ok=True)
        with open(ROOT / "logs/update.log", "a", encoding="utf-8") as stream:
            stream.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {text}\n")
    except OSError:
        pass


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def discard(reason):
    log(f"discard staged update: {reason}")
    shutil.rmtree(PENDING, ignore_errors=True)
    return False


def apply():
    """Install update/pending over the app files. Returns True when a new version was installed."""
    marker = PENDING / "version.json"
    if not PENDING.exists():
        return False
    if not marker.is_file() or not VERSION.is_file():
        return discard("incomplete download")
    new, old = read(marker), read(VERSION)
    if new.get("base") != old.get("base"):
        return discard(f"base {new.get('base')} does not match the installed package")
    changed = [name for name, value in new["files"].items() if old["files"].get(name) != value]
    removed = [name for name in old["files"] if name not in new["files"]]
    for name in changed + removed:
        if not patchable(name):
            return discard(f"refused path {name!r}")
    for name in changed:
        source = PENDING / "files" / name
        if not source.is_file() or digest(source) != new["files"][name]:
            return discard(f"checksum mismatch {name}")
    # Back up everything we are about to touch; the marker is written last.
    shutil.rmtree(ROLLBACK, ignore_errors=True)
    for name in changed + removed:
        if (ROOT / name).is_file():
            target = ROLLBACK / "files" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target)
    (ROLLBACK / "added.json").write_text(
        json.dumps([name for name in changed if not (ROOT / name).is_file()]), encoding="utf-8")
    shutil.copyfile(VERSION, ROLLBACK / "version.json")
    try:
        for name in changed:
            target = ROOT / name
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(PENDING / "files" / name, target)
        for name in removed:
            (ROOT / name).unlink(missing_ok=True)
        os.replace(marker, VERSION)
    except OSError as error:
        log(f"apply failed, restoring: {error!r}")
        restore()
        return False
    shutil.rmtree(PENDING, ignore_errors=True)
    log(f"updated {old.get('version')} -> {new.get('version')}  ·  {len(changed)} changed, {len(removed)} removed")
    return True


def restore():
    """Undo the last applied update. Returns True when something was restored."""
    marker = ROLLBACK / "version.json"
    if not marker.is_file():
        return False
    for name in read(ROLLBACK / "added.json"):
        if patchable(name):
            (ROOT / name).unlink(missing_ok=True)
    saved = ROLLBACK / "files"
    for source in saved.rglob("*") if saved.exists() else ():
        if source.is_file():
            target = ROOT / source.relative_to(saved)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    shutil.copyfile(marker, VERSION)
    shutil.rmtree(ROLLBACK, ignore_errors=True)
    log(f"rolled back to {read(VERSION).get('version')}")
    return True


def main():
    fresh = False
    while True:
        try:
            fresh = apply() or fresh
        except Exception as error:  # an update must never keep the launcher from starting
            log(f"apply crashed: {error!r}")
            restore()
            shutil.rmtree(PENDING, ignore_errors=True)
        started = time.monotonic()
        code = subprocess.call([sys.executable, "-B", "-X", "utf8", "-m", "tools.launcher", *sys.argv[1:]], cwd=ROOT)
        if code == RESTART:
            continue
        if code and fresh and time.monotonic() - started < EARLY_FAILURE and restore():
            fresh = False
            continue
        return code


if __name__ == "__main__":
    sys.exit(main())
