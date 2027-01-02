"""Refresh recognition model pins or reject stale pins before building a release."""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

from fetch_field_models import download

LOCK = Path(__file__).with_name("recognition.json")
STATIC = "ArkStrongholdRL/ArkHarness-static"
DETECTOR = "OCR/ppocr_v6/small/det.onnx"


def github(path):
    return json.loads(subprocess.check_output(["gh", "api", "repos/" + path]))


def static_models(ref):
    tree = github(f"{STATIC}/git/trees/{ref}?recursive=1")
    if tree["truncated"]:
        raise SystemExit("Incomplete ArkHarness-static tree")
    files = {item["path"]: item["sha"] for item in tree["tree"]}
    return {name: files[name] for name in ("ocr/keys.txt", "ocr/rec.onnx", "resource/model/classify/shop_faces.onnx")}


def refresh(lock):
    # Keep the catalog, training data and other unrelated static files out of version-only PRs.
    static = subprocess.check_output(["git", "rev-parse", "HEAD:assets/static"], text=True).strip()
    if static_models(static) != static_models("main"):
        raise SystemExit("Static OCR or shop models changed. Update assets/static and OCR checksums together first.")

    revision = subprocess.check_output(
        ["git", "ls-remote", "https://modelscope.cn/HarcoChen/ark-field.git", "HEAD"], text=True
    ).split()[0]
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise SystemExit("Invalid ark-field revision")
    url = f"https://modelscope.cn/api/v1/models/HarcoChen/ark-field/repo/files?Revision={revision}&Recursive=true"
    files = {f["Path"]: f["Sha256"] for f in json.loads(download(url))["Data"]["Files"]}
    old = set(lock["superseded"])
    for name, digest in lock["files"].items():
        latest = files.get(name)
        if not latest or not re.fullmatch("[0-9a-f]{64}", latest):
            raise SystemExit(f"Missing SHA256 for {name} at {revision}")
        if latest != digest:
            if name.endswith(".py"):
                raise SystemExit(f"Review changed inference code before updating {name}")
            old.add(digest)
            lock["files"][name] = latest
            lock["ark_field"] = revision
            print(f"Updated {name} at {revision}")

    revision = github(f"MaaXYZ/MaaCommonAssets/commits?path={DETECTOR}&per_page=1")[0]["sha"]
    if revision != lock["detector"]["revision"]:
        data = download(f"https://raw.githubusercontent.com/MaaXYZ/MaaCommonAssets/{revision}/{DETECTOR}")
        digest = hashlib.sha256(data).hexdigest()
        if digest != lock["detector"]["sha256"]:
            old.add(lock["detector"]["sha256"])
            lock["detector"] = {"revision": revision, "sha256": digest}
            print(f"Updated OCR detector at {revision}")
    lock["superseded"] = sorted(old)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    original = LOCK.read_text(encoding="utf-8")
    lock = json.loads(original)
    refresh(lock)
    updated = json.dumps(lock, indent=2) + "\n"
    if updated != original:
        if args.check:
            raise SystemExit("Stale recognition models. Run python tools/update_recognition.py before releasing.")
        LOCK.write_text(updated, encoding="utf-8")
    print("Recognition models match upstream.")
