"""Build the platform independent part of a release package: models, resources, code and settings.

tools/package_windows.py and tools/package_macos.py each add a runtime, a launcher and device settings to it.
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
# Packaged without the prefix: assets/X ships as X.
ASSETS = ROOT / "assets"
BUILD = ROOT / "build"
CONTENT = BUILD / "content"
DIST = ROOT / "dist"
OCR_FILES = ("resource/model/ocr/keys.txt", "resource/model/ocr/det.onnx", "resource/model/ocr/rec.onnx")


def copy(src, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)


def files(src, dest, *patterns):
    for pattern in patterns:
        for path in src.glob(pattern):
            if src in (ROOT, ASSETS) and {"tmp", "portrait", "commander-masked", "commander-card"}.intersection(path.relative_to(src).parts):
                continue
            if path.is_file() and "__pycache__" not in path.parts:
                copy(path, dest / path.relative_to(src))


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def bundle_alpha(out):
    sys.path.insert(0, str(ROOT))
    from harness.adapters.alpha_assets import ALPHA_WEIGHT, DIGESTS, MULTI_PATH, MULTI_SHA256, SOURCE_FILES

    src = ASSETS / "static/alpha-ark"
    # Export only tracked runtime files from the static submodule.
    paths = subprocess.check_output(
        ["git", "-C", src, "ls-tree", "-r", "--name-only", "HEAD", "--", *SOURCE_FILES], text=True,
    ).splitlines()
    subprocess.run(["git", "-C", src, "diff", "--exit-code", "HEAD", "--", *paths], check=True)
    for name in paths:
        if name == "LICENSE" or name.endswith((".md", ".json")):
            copy(src / name, out / "engines/alpha-ark" / name)
    weights = {Path("models/alpha-ark") / name: digest for name, digest in DIGESTS.items()}
    weights[Path(MULTI_PATH)] = MULTI_SHA256
    for weight, digest in weights.items():
        if sha256(ROOT / weight) != digest:
            raise ValueError(f"Invalid AlphaArk weight: {weight}")
        copy(ROOT / weight, out / weight)
    return f"models/alpha-ark/{ALPHA_WEIGHT}"


def assemble(out):
    if not (ASSETS / "static/data/act3autochess-v3_1_2").is_dir():
        raise SystemExit("Fetch the static data first: git submodule update --init assets/static")
    files(
        ASSETS,
        out,
        "alpha-ark/*",
        "calib/*.json",
        "calib/pc/*.json",
        "resource/default_pipeline.json",
        "resource/model/classify/shop_faces.onnx",
        "resource/pipeline/*.json",
        "resource/image/board/hand-monstr-prosthesis.png",
        "resource/image/board/hand-sale*.png",
        "resource/image/deploy/leader-marker*.png",
        "resource/image/entry/activity-time.png",
        "resource/image/preparation/*-label.png",
        "resource/image/shop/*-label.png",
        "static/resource/image/**/*.png",
        "resource_pc/pipeline/*.json",
        "static/resource_pc/image/**/*.png",
        "resource_pc_keys/pipeline/*.json",
        "resource_macos/pipeline/*.json",
        "static/data/catalog-newsim.json",
        "static/data/act3autochess-v3_1_2/*.json",
        "static/commander/*.png",
        "data/wave_tables.json",
        "data/stages-act3-hazard.json",
        "public/hero.png",
        "public/hero-compact.png",
    )
    files(
        ROOT,
        out,
        "harness/**/*.py",
        "harness/**/*.html",
        "bridge/sidecar.mjs",
        "bridge/player_loadout_v3_1_1.json",
        "LICENSE",
        "NOTICE",
        "licenses/*.txt",
        "tools/obs_hud.py",
        "tools/obs_hud.html",
        "tools/launcher.py",
        "tools/launcher_log.py",
        "tools/problem_report.py",
        "tools/bootstrap.py",
        "tools/updater.py",
        "tools/agent_bridge.py",
        "tools/agent_mcp.py",
        "tools/guide_rag/guide_mcp.py",
        "tools/guide_rag/guide_rag.py",
        "tools/guide_rag/guide_index.json",
        "pyproject.toml",
        "uv.lock",
    )
    # The table generator records its local engine checkout in the metadata.
    table = out / "data/wave_tables.json"
    waves = json.loads(table.read_bytes())
    waves["source"].pop("engine", None)
    table.write_text(json.dumps(waves, ensure_ascii=False, separators=(",", ":")), encoding="utf8")
    for path in (*OCR_FILES, "resource/model/ocr/digits/keys.txt", "resource/model/ocr/digits/rec.onnx"):
        copy(ASSETS / path, out / path)
    field = Path("integrations/field-recognition")
    for name in ("field_infer.py", "field_geom.json", "field_meta.json", "field_model.onnx",
                 "equip_infer.py", "item_meta.json", "item_model.onnx"):
        copy(ROOT / field / name, out / field / name)
    # Without the golden model the harness settles golden copies from the ledger and the detail panel.
    if (ROOT / field / "item_gold.onnx").is_file():
        copy(ROOT / field / "item_gold.onnx", out / field / "item_gold.onnx")
    default_policy = bundle_alpha(out)
    write_config(out, default_policy)


def write_config(out, policy):
    """The example settings with the models inside the application folder."""
    cfg = yaml.safe_load((ROOT / "config_example.yaml").read_text(encoding="utf8"))
    cfg["paths"] = {
        "models": "models",
        "fallback_policy": policy,
    }
    cfg["live"].update(policy=policy, restart=False, loop=False, multi=False, games=1)
    cfg["recording"] = {"enabled": False}
    cfg["hud"] = {"enabled": False, "danmaku_room": None}
    (out / "config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf8")


def version():
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def take(source, out):
    """Start a package from built content, which stays reusable for other packages."""
    if not (source / "config.yaml").is_file():
        raise SystemExit(f"Run tools/build_content.py first: {source} is missing")
    shutil.copytree(source, out)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    out = CONTENT
    shutil.rmtree(out, ignore_errors=True)
    assemble(out)
    print(out, sum(p.stat().st_size for p in out.rglob("*") if p.is_file()), flush=True)


if __name__ == "__main__":
    main()
