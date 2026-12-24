"""Install the pinned upstream AlphaArk sources and weights."""
import argparse
import hashlib
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.adapters.alpha_assets import ALPHA_WEIGHT, DIGESTS, RELEASE, REVISION

REPO = "Archettto/alpha-ark"
SOURCE = ROOT / ".local/alpha-ark"
WEIGHTS = ROOT / "models/alpha-ark"


def install():
    if not SOURCE.exists():
        SOURCE.parent.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=SOURCE.parent) as temp:
            checkout = Path(temp) / "src"
            subprocess.run(["git", "init", "-q", checkout], check=True)
            subprocess.run(["git", "-C", checkout, "fetch", "--depth=1",
                            f"https://github.com/{REPO}.git", REVISION], check=True)
            subprocess.run(["git", "-C", checkout, "checkout", "--detach", REVISION], check=True)
            checkout.rename(SOURCE)
    revision = subprocess.check_output(["git", "-C", SOURCE, "rev-parse", "HEAD"], text=True).strip()
    if revision != REVISION:
        raise SystemExit(f"Expected {REVISION} at {SOURCE}, found {revision}. Existing checkout preserved.")
    subprocess.run(["git", "-C", SOURCE, "diff", "--exit-code", REVISION], check=True)
    WEIGHTS.mkdir(parents=True, exist_ok=True)
    for name, digest in DIGESTS.items():
        dest = WEIGHTS / name
        if dest.exists():
            if hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
                raise SystemExit(f"Unexpected digest for {dest}. Existing file preserved.")
            continue
        with TemporaryDirectory(dir=WEIGHTS) as temp:
            subprocess.run(["gh", "release", "download", RELEASE, "-R", REPO,
                            "--pattern", name, "--dir", temp], check=True)
            path = Path(temp) / name
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise SystemExit(f"Invalid digest for {name}")
            path.rename(dest)
    print(f"AlphaArk {RELEASE} verified: {WEIGHTS / ALPHA_WEIGHT}")


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    install()
