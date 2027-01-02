"""Windows package components. First launch runs before any third-party imports."""
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from http.client import HTTPException
from pathlib import Path

from tools.bootstrap import REQUIREMENTS, ROOT, SITE, UPDATE, digest, read
from tools.sources import INDEXES, RELEASES, core_urls, download, index_speed, rank, release_urls
from tools.updater import fetch

CATALOG = ROOT / "components.json"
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
    for source in RELEASES:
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


CORE = re.compile(r"^arkguardrl-core @ (https://\S+-win_amd64\.whl)( [^\n]*\n\s+--hash=sha256:([0-9a-f]{64}))", re.M)
# The largest dependency stands for the speed of an index.
SAMPLE = re.compile(r"^onnxruntime==.*\n((?:\s+--hash=sha256:[0-9a-f]{64}.*\n)+)", re.M)
SIZE = 84e6  # What a first start downloads from the index, in bytes.


def estimate(seconds, rate):
    """Percentage of the installation, guessed from the measured speed: uv tells no progress. Slows down instead of ending early."""
    part = seconds / (SIZE / (rate or 1e6) + 5)  # And some time to unpack.
    return int(90 * part if part < 1 else 99 - 9 * math.exp(1 - part))


def sync(target, requirements, report=None):
    """Build beside the live runtime. uv reconciles a copy, never the running interpreter."""
    if SITE.is_dir():
        shutil.copytree(SITE, target)
    else:
        target.mkdir(parents=True)
    text = requirements.read_text(encoding="utf-8")
    core = CORE.search(text)  # It is not on PyPI.
    url = core[1]
    name = url.rsplit("/", 1)[1]
    hashes = re.findall("[0-9a-f]{64}", SAMPLE.search(text)[1])
    with tempfile.TemporaryDirectory(dir=UPDATE) as temp:
        wheel, pinned = Path(temp) / name, Path(temp) / "runtime.txt"
        download(core_urls(url), wheel, sha256=core[3])
        pinned.write_text(CORE.sub(lambda m: f"arkguardrl-core @ {wheel.as_uri()}{m[2]}", text), encoding="utf-8")
        rates = {}

        def measure(index):
            rates[index] = index_speed(index, "onnxruntime", "(?:" + "|".join(hashes) + ")")
            return rates[index]

        indexes = rank(INDEXES, measure)
        rate, start = rates.get(indexes[0]), time.monotonic()
        for index in indexes:
            uv = subprocess.Popen(
                [ROOT / "runtime/uv.exe", "--no-config", "--no-python-downloads", "pip", "sync",
                 "--python", ROOT / "runtime/python.exe", "--target", target, "--require-hashes",
                 "--only-binary", ":all:", "--link-mode", "copy", "--default-index", index, pinned],
                cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            while True:
                if report:
                    report(estimate(time.monotonic() - start, rate))
                try:
                    errors = uv.communicate(timeout=0.5)[1]
                    break
                except subprocess.TimeoutExpired:
                    pass
            if not uv.returncode:
                break
        else:
            message = errors.decode("utf8", "replace").strip()
            raise RuntimeError("依赖安装失败，请检查网络和剩余空间。" + " ".join(message.splitlines()[-3:]))
    (target / ".requirements").write_text(digest(requirements), encoding="ascii")


def progress(message, percent=None):
    print(json.dumps({"progress": message, "percent": percent}), flush=True)


def fetch_group(tag, group, item, target, report=None):
    message = f"正在下载 {GROUPS.get(group, '识别与布阵模型')}"
    download(release_urls(tag, f"ArkHarness-{group}-{item['sha256']}.zip"), target, sha256=item["sha256"], size=item["size"],
             report=report and (lambda percent: report(message, percent)))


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
            fetch_group(catalog["tag"], key, item, archive, progress)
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
        progress("正在安装依赖")
        UPDATE.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=UPDATE) as temp:
            new = Path(temp) / "packages"
            sync(new, ROOT / REQUIREMENTS, lambda percent: progress("正在安装依赖", percent))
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


def receipt(tag):
    """What was last installed for this version. A newer list of models must not make it unusable."""
    return UPDATE / f"installed-{tag}.json"


def record(catalog, key):
    path = receipt(catalog["tag"])
    done = saved_receipt(catalog["tag"])
    done[key] = catalog["groups"][key]
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(done), encoding="utf8")
    temp.replace(path)


def saved_receipt(tag):
    try:
        found = read(receipt(tag))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def inventory(catalog):
    """ready: the files on disk are a complete version made for this program. update: a newer one can be downloaded."""
    shipped, done = read(CATALOG)["groups"], saved_receipt(catalog["tag"])
    rows = []
    for key, label in GROUPS.items():
        newest = catalog["groups"][key]
        present = any((ROOT / name).is_file() for name in newest["files"])
        known = [newest, *filter(None, (done.get(key), shipped[key]))] if present else []
        current = next((item for item in known if matches(item)), None)
        rows.append(dict(key=key, name=label, size=newest["size"], version=(current or newest)["sha256"][:8], installed=present,
                         ready=current is not None, update=current is not None and current["sha256"] != newest["sha256"]))
    return rows


def manage(action, key):
    catalog = current(refresh=action == "refresh")
    if action in ("install", "remove") and key in GROUPS:
        install(catalog, key, action == "remove")
        if action == "install":
            record(catalog, key)
    elif action not in ("list", "refresh"):
        raise ValueError("未知模型操作")
    return inventory(catalog)


if __name__ == "__main__":
    action, *args = sys.argv[1:]
    result = prepare() if action == "prepare" else manage(action, *args)
    print(json.dumps(result))
