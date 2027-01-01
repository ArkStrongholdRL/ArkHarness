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
from contextlib import contextmanager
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
PROTECTED_DIRS = ("runtime", "models", "update", "logs", "config", "debug", "samples")
PROTECTED_FILES = {"arkharness.exe", "version.json", "config.yaml", "tools/bootstrap.py", "packaging/launcher.cs"}
SITE = ROOT / "runtime/Lib/site-packages"
REQUIREMENTS = "tools/runtime.txt"
APPLYING = UPDATE / "applying"


def patchable(name):
    """A manifest path is a plain relative POSIX path outside the base package."""
    path = PurePosixPath(name)
    return (bool(path.parts) and path.as_posix() == name and not path.is_absolute() and "\\" not in name and ":" not in name
            and all(part not in ("", ".", "..") for part in path.parts)
            and (path.parts[0].lower() not in PROTECTED_DIRS
                 or name.startswith("models/alpha-ark/") and name.endswith(".genrs"))
            and name.lower() not in PROTECTED_FILES)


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
    packages = PENDING / "packages"
    if REQUIREMENTS in changed:
        stamp = packages / ".requirements"
        if not stamp.is_file() or stamp.read_text() != new["files"][REQUIREMENTS]:
            return discard("incomplete dependency sync")
    # Back up everything we are about to touch; the marker is written last.
    if ROLLBACK.exists():
        shutil.rmtree(ROLLBACK)
    for name in changed + removed:
        if (ROOT / name).is_file():
            target = ROLLBACK / "files" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target)
    ROLLBACK.mkdir(parents=True, exist_ok=True)
    (ROLLBACK / "added.json").write_text(
        json.dumps([name for name in changed if not (ROOT / name).is_file()]), encoding="utf-8")
    shutil.copyfile(VERSION, ROLLBACK / "version.json")
    APPLYING.touch()
    try:
        if REQUIREMENTS in changed:
            SITE.rename(ROLLBACK / "packages")
            packages.rename(SITE)
        for name in changed:
            target = ROOT / name
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(PENDING / "files" / name, target)
        for name in removed:
            (ROOT / name).unlink(missing_ok=True)
        os.replace(marker, VERSION)
        APPLYING.unlink()
    except OSError as error:
        log(f"apply failed, restoring: {error!r}")
        restore()
        return discard("apply failed")
    shutil.rmtree(PENDING, ignore_errors=True)
    log(f"updated {old.get('version')} -> {new.get('version')}  ·  {len(changed)} changed, {len(removed)} removed")
    return True


def restore():
    """Undo the last applied update. Returns True when something was restored."""
    marker = ROLLBACK / "version.json"
    if not marker.is_file():
        return False
    if (ROLLBACK / "packages").exists():
        if SITE.exists():
            SITE.rename(ROLLBACK / "failed")
        (ROLLBACK / "packages").rename(SITE)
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
    APPLYING.unlink(missing_ok=True)
    shutil.rmtree(ROLLBACK, ignore_errors=True)
    log(f"rolled back to {read(VERSION).get('version')}")
    return True


@contextmanager
def exclusive():
    """A second launch must not apply or discard files while Tauri owns this directory."""
    if sys.platform != "win32" or not VERSION.exists():
        yield True
        return
    import msvcrt

    lock = ROOT / "config/launcher.lock"
    lock.parent.mkdir(exist_ok=True)
    with lock.open("a+b") as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
            return
        yield True


def main():
    fresh = False
    while True:
        with exclusive() as idle:
            if idle:
                if APPLYING.exists():
                    restore()
                    discard("interrupted installation")
                try:
                    fresh = apply() or fresh
                except Exception as error:
                    if APPLYING.exists():
                        restore()
                    discard(f"apply crashed: {error!r}")
        started = time.monotonic()
        env = dict(os.environ, ARK_HARNESS_UPDATED="1" if fresh else "0")
        try:
            code = subprocess.call([ROOT / "tools/ArkHarnessDesktop.exe", *sys.argv[1:]], cwd=ROOT, env=env)
        except OSError:
            if not fresh:
                raise
            code = 1
        if code == RESTART:
            continue
        if fresh and code and (code == 76 or time.monotonic() - started < EARLY_FAILURE):
            with exclusive() as idle:
                if idle and restore():
                    fresh = False
                    continue
        return code


if __name__ == "__main__":
    sys.exit(main())
