"""Find, download and stage hot updates for the portable build.

A release that supports hot updates carries two assets next to the full package:
  ArkHarness-<tag>-update.json  {"version", "base", "files": {path: sha256}}
  ArkHarness-<tag>-update.zip   every app file listed in the manifest
A patch applies only to an installation whose version.json has the same base
fingerprint (runtime, models, engines). tools/bootstrap.py installs the staged
files on the next start.
"""

import hashlib
import json
import shutil
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

from tools.bootstrap import PENDING, UPDATE, VERSION, patchable

AGENT = {"User-Agent": "ArkHarness"}


def installed():
    """The manifest of a portable installation, or None for a source checkout."""
    try:
        return json.loads(VERSION.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def staged():
    try:
        return json.loads((PENDING / "version.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def fetch(url, timeout=20):
    with urlopen(Request(url, headers=AGENT), timeout=timeout) as response:
        return response.read()


def assets(release):
    tag = release["tag_name"]
    found = {asset["name"]: asset["browser_download_url"] for asset in release.get("assets", ())}
    return found.get(f"ArkHarness-{tag}-update.json"), found.get(f"ArkHarness-{tag}-update.zip")


def stage(release):
    """Download the patch for release into update/pending.

    Returns the staged manifest, or None when this installation needs the full package
    (source checkout, no patch assets, or a different runtime/model base).
    """
    local = installed()
    manifest_url, archive_url = assets(release)
    if local is None or not manifest_url or not archive_url:
        return None
    manifest = json.loads(fetch(manifest_url))
    if manifest.get("base") != local.get("base"):
        return None
    ready = staged()
    if ready and ready.get("version") == manifest.get("version") and ready.get("files") == manifest["files"]:
        return manifest
    changed = {name: value for name, value in manifest["files"].items() if local["files"].get(name) != value}
    for name in list(changed) + [name for name in local["files"] if name not in manifest["files"]]:
        if not patchable(name):
            raise ValueError(f"更新包包含不允许的路径：{name}")
    shutil.rmtree(PENDING, ignore_errors=True)
    UPDATE.mkdir(exist_ok=True)
    download = UPDATE / "download.zip"
    with urlopen(Request(archive_url, headers=AGENT), timeout=60) as response, open(download, "wb") as out:
        shutil.copyfileobj(response, out)
    try:
        with zipfile.ZipFile(download) as bundle:
            for name, value in changed.items():
                data = bundle.read(name)
                if hashlib.sha256(data).hexdigest() != value:
                    raise ValueError(f"更新文件校验失败：{name}")
                target = PENDING / "files" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        # The marker goes last: bootstrap ignores a pending folder without it.
        pending = PENDING / "version.tmp"
        pending.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        pending.replace(PENDING / "version.json")
    except Exception:
        shutil.rmtree(PENDING, ignore_errors=True)
        raise
    finally:
        download.unlink(missing_ok=True)
    return manifest
