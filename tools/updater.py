"""Find, download and stage hot updates for the Windows packages.

CNB is asked first, GitHub when CNB fails or has nothing newer. Files then come from whichever is faster.

A release that supports hot updates carries two more assets:
  ArkHarness-<tag>-update.json  {"version", "variant", "base", "files": {path: sha256},
                                 "archive": {"sha256", "size"}}
  ArkHarness-<tag>-update.zip   app files except the separate common model archive
Both the lite and the full package use them.
A patch applies only to an installation whose version.json has the same base
fingerprint (interpreter ABI and launcher). tools/bootstrap.py installs the staged
files on the next start.
"""

import hashlib
import json
import os
import re
import shutil
import zipfile
from urllib.request import Request, urlopen

from tools.bootstrap import PENDING, REJECTED, ROLLBACK, ROOT, UPDATE, VERSION, identity, patchable
from tools.sources import AGENT, CNB, RELEASES, download as fetch_file, release_urls

GITHUB = "https://api.github.com/repos/ArkStrongholdRL/ArkHarness/releases"
ATTEMPTS = 2  # An update rolled back this often is not staged again. The full package is offered instead.
TAG = re.compile(r"v(\d+)[.](\d+)[.](\d+)(?:(a|b|rc)(\d+))?")  # As PEP 440 writes them: v0.8.0b1, v0.8.0.


def version_key(tag):
    """Sorts a pre-release before its final release. Anything that is not one of our versions comes first."""
    match = TAG.fullmatch(tag)
    return (*map(int, match.group(1, 2, 3)), match[4] or "release", int(match[5] or 0)) if match else ()


def prerelease(tag):
    match = TAG.fullmatch(tag)
    return bool(match and match[4])


def newest(releases, beta):
    return max((r for r in releases if not r["draft"] and (beta or not r["prerelease"])),
               key=lambda r: version_key(r["tag_name"]), default=None)


def cnb_release(beta, token=None):
    """The newest published CNB release, or None. The page answers JSON without a login; its API needs one."""
    release = newest(json.loads(fetch(CNB, timeout=8, headers={"Accept": "application/json"})), beta)
    return release and {**release, "html_url": f"{CNB}/tag/{release['tag_name']}"}


def github_release(beta, token=None):
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if beta:
        return newest(json.loads(fetch(GITHUB, timeout=8, headers=headers)), beta)
    return json.loads(fetch(GITHUB + "/latest", timeout=8, headers=headers))


def check(current, token=None, beta=False):
    """Find a release newer than current and stage its patch. Returns (release, manifest), either may be None.

    A source that cannot be reached, or whose patch fails to download or verify, falls through to the next one.
    """
    if os.environ.get("ARK_HARNESS_UPDATED") != "1":
        shutil.rmtree(ROLLBACK, ignore_errors=True)  # This version has proved itself in an earlier start.
    found = error = None
    answered = False
    for source in (cnb_release, github_release):
        try:
            release = source(beta, token)
            answered = True
            if release and version_key(release["tag_name"]) > version_key(current):
                found = found or release
                return release, stage(release)
        except Exception as problem:
            error = problem
    if error and (found or not answered):
        raise error
    ready = staged()
    if ready and not beta and prerelease(f"v{ready['version']}"):
        shutil.rmtree(PENDING)  # Downloaded before the user left the beta channel.
    return None, None


def latest(current, token=None, beta=False):
    """The newest release above current without staging anything, or None. For builds without hot updates."""
    error = None
    answered = False
    for source in (cnb_release, github_release):
        try:
            release = source(beta, token)
            answered = True
            if release and version_key(release["tag_name"]) > version_key(current):
                return release
        except Exception as problem:
            error = problem
    if error and not answered:
        raise error
    return None


def installed():
    """The manifest of a packaged installation, or None for a source checkout."""
    try:
        return json.loads(VERSION.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def edition():
    """Which package this installation came from: lite or full."""
    try:
        return (ROOT / "runtime/edition").read_text(encoding="ascii").strip()
    except OSError:
        return "full"


def staged():
    try:
        return json.loads((PENDING / "version.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def fetch(url, timeout=20, headers=None):
    with urlopen(Request(url, headers={**AGENT, **(headers or {})}), timeout=timeout) as response:
        return response.read()


def package_url(release, platform):
    """Only offer an exact release asset from one of our two distribution sites."""
    tag = release["tag_name"]
    if not TAG.fullmatch(tag):
        return None
    name = f"ArkHarness-{tag}-{platform}.zip"
    urls = {f"{source}/download/{tag}/{name}" for source in RELEASES}
    for asset in release.get("assets", ()):
        if asset.get("name") == name and asset.get("browser_download_url") in urls:
            return asset["browser_download_url"]
    return None


def assets(release):
    stem = f"ArkHarness-{release['tag_name']}-update"
    found = {asset["name"]: asset["browser_download_url"] for asset in release.get("assets", ())}
    return found.get(stem + ".json"), found.get(stem + ".zip")


def rolled_back():
    """The version that tools/bootstrap.py has just undone, or None."""
    if os.environ.get("ARK_HARNESS_UPDATED") != "-1":
        return None
    try:
        return list(json.loads(REJECTED.read_text(encoding="utf-8")).values())[-1]["version"]
    except (OSError, ValueError, LookupError, TypeError, AttributeError):
        return None


def rejected(manifest):
    try:
        return json.loads(REJECTED.read_text(encoding="utf-8"))[identity(manifest)]["count"] >= ATTEMPTS
    except (OSError, ValueError, KeyError, TypeError):
        return False


def stage(release):
    """Download the patch for release into update/pending.

    Returns the staged manifest, or None when this installation needs the full package
    (source checkout, no patch assets, a different launcher base, or a patch that failed before).
    """
    local = installed()
    if local is None:
        return None
    manifest_url, archive_url = assets(release)
    if not manifest_url or not archive_url:
        return None
    manifest = json.loads(fetch(manifest_url))
    if (manifest.get("base") != local.get("base") or manifest.get("variant") != local.get("variant")
            or f"v{manifest.get('version')}" != release["tag_name"] or rejected(manifest)):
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
    fetch_file(release_urls(release["tag_name"], archive_url.rsplit("/", 1)[1]), download, **manifest["archive"])
    try:
        from tools.components import CATALOG, REQUIREMENTS, extract, fetch_group, sync

        with zipfile.ZipFile(download) as bundle:
            raw = bundle.read(CATALOG.name)
            if hashlib.sha256(raw).hexdigest() != manifest["files"][CATALOG.name]:
                raise ValueError("组件清单校验失败")
            catalog = json.loads(raw)
            common = catalog["groups"]["common"]
            if catalog["tag"] != release["tag_name"] or any(
                manifest["files"].get(name) != sha or not patchable(name) for name, sha in common["files"].items()
            ):
                raise ValueError("组件清单与程序版本不符")
            models = {name: sha for name, sha in common["files"].items() if name in changed}
            if models:
                model = UPDATE / "common.zip"
                try:
                    fetch_group(catalog["tag"], "common", common, model)
                    extract(model, {"files": models}, PENDING / "files")
                finally:
                    model.unlink(missing_ok=True)
            for name, value in changed.items():
                if name in common["files"]:
                    continue
                data = bundle.read(name)
                if hashlib.sha256(data).hexdigest() != value:
                    raise ValueError(f"更新文件校验失败：{name}")
                target = PENDING / "files" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        if REQUIREMENTS in changed:
            sync(PENDING / "packages", PENDING / "files" / REQUIREMENTS)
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
