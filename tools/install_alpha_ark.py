"""Install the pinned upstream AlphaArk sources and weights."""
import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fetch_field_models import download
from harness.adapters.alpha_assets import ALPHA_WEIGHT, DIGESTS, MULTI_PATH, MULTI_SHA256, RELEASE, REVISION, V040_DIGESTS

REPO = "Archettto/alpha-ark"
SOURCE = ROOT / ".local/alpha-ark"
WEIGHTS = ROOT / "models/alpha-ark"
MULTI_REVISION = "d3f8859d072a821777386d62e01ee8a4fe287605"


def install_multi():
    dest = ROOT / MULTI_PATH
    if not dest.is_file():
        token = os.environ.get("MODELSCOPE_TOKEN", "").strip()
        if not token:
            raise SystemExit("Set MODELSCOPE_TOKEN with read access to HarcoChen/arkharness-alpha-multi")
        url = f"https://modelscope.cn/models/HarcoChen/arkharness-alpha-multi/resolve/{MULTI_REVISION}/{dest.name}"
        request = Request(url)
        # The signed storage redirect must not receive the ModelScope credential.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
        data = download(request)
        if hashlib.sha256(data).hexdigest() != MULTI_SHA256:
            raise SystemExit(f"Invalid download for {dest.name}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=dest.parent) as temp:
            pending = Path(temp) / dest.name
            pending.write_bytes(data)
            pending.replace(dest)
    if hashlib.sha256(dest.read_bytes()).hexdigest() != MULTI_SHA256:
        raise SystemExit(f"Unexpected local weights at {dest}. Move them aside before downloading.")
    print(f"AlphaArk multi verified: {dest}")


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
    install_weights(RELEASE, DIGESTS)
    print(f"AlphaArk {RELEASE} verified: {WEIGHTS / ALPHA_WEIGHT}")


def install_weights(release, digests):
    WEIGHTS.mkdir(parents=True, exist_ok=True)
    for name, digest in digests.items():
        dest = WEIGHTS / name
        if dest.exists():
            if hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
                raise SystemExit(f"Unexpected digest for {dest}. Existing file preserved.")
            continue
        with TemporaryDirectory(dir=WEIGHTS) as temp:
            path = Path(temp) / name
            path.write_bytes(download(f"https://github.com/{REPO}/releases/download/{release}/{name}"))
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise SystemExit(f"Invalid digest for {name}")
            path.rename(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--multi", action="store_true", help="Install only the private multi-commander archive")
    group.add_argument("--v040", action="store_true", help="Download v0.4.0 assets only (runtime support pending)")
    args = parser.parse_args()
    if args.multi:
        install_multi()
    elif args.v040:
        install_weights("v0.4.0", V040_DIGESTS)
        print(f"AlphaArk v0.4.0 assets verified in {WEIGHTS}. Runtime support pending.")
    else:
        install()
