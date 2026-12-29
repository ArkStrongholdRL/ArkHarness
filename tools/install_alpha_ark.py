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
from harness.adapters.alpha_assets import ALPHA_WEIGHT, DIGESTS, FORMATION, MULTI_PATH, MULTI_SHA256, RELEASE, REVISION

REPO = "Archettto/alpha-ark"
SOURCE = ROOT / ".local/alpha-ark"
WEIGHTS = ROOT / "models/alpha-ark"
MULTI_REVISION = "d3f8859d072a821777386d62e01ee8a4fe287605"


def install_formation():
    path = WEIGHTS / FORMATION
    if not path.exists():
        WEIGHTS.mkdir(parents=True, exist_ok=True)
        revision = "961bea573522fc1b8fb1c103faec6213d8454a23"
        url = f"https://modelscope.cn/models/HarcoChen/ark-field/resolve/{revision}/placement/v3_1_2/{FORMATION}"
        with TemporaryDirectory(dir=WEIGHTS) as temp:
            pending = Path(temp) / FORMATION
            pending.write_bytes(download(url))
            pending.replace(path)
    return path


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
    install_formation()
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
            path = Path(temp) / name
            path.write_bytes(download(f"https://github.com/{REPO}/releases/download/{RELEASE}/{name}"))
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise SystemExit(f"Invalid digest for {name}")
            path.rename(dest)
    print(f"AlphaArk {RELEASE} verified: {WEIGHTS / ALPHA_WEIGHT}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--multi", action="store_true", help="Install only the private multi-commander archive")
    if parser.parse_args().multi:
        install_multi()
    else:
        install()
