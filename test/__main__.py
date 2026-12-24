"""Replay the screenshot checks: python -m test. No device."""
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# Replays of screenshots passed as arguments or kept locally. Other tests import their helpers.
MANUAL = {"action_scenes", "bounty_roi", "scene_replay"}


def modules():
    # test_*.py files are local, gitignored experiments: never part of the run.
    return [f"test.{p.stem}" for p in sorted(ROOT.glob("*.py"))
            if not p.stem.startswith(("_", "test_")) and p.stem not in MANUAL]


def command(module):
    # Modules with a __main__ block run themselves; plain TestCase modules run through unittest.
    text = (ROOT.parent / (module.replace(".", "/") + ".py")).read_text(encoding="utf-8")
    run = [module] if 'if __name__ == "__main__"' in text else ["unittest", "-q", module]
    return [sys.executable, "-m", *run]


def main():
    # Child output is UTF-8; a cp1252 runner console must not turn a failure report into a crash.
    sys.stdout.reconfigure(errors="replace")
    failed = []
    for module in modules():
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
    sys.exit(main())
