"""Build the platform independent part of a release package: engines, models, resources, code and settings.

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
ENGINE = Path("engines/newsim-lifted")
STRONG = Path("engines/hyouv-strong-v070")
STRONG_WEIGHT = Path("models/strong/distill_run02_abyss_best.pt")
POLICIES = ("fuzou-latest",)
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
    from harness.adapters.alpha_assets import ALPHA_WEIGHT, DIGESTS, REVISION

    src = ROOT / ".local/alpha-ark"
    # Export only tracked upstream files from the pinned commit.
    paths = subprocess.check_output(
        ["git", "-C", src, "ls-tree", "-r", "--name-only", REVISION, "--",
         "LICENSE", "NOTICE.md", "README.md", "training", "data/pool", "engine/tables_v3_1_1.json"],
        text=True,
    ).splitlines()
    subprocess.run(["git", "-C", src, "diff", "--exit-code", REVISION, "--", *paths], check=True)
    for name in paths:
        if name == "LICENSE" or name.endswith((".md", ".mjs", ".py", ".json")):
            copy(src / name, out / "engines/alpha-ark" / name)
    for name, digest in DIGESTS.items():
        weight = Path("models/alpha-ark") / name
        if sha256(ROOT / weight) != digest:
            raise ValueError(f"Invalid AlphaArk weight: {name}")
        copy(ROOT / weight, out / weight)
    helper = Path("training/train/gen/online_numpy.py")
    copy(src / helper, out / "engines/alpha-ark" / helper)
    return f"models/alpha-ark/{ALPHA_WEIGHT}"


def assemble(out, engine, strong):
    if not (ASSETS / "ui/index.html").is_file():
        raise SystemExit("Build the launcher page first: npm ci && npm run build in ui/")
    files(
        ASSETS,
        out,
        "calib/*.json",
        "calib/pc/*.json",
        "resource/default_pipeline.json",
        "resource/model/classify/shop_faces.onnx",
        "resource/pipeline/*.json",
        "resource/image/**/*.png",
        "resource_pc/pipeline/*.json",
        "resource_pc/image/**/*.png",
        "resource_pc_keys/pipeline/*.json",
        "resource_macos/pipeline/*.json",
        "data/catalog-newsim.json",
        "data/catalog.json",
        "data/wave_tables.json",
        "data/stages-act3-hazard.json",
        "ui/**/*",
        "public/hero.png",
        "public/hero-compact.png",
    )
    files(
        ROOT,
        out,
        "harness/**/*.py",
        "harness/**/*.html",
        "bridge/*.mjs",
        "bridge/*.json",
        "package.json",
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
    for policy in POLICIES:
        for suffix in (".onnx", ".spec.json"):
            name = policy + suffix
            copy(ROOT / "models/adapter/onnx" / name, out / "models/adapter/models" / name)
    files(
        engine,
        out / ENGINE,
        "package.json",
        "LICENSE*",
        "NOTICE*",
        "server/**/*.js",
        "shared/**/*.js",
        "server/**/*.json",
        "shared/**/*.json",
        "tools/rl/**/*.json",
        "server/**/*.mjs",
        "shared/**/*.mjs",
        "data/*.json",
        "data/versions/act3autochess-v3_1/*.json",
        "data/versions/act3autochess-v3_1_1/*.json",
        "tools/rl/**/*.mjs",
        "tools/rl/py/model*.py",
        "tools/versions/*.mjs",
        "schemas/*.json",
    )
    default_policy = bundle_alpha(out)
    if strong is not None:
        copy(ROOT / STRONG_WEIGHT, out / STRONG_WEIGHT)
        files(
            strong,
            out / STRONG,
            "LICENSE",
            "NOTICE",
            "stronghold_rl/**/*.py",
            "stronghold_sim/**/*.py",
            "config/regulation.json",
            "simulator/js/*.mjs",
            "simulator/engine/LICENSE",
            "simulator/engine/*NOTICE*",
            "simulator/engine/package.json",
            "simulator/engine/server/**/*.js",
            "simulator/engine/shared/**/*.js",
            "simulator/engine/data/versions/act3autochess-v3_1/*.json",
        )
    cfg = yaml.safe_load((ROOT / "config_example.yaml").read_text(encoding="utf8"))
    cfg["paths"] = {
        "engine": ENGINE.as_posix(),
        "newsim_engine": ENGINE.as_posix(),
        "models": "models",
        "catalog": (ENGINE / "data/versions/act3autochess-v3_1_1").as_posix(),
        "fallback_policy": default_policy,
    }
    cfg["live"].update(policy=default_policy, restart=False, loop=False, multi=False, games=1)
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=["portable", "full"], default="portable")
    parser.add_argument("--engine", type=Path, default=ROOT.parent / "ArkHarness-engine/newsim-lifted")
    parser.add_argument("--strong", type=Path, default=ROOT.parent / "ArkHarness-engine/hyouv-strong-v070")
    args = parser.parse_args()
    out = CONTENT / args.variant
    shutil.rmtree(out, ignore_errors=True)
    assemble(out, args.engine, args.strong if args.variant == "full" else None)
    print(out, sum(p.stat().st_size for p in out.rglob("*") if p.is_file()), flush=True)


if __name__ == "__main__":
    main()
