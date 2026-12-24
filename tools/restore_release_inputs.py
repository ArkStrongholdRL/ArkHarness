"""Restore only non-Git build inputs from a pinned Full ZIP into a clean CI checkout.

The recognition models are not among them: tools/fetch_field_models.py downloads them.
"""

import argparse
import re
import shutil
import zipfile
from pathlib import Path

from build_content import ENGINE, OCR_FILES, POLICIES, ROOT, STRONG, STRONG_WEIGHT, sha256
from package_windows import PATCHED_SHA, WIN32_DLL


def destination(name, full):
    if name == "runtime/" + WIN32_DLL.as_posix():
        return "build/MaaWin32ControlUnit.dll"
    if name.startswith(ENGINE.as_posix() + "/"):
        return "build/" + name
    if full and name.startswith(STRONG.as_posix() + "/"):
        return "build/" + name
    if full and name == STRONG_WEIGHT.as_posix():
        return name
    if name in ("data/catalog.json", "data/catalog-newsim.json"):
        return "assets/" + name
    if name.startswith("resource/image/commander/") and name.endswith(".png"):
        return "assets/" + name
    if name in OCR_FILES:
        return "assets/" + name
    for policy in POLICIES:
        if name in (f"models/adapter/models/{policy}.onnx", f"models/adapter/models/{policy}.spec.json"):
            return name.replace("/models/", "/onnx/")
    return None


def restore(archive, digest, full):
    if not re.fullmatch("[a-fA-F0-9]{64}", digest) or sha256(archive) != digest.lower():
        raise ValueError("Full ZIP SHA256 mismatch")
    with zipfile.ZipFile(archive) as bundle:
        for item in bundle.infolist():
            if item.is_dir() or not item.filename.startswith("ArkHarness/"):
                continue
            name = item.filename.removeprefix("ArkHarness/")
            if "\\" in name or ":" in name or any(part in ("", ".", "..") for part in name.split("/")):
                raise ValueError(f"Invalid archive member: {name}")
            target = destination(name, full)
            if target is None:
                continue
            path = ROOT / target
            path.resolve().relative_to(ROOT)
            path.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(item) as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst)
    if sha256(ROOT / "build/MaaWin32ControlUnit.dll") != PATCHED_SHA:
        raise ValueError("Full ZIP does not contain the expected Win32 patch")
    if full and not (ROOT / STRONG_WEIGHT).is_file():
        raise ValueError("Full ZIP is missing Strong")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("variant", choices=("portable", "full"))
    args = parser.parse_args()
    restore(args.archive, args.sha256, args.variant == "full")
