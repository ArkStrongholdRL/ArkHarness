"""Fetch the pinned decision models for both platforms. Maintainers use --pack to update the archive."""
import argparse
import hashlib
import os
import shutil
import sys
from pathlib import Path
from urllib.request import Request
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fetch_field_models import download
from install_alpha_ark import WEIGHTS, install_formation, install_graph
from install_alpha_v040 import install as install_alpha_v040
from harness.adapters.alpha_ark import assets as alpha
from harness.adapters.alpha_ark_v040 import assets as alpha_v040
from harness.adapters.siracusa import assets as siracusa
from harness.adapters.solo20.assets import SOLO20

REPO = "HarcoChen/arkharness-models"
REVISION = "80dfdcb5f13a51c245fc02b063cc77fd7b512b5f"
SHA256 = "8c22b09b8079af239e9c1c85076b0a3d96e179efeebefc15f1a50565d05cf70b"
ARCHIVE = ROOT / "build/models.zip"
FILES = {
    **{f"models/alpha-ark/{name}": digest for name, digest in alpha.DIGESTS.items()},
    alpha.MULTI_PATH: alpha.MULTI_SHA256,
    **{f"{siracusa.DIRECTORY}/{name}": digest for name, digest in siracusa.DIGESTS.items()},
    **{f"models/solo20/{name}": None for name in SOLO20},
}


def pack(root):
    ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(ARCHIVE, "w") as archive:
        for name, digest in sorted(FILES.items()):
            data = (root / name).read_bytes()
            if digest and hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(f"Unexpected model: {name}")
            # Fixed metadata makes an unchanged package byte-identical on all platforms.
            entry = ZipInfo(name)
            entry.create_system = 3
            archive.writestr(entry, data)
    print(ARCHIVE, hashlib.sha256(ARCHIVE.read_bytes()).hexdigest())


def verify(data):
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("Decision model archive checksum mismatch")


def fetch():
    token = os.environ.get("MODELSCOPE_TOKEN", "").strip()
    if not token:
        raise SystemExit(f"Set MODELSCOPE_TOKEN with read access to {REPO}")
    request = Request(f"https://modelscope.cn/models/{REPO}/resolve/{REVISION}/{ARCHIVE.name}")
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    data = download(request)
    verify(data)
    ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
    ARCHIVE.write_bytes(data)
    install_graph()
    install_formation()
    install_alpha_v040(engines=alpha_v040.ENGINES)  # The content is shared by both packages.


def unpack(out):
    with ARCHIVE.open("rb") as stream:
        verify(stream.read())
        with ZipFile(stream) as archive:
            for name in FILES:
                archive.extract(name, out)
    shutil.copyfile(WEIGHTS / alpha.FORMATION, out / "models/alpha-ark" / alpha.FORMATION)
    for name in alpha_v040.DIGESTS:
        path = out / alpha_v040.DIRECTORY / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / alpha_v040.DIRECTORY / name, path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", action="store_true", help="Build models.zip from the local models directory")
    if parser.parse_args().pack:
        pack(ROOT)
    else:
        fetch()
