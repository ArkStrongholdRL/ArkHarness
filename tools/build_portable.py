"""Assemble a local, self-contained Windows x64 archive from the working tree."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
ENV = BUILD / "portable-env"
DIST = ROOT / "dist"
ENGINE = Path("engines/newsim-lifted")
STRONG = Path("engines/hyouv-strong-v070")
WEIGHTS = ("models/lifted/lifted.pt", "models/strong/distill_run02_abyss_best.pt")


def copy(src, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)


def files(src, dest, *patterns):
    for pattern in patterns:
        for path in src.glob(pattern):
            if path.is_file() and "__pycache__" not in path.parts:
                copy(path, dest / path.relative_to(src))


def runtime(out):
    base = Path(sys.base_prefix)
    if sys.version_info[:2] != (3, 12) or sys.platform != "win32" or sys.maxsize < 2**32:
        raise SystemExit("Build with the project's x64 Windows Python 3.12 environment")
    subprocess.run(
        ["uv", "sync", "--locked", "--no-dev", "--link-mode", "copy", "--python", sys.executable],
        cwd=ROOT,
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(ENV)},
        check=True,
    )
    dest = out / "runtime"
    files(base, dest, "python*.dll", "python*.exe", "LICENSE.txt")
    skip = shutil.ignore_patterns(
        "__pycache__", "*.pyc", "*.pyo", "site-packages", "idlelib", "ensurepip", "test", "tests"
    )
    for name in ("Lib", "DLLs", "tcl"):
        shutil.copytree(base / name, dest / name, ignore=skip)
    shutil.copytree(
        ENV / "Lib/site-packages",
        dest / "Lib/site-packages",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "_virtualenv.*", "*.pth", "include"),
    )
    (dest / "python312._pth").write_text(
        ".\nDLLs\nLib\nLib/site-packages\n..\nimport site\n", encoding="ascii"
    )
    crt = sorted(
        p
        for key in ("ProgramFiles", "ProgramFiles(x86)")
        for p in Path(os.environ[key]).glob(
            "Microsoft Visual Studio/*/*/VC/Redist/MSVC/*/x64/Microsoft.VC*.CRT"
        )
    )
    if not crt:
        raise SystemExit("Install the Visual Studio C++ x64 redistributable build files")
    files(crt[-1], dest, "*.dll")
    node = Path(shutil.which("node.exe"))
    version = subprocess.check_output([node, "-v"], text=True).strip()
    license_file = BUILD / f"node-{version}-LICENSE"
    if not license_file.exists():
        urllib.request.urlretrieve(f"https://cdn.jsdelivr.net/gh/nodejs/node@{version}/LICENSE", license_file)
    if not license_file.read_text(encoding="utf8").startswith("Node.js is licensed"):
        raise ValueError("Missing Node.js license")
    copy(license_file, dest / "NODE-LICENSE.txt")
    copy(node, dest / "node.exe")
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run(
        [
            csc,
            "/nologo",
            "/target:winexe",
            "/platform:x64",
            "/r:System.Windows.Forms.dll",
            f"/out:{out / 'ArkHarness.exe'}",
            ROOT / "packaging/Launcher.cs",
        ],
        check=True,
    )


def assemble(out, engine, strong):
    runtime(out)
    files(
        ROOT,
        out,
        "harness/**/*.py",
        "harness/**/*.html",
        "bridge/*.mjs",
        "bridge/*.json",
        "calib/*.json",
        "resource/default_pipeline.json",
        "resource/pipeline/*.json",
        "resource/image/**/*.png",
        "data/catalog-newsim.json",
        "data/catalog.json",
        "data/wave_tables.json",
        "data/stages-act3-hazard.json",
        "public/hero.png",
        "package.json",
        "LICENSE",
        "tools/obs_hud.py",
        "tools/obs_hud.html",
        "tools/launcher.py",
        "packaging/Launcher.cs",
        "packaging/smoke.py",
        "packaging/README.md",
        "pyproject.toml",
        "uv.lock",
    )
    # The table generator records its local engine checkout in the metadata.
    table = out / "data/wave_tables.json"
    waves = json.loads(table.read_bytes())
    waves["source"].pop("engine", None)
    table.write_text(json.dumps(waves, ensure_ascii=False, separators=(",", ":")), encoding="utf8")
    for folder in ("resource/model/ocr", "resource/model/ocr/digits"):
        for name in ("keys.txt", "det.onnx", "rec.onnx"):
            copy(ROOT / folder / name, out / folder / name)
    for name in WEIGHTS:
        copy(ROOT / name, out / name)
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
        "data/versions/act3autochess-v3_1_1/*.json",
        "tools/rl/**/*.mjs",
        "tools/rl/py/model*.py",
        "tools/versions/*.mjs",
        "schemas/*.json",
    )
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
        "catalog": (STRONG / "simulator/engine/data/versions/act3autochess-v3_1").as_posix(),
        "fallback_policy": WEIGHTS[0],
    }
    cfg["live"].update(policy=WEIGHTS[0], restart=False, loop=False, multi=False, games=1)
    cfg["recording"] = {"enabled": False}
    cfg["hud"] = {"enabled": False, "danmaku_room": None}
    (out / "config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf8")
    copy(ROOT / "packaging/README.md", out / "使用说明.txt")


def check(out):
    env = dict(os.environ)
    env.pop("ARK_HARNESS_CONFIG", None)
    env["PATH"] = os.pathsep.join(
        [str(out / "runtime"), os.environ["WINDIR"] + "/System32", os.environ["WINDIR"]]
    )
    subprocess.run(
        [out / "runtime/python.exe", "-B", "-X", "utf8", "packaging/smoke.py"],
        cwd=out,
        env=env,
        check=True,
        timeout=150,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, default=ROOT.parent / "ArkHarness-engine/newsim-lifted")
    parser.add_argument("--strong", type=Path, default=ROOT.parent / "ArkHarness-engine/hyouv-strong-v070")
    args = parser.parse_args()
    DIST.mkdir(exist_ok=True)
    BUILD.mkdir(exist_ok=True)
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf8"))["project"]["version"]
    target = DIST / f"ArkHarness-v{version}-windows-x64-portable.zip"
    with tempfile.TemporaryDirectory(dir=BUILD) as temp:
        stage = Path(temp) / "ArkHarness"
        assemble(stage, args.engine, args.strong)
        check(stage)
        pending = Path(temp) / target.name
        with zipfile.ZipFile(pending, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as bundle:
            for file in sorted(stage.rglob("*")):
                if file.is_file() and file.relative_to(stage).parts[0] not in {
                    "logs",
                    "debug",
                    "samples",
                    "config",
                }:
                    bundle.write(file, file.relative_to(temp).as_posix())
        with zipfile.ZipFile(pending) as bundle:
            destination = Path(temp) / "解压 测试"
            bundle.extractall(destination)
        check(destination / "ArkHarness")
        pending.replace(target)
    with target.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    target.with_suffix(".zip.sha256").write_text(f"{digest}  {target.name}\n", encoding="ascii")
    print(target, digest)


if __name__ == "__main__":
    main()
