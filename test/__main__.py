"""Run a test group: python -m test [core|plugins|tools ...]. No device; the default group is core.

core     the auto-play business: Pipeline routes, screen reads, decisions and adapters. Run before every commit.
plugins  subscribers under harness/plugins and the observe entry. PR CI runs them.
tools    the launcher, updater and agent tools around the harness. PR CI runs them.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

from harness.catalog import NEWSIM_CATALOG

ROOT = Path(__file__).resolve().parent
GROUPS = {"core": ROOT, "plugins": ROOT / "plugins", "tools": ROOT / "tools"}
# Replays of screenshots passed as arguments or kept locally. Other tests import their helpers.
MANUAL = {"action_scenes", "bounty_roi", "scene_replay"}
# The engine catalogue and data come from an external engine that is not in the repo, so a clean checkout lacks them.
NEEDS_CATALOG = {"test.plugins.broadcast", "test.plugins.hand_samples", "test.plugins.shop_audit",
                 "test.tools.agent_bridge", "test.tools.launcher", "test.tools.mcp_adapter", "test.tools.mcp_analysis"}


def modules(group):
    folder = GROUPS[group]
    prefix = "test." if group == "core" else f"test.{group}."
    # test_*.py files are local, gitignored experiments: never part of a group.
    return [prefix + p.stem for p in sorted(folder.glob("*.py"))
            if not p.stem.startswith(("_", "test_")) and p.stem not in MANUAL]


def command(module):
    # Modules with a __main__ block run themselves; plain TestCase modules run through unittest.
    text = (ROOT.parent / (module.replace(".", "/") + ".py")).read_text(encoding="utf-8")
    run = [module] if 'if __name__ == "__main__"' in text else ["unittest", "-q", module]
    return [sys.executable, "-m", *run]


def main(argv):
    # Child output is UTF-8; a cp1252 runner console must not turn a failure report into a crash.
    sys.stdout.reconfigure(errors="replace")
    groups = argv or ["core"]
    unknown = [g for g in groups if g not in GROUPS]
    if unknown or "-h" in groups or "--help" in groups:
        print(__doc__)
        return 2 if unknown else 0
    failed = []
    for group in groups:
        for module in modules(group):
            if module in NEEDS_CATALOG and not NEWSIM_CATALOG.exists():
                print(f"skip {module}  no {NEWSIM_CATALOG.name}", flush=True)
                continue
            start = time.monotonic()
            result = subprocess.run(command(module), cwd=ROOT.parent, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace",
                                    env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
            status = "FAIL" if result.returncode else "skip" if result.stdout.startswith("skip") else "ok"
            print(f"{status:4} {module}  {time.monotonic() - start:.1f}s", flush=True)
            if result.returncode:
                failed.append(module)
                print((result.stdout + result.stderr)[-3000:], flush=True)
    print(f"{len(failed)} failed" + (": " + " ".join(failed) if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
