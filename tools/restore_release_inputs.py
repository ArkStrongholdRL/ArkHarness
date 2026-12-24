"""Restore the simulation engine from a pinned Full ZIP into a clean CI checkout.

The engine is the only build input left without its own source. It goes away once ArkGuardRL-Core replaces Node.
"""

import argparse
import re
import shutil
import zipfile
from pathlib import Path

from build_content import BUILD, ENGINE, sha256


def restore(archive, digest):
    if not re.fullmatch("[a-fA-F0-9]{64}", digest) or sha256(archive) != digest.lower():
        raise ValueError("Full ZIP SHA256 mismatch")
    prefix = f"ArkHarness/{ENGINE.as_posix()}/"
    with zipfile.ZipFile(archive) as bundle:
        members = [item for item in bundle.infolist() if item.filename.startswith(prefix) and not item.is_dir()]
        if not members:
            raise ValueError(f"Full ZIP does not contain {ENGINE}")
        for item in members:
            name = item.filename.removeprefix("ArkHarness/")
            if "\\" in name or ":" in name or any(part in ("", ".", "..") for part in name.split("/")):
                raise ValueError(f"Invalid archive member: {name}")
            path = BUILD / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(item) as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("sha256")
    args = parser.parse_args()
    restore(args.archive, args.sha256)
