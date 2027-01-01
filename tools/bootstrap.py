"""Entry point of ArkHarness.exe: apply a staged hot update, then run the launcher.

This file belongs to the base package and is never hot-patched, so a broken
update can always be rolled back. tools/updater.py downloads and stages patches
into update/pending; the launcher exits with RESTART to have them applied.

Any change here, even to a comment, changes the base fingerprint and costs every user a full
download. So this file only installs, restores and records what happened. Which version to offer,
and whether to try one again, is decided in tools/updater.py, which can be patched.

What patched code relies on, and must keep working with:
  tools/ArkHarnessDesktop.exe   started with our arguments. Exit code 75 asks for the staged update
                                and a new start, 76 says that the program cannot open.
  ARK_HARNESS_UPDATED           "1" until an update is confirmed, otherwise "0".
  update/trial                  there until the first page has opened; the program deletes it.
  update/rejected.json          {identity(manifest): how often it was rolled back}
  config/launcher.lock          held by the running program.
  The names that tools/updater.py, tools/components.py, tools/sources.py and the packaging import.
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
BROKEN = 76
# A launcher that dies this soon after an update is treated as broken by it, even if its page opened.
EARLY_FAILURE = 20
# Starts that may end normally before the page opened. The first one is slow, and the user may close it.
TRIAL_STARTS = 2
TRIAL = UPDATE / "trial"
REJECTED = UPDATE / "rejected.json"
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


def identity(manifest):
    return hashlib.sha256(json.dumps(manifest["files"], sort_keys=True).encode()).hexdigest()[:16]


def patiently(action, *args):
    """Virus scanners and programs that are just closing hold files on Windows for a moment."""
    for _ in range(20):
        try:
            return action(*args)
        except PermissionError:
            time.sleep(0.25)
    return action(*args)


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
        patiently(shutil.rmtree, ROLLBACK)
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
            patiently(SITE.rename, ROLLBACK / "packages")
            patiently(packages.rename, SITE)
        for name in changed:
            target = ROOT / name
            target.parent.mkdir(parents=True, exist_ok=True)
            patiently(os.replace, PENDING / "files" / name, target)
        for name in removed:
            patiently((ROOT / name).unlink, True)
        patiently(os.replace, marker, VERSION)
        TRIAL.write_text("0", encoding="ascii")
        APPLYING.unlink()
    except OSError as error:
        log(f"apply failed, restoring: {error!r}")
        restore()
        return discard("apply failed")
    shutil.rmtree(PENDING, ignore_errors=True)
    log(f"updated {old.get('version')} -> {new.get('version')}  ·  {len(changed)} changed, {len(removed)} removed")
    return True


def restore():
    """Undo the last applied update. Returns True when something was restored.

    Can be repeated: when it is interrupted or a file stays locked, the next start finds APPLYING and does it again.
    """
    marker = ROLLBACK / "version.json"
    if not marker.is_file():
        APPLYING.unlink(missing_ok=True)
        TRIAL.unlink(missing_ok=True)
        return False
    APPLYING.touch()
    if (ROLLBACK / "packages").exists():
        if SITE.exists():
            patiently(SITE.rename, ROLLBACK / "failed")
        patiently((ROLLBACK / "packages").rename, SITE)
    for name in read(ROLLBACK / "added.json"):
        if patchable(name):
            patiently((ROOT / name).unlink, True)
    saved = ROLLBACK / "files"
    for source in saved.rglob("*") if saved.exists() else ():
        if source.is_file():
            target = ROOT / source.relative_to(saved)
            target.parent.mkdir(parents=True, exist_ok=True)
            patiently(shutil.copy2, source, target)
    patiently(shutil.copyfile, marker, VERSION)
    TRIAL.unlink(missing_ok=True)
    APPLYING.unlink(missing_ok=True)
    shutil.rmtree(ROLLBACK, ignore_errors=True)
    log(f"rolled back to {read(VERSION).get('version')}")
    return True


def reject(reason):
    """Undo an update that does not start, and leave a record so that it is not offered forever."""
    if not (ROLLBACK / "version.json").is_file():
        return False
    log(f"rejected: {reason}")
    try:
        counts = read(REJECTED)
    except (OSError, ValueError):
        counts = {}
    try:
        failed = identity(read(VERSION))
        REJECTED.write_text(json.dumps({**counts, failed: counts.get(failed, 0) + 1}), encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        log(f"rejection not recorded: {error!r}")
    return restore()


def trial():
    """Count this start of an update whose page has not opened yet. False when there is none, or it was given up."""
    if not TRIAL.exists():
        return False
    try:
        starts = int(TRIAL.read_text(encoding="ascii"))
    except (OSError, ValueError):
        starts = 0
    if starts >= TRIAL_STARTS:
        reject(f"its page did not open in {starts} starts")
        return False
    patiently(TRIAL.write_text, str(starts + 1), "ascii")
    return True


@contextmanager
def exclusive(patience=0):
    """A second launch must not apply or discard files while Tauri owns this directory."""
    if sys.platform != "win32" or not VERSION.exists():
        yield True
        return
    import msvcrt

    lock = ROOT / "config/launcher.lock"
    lock.parent.mkdir(exist_ok=True)
    with lock.open("a+b") as stream:
        deadline = time.monotonic() + patience
        while True:
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    yield False
                    return
            time.sleep(0.1)
        yield True


def main():
    patience = 0
    while True:
        fresh = False
        with exclusive(patience) as idle:
            if idle:
                if APPLYING.exists():
                    restore()
                    discard("interrupted installation")
                try:
                    apply()
                except Exception as error:
                    if APPLYING.exists():
                        restore()
                    discard(f"apply crashed: {error!r}")
                fresh = trial()
        started = time.monotonic()
        env = dict(os.environ, ARK_HARNESS_UPDATED="1" if fresh else "0")
        try:
            code = subprocess.call([ROOT / "tools/ArkHarnessDesktop.exe", *sys.argv[1:]], cwd=ROOT, env=env)
        except OSError:
            if not fresh:
                raise
            code = BROKEN
        patience = 10  # Windows can release the lock of a process a moment after its end.
        if code == RESTART:
            continue
        if fresh and code and (code == BROKEN or TRIAL.exists() or time.monotonic() - started < EARLY_FAILURE):
            with exclusive(patience) as idle:
                if idle and reject(f"exit code {code}"):
                    continue
        return code


if __name__ == "__main__":
    sys.exit(main())
