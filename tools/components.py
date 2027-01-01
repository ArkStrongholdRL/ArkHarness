"""Windows portable components. First launch runs before any third-party imports."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from http.client import HTTPException
from pathlib import Path
from urllib.request import Request, urlopen

from tools.bootstrap import REQUIREMENTS, ROOT, SITE, UPDATE, digest, read
from tools.updater import AGENT, CNB, fetch

CATALOG = ROOT / "components.json"
SOURCES = (CNB, "https://github.com/ArkStrongholdRL/ArkHarness/releases")
GROUPS = {"alpha": "AlphaArk 多指挥官", "alpha040": "AlphaArk v0.4.0", "siracusa": "Siracusa V23", "solo20": "Solo20"}


def accept(catalog, remote):
    """Only Solo20 accepts independent weights. Other adapters pin internal digests."""
    if remote["tag"] != catalog["tag"] or remote["core"] != catalog["core"]:
        raise ValueError("模型清单与当前版本不兼容")
    if not isinstance(remote["revision"], int) or remote["revision"] <= catalog["revision"]:
        return False
    item = remote["groups"]["solo20"]
    if (item["files"].keys() != catalog["groups"]["solo20"]["files"].keys()
            or not isinstance(item["size"], int) or not 0 < item["size"] <= 1024 ** 3
            or not all(re.fullmatch("[0-9a-f]{64}", v) for v in (item["sha256"], *item["files"].values()))):
        raise ValueError("Solo20 清单不兼容")
    catalog["groups"]["solo20"] = item
    catalog["revision"] = remote["revision"]
    return True


def current(refresh=False):
    catalog = read(CATALOG)
    cache = UPDATE / f"models-{catalog['tag']}.json"
    invalid = (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError)
    if cache.is_file():
        try:
            accept(catalog, read(cache))
        except invalid:
            pass  # A damaged cache must not prevent offline startup.
    if not refresh:
        return catalog
    for source in SOURCES:
        try:
            remote = json.loads(fetch(f"{source}/download/{catalog['tag']}/components.json"))
            changed = accept(catalog, remote)
        except invalid as problem:
            error = problem
            continue
        if changed:
            UPDATE.mkdir(exist_ok=True)
            temp = cache.with_suffix(".tmp")
            temp.write_text(json.dumps(catalog), encoding="utf8")
            temp.replace(cache)
        return catalog
    raise RuntimeError(f"模型更新检查失败：{error}")


def sync(target, requirements):
    """Build beside the live runtime. uv reconciles a copy, never the running interpreter."""
    if SITE.is_dir():
        shutil.copytree(SITE, target)
    else:
        target.mkdir(parents=True)
    result = subprocess.run(
        [ROOT / "runtime/uv.exe", "--no-config", "--no-python-downloads", "pip", "sync",
         "--python", ROOT / "runtime/python.exe", "--target", target, "--require-hashes",
         "--only-binary", ":all:", "--link-mode", "copy", requirements],
        cwd=ROOT, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        message = result.stderr.decode("utf8", "replace").strip()
        raise RuntimeError("依赖安装失败，请检查网络和剩余空间。" + " ".join(message.splitlines()[-3:]))
    (target / ".requirements").write_text(digest(requirements), encoding="ascii")


def progress(message):
    print(json.dumps({"progress": message}), flush=True)


def download(tag, group, item, target, report=None):
    error = None
    for source in SOURCES:
        url = f"{source}/download/{tag}/ArkHarness-{group}-{item['sha256']}.zip"
        try:
            with urlopen(Request(url, headers=AGENT), timeout=60) as response, target.open("wb") as out:
                while chunk := response.read(512 * 1024):
                    out.write(chunk)
                    if out.tell() > item["size"]:
                        raise ValueError("下载大小超出清单")
                    if report:
                        report(f"正在下载{GROUPS.get(group, '识别与布阵模型')} · {out.tell() * 100 // item['size']}%")
            if target.stat().st_size != item["size"] or digest(target) != item["sha256"]:
                raise ValueError("下载校验失败")
            return
        except (OSError, HTTPException, ValueError) as problem:
            error = problem
    raise RuntimeError(f"无法下载 {group}，请检查网络后重试。{error}")


def extract(archive, item, dest):
    # The local catalog owns the complete list of destinations. Ignore extra ZIP entries.
    with zipfile.ZipFile(archive) as bundle:
        for name, expected in item["files"].items():
            if not name.startswith(("models/", "resource/model/", "static/resource/model/", "integrations/field-recognition/")) or any(
                part in ("", "..", ".") or ":" in part or "\\" in part for part in name.split("/")
            ):
                raise ValueError(f"无效模型路径：{name}")
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(name) as src, path.open("wb") as out:
                shutil.copyfileobj(src, out)
            if digest(path) != expected:
                raise ValueError(f"模型校验失败：{name}")


def publish(files, staging, remove=False):
    backup = staging / "previous"
    moved = []
    try:
        for name in files:
            path = ROOT / name
            old = backup / name
            if path.exists():
                old.parent.mkdir(parents=True, exist_ok=True)
                path.replace(old)
            moved.append(name)
            if not remove:
                path.parent.mkdir(parents=True, exist_ok=True)
                (staging / name).replace(path)
    except OSError:
        for name in reversed(moved):
            path = ROOT / name
            path.unlink(missing_ok=True)
            if (backup / name).exists():
                (backup / name).replace(path)
        raise


def install(catalog, key, remove=False):
    item = catalog["groups"][key]
    UPDATE.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=UPDATE) as temp:
        staging = Path(temp)
        if not remove:
            archive = staging / "model.zip"
            download(catalog["tag"], key, item, archive, progress)
            extract(archive, item, staging)
        publish(item["files"], staging, remove)


def matches(item):
    return all((ROOT / name).is_file() and digest(ROOT / name) == sha for name, sha in item["files"].items())


def prepare():
    if not CATALOG.is_file():
        return
    catalog = read(CATALOG)
    marker = SITE / ".requirements"
    if not marker.is_file() or marker.read_text() != digest(ROOT / REQUIREMENTS):
        progress("正在用 uv 安装 Python 依赖和 Core…")
        UPDATE.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=UPDATE) as temp:
            new = Path(temp) / "packages"
            sync(new, ROOT / REQUIREMENTS)
            previous = Path(temp) / "previous"
            if SITE.exists():
                SITE.rename(previous)
            try:
                new.rename(SITE)
            except OSError:
                if previous.exists():
                    previous.rename(SITE)
                raise
    if not matches(catalog["groups"]["common"]):
        install(catalog, "common")


def inventory(catalog):
    rows = []
    for key, label in GROUPS.items():
        item = catalog["groups"][key]
        present = any((ROOT / name).is_file() for name in item["files"])
        rows.append(dict(key=key, name=label, size=item["size"], version=item["sha256"][:8],
                         installed=present, ready=present and matches(item)))
    return rows


def manage(action, key):
    catalog = current(refresh=action == "refresh")
    if action in ("install", "remove") and key in GROUPS:
        install(catalog, key, action == "remove")
    elif action not in ("list", "refresh"):
        raise ValueError("未知模型操作")
    return inventory(catalog)


if __name__ == "__main__":
    action, *args = sys.argv[1:]
    result = prepare() if action == "prepare" else manage(action, *args)
    print(json.dumps(result))
