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
# Packaged without the prefix: assets/X ships as X.
ASSETS = ROOT / "assets"
BUILD = ROOT / "build"
ENV = BUILD / "portable-env"
DIST = ROOT / "dist"
WIN32_DLL = Path("Lib/site-packages/maa/bin/MaaWin32ControlUnit.dll")
STOCK_SHA = "17ea2e0b854a3845e7072b1fa1dcb8346edc29f2cbc55c703b8e29dc73ca0b27"
PATCHED_SHA = "fe7e7ba0d7fa11ed0ede4d19f8d1e1b6fa10b7b83584f43ea153193f5ef7132f"
ENGINE = Path("engines/newsim-lifted")
STRONG = Path("engines/hyouv-strong-v070")
STRONG_WEIGHT = Path("models/strong/distill_run02_abyss_best.pt")
POLICIES = ("fuzou-latest",)
DEFAULT_POLICY = "models/alpha-ark/econ-v0.3.0"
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


def runtime(out, full, patched):
    base = Path(sys.base_prefix)
    if sys.version_info[:2] != (3, 12) or sys.platform != "win32" or sys.maxsize < 2**32:
        raise SystemExit("Build with the project's x64 Windows Python 3.12 environment")
    subprocess.run(
        ["uv", "sync", "--locked", "--no-dev", *([] if full else ["--no-group", "torch"]),
         "--link-mode", "copy", "--python", sys.executable],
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
        ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "_virtualenv.*", "*.pth", "include",
            "tests", "*.lib", "*.pdb", "protoc.exe",
        ),
    )
    # uv sync installs the stock wheel. Only overlay the verified Win32 build.
    if sha256(dest / WIN32_DLL) != STOCK_SHA or sha256(patched) != PATCHED_SHA:
        raise SystemExit(f"Unexpected MaaFW build. Check the stock wheel and patched {patched}")
    copy(patched, dest / WIN32_DLL)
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
    build_launcher(out)


def build_launcher(out):
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run(
        [
            csc,
            "/nologo",
            "/target:winexe",
            "/platform:x64",
            "/r:System.Windows.Forms.dll",
            f"/win32icon:{ASSETS / 'public/arkharness.ico'}",
            f"/out:{out / 'ArkHarness.exe'}",
            ROOT / "packaging/Launcher.cs",
        ],
        check=True,
    )


def bundle_alpha(out):
    sys.path.insert(0, str(ROOT))
    from harness.adapters.alpha_assets import DIGESTS, REVISION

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


def assemble(out, engine, strong, patched):
    runtime(out, strong is not None, patched)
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
        "data/catalog-newsim.json",
        "data/catalog.json",
        "data/wave_tables.json",
        "data/stages-act3-hazard.json",
        "public/hero.png",
        "public/hero-compact.png",
        "public/arkharness.ico",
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
        "tools/bootstrap.py",
        "tools/updater.py",
        "tools/hotkey.py",
        "tools/agent_bridge.py",
        "tools/agent_mcp.py",
        "tools/adb_discovery.py",
        "tools/guide_rag/guide_mcp.py",
        "tools/guide_rag/guide_rag.py",
        "tools/guide_rag/guide_index.json",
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
    for path in (*OCR_FILES, "resource/model/ocr/digits/keys.txt", "resource/model/ocr/digits/rec.onnx"):
        copy(ASSETS / path, out / path)
    field = Path("integrations/field-recognition")
    for name in ("field_infer.py", "field_geom.json", "field_meta.json", "field_model.onnx",
                 "equip_infer.py", "item_meta.json", "item_model.onnx"):
        copy(ROOT / field / name, out / field / name)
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
    bundle_alpha(out)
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
        "fallback_policy": DEFAULT_POLICY,
    }
    cfg["live"].update(policy=DEFAULT_POLICY, restart=False, loop=False, multi=False, games=1)
    cfg["recording"] = {"enabled": False}
    cfg["hud"] = {"enabled": False, "danmaku_room": None}
    (out / "config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf8")
    copy(ROOT / "packaging/README.md", out / "使用说明.txt")


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_manifest(out, version):
    """Record app files and the base fingerprint that decides whether a hot patch fits."""
    sys.path.insert(0, str(ROOT))
    from tools.bootstrap import patchable

    app, base = {}, []
    for path in sorted(out.rglob("*")):
        name = path.relative_to(out).as_posix()
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        if patchable(name):
            app[name] = sha256(path)
        elif name == (Path("runtime") / WIN32_DLL).as_posix():
            base.append((name, sha256(path)))
        elif name == "uv.lock":
            # Only third-party packages define the runtime; our own version bumps every release.
            lock = tomllib.loads(path.read_text(encoding="utf-8"))
            packages = [p for p in lock["package"] if p["name"] != "arkharness"]
            base.append((name, hashlib.sha256(json.dumps(packages, sort_keys=True).encode()).hexdigest()))
        elif name.split("/")[0] != "runtime" and name not in {"ArkHarness.exe", "config.yaml", "version.json"}:
            # The bundled Python and node are identified by version and uv.lock, not by bytes.
            base.append((name, sha256(path)))
    node = subprocess.check_output([out / "runtime/node.exe", "-v"], text=True).strip()
    identity = json.dumps({"python": sys.version.split()[0], "node": node, "files": base}, sort_keys=True)
    manifest = {"version": version, "base": hashlib.sha256(identity.encode()).hexdigest()[:16], "files": app}
    (out / "version.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def patch(out, manifest):
    """Release assets for hot updates: the manifest and every app file it lists."""
    # Names must match tools/updater.assets: ArkHarness-<tag>-update.{json,zip}.
    stem = f"ArkHarness-v{manifest['version']}-update"
    archive = DIST / f"{stem}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        for name in manifest["files"]:
            bundle.write(out / name, name)
    (DIST / f"{stem}.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    print(archive, archive.stat().st_size, len(manifest["files"]), "files", "base", manifest["base"], flush=True)


def check(out, variant):
    if sha256(out / "runtime" / WIN32_DLL) != PATCHED_SHA:
        raise SystemExit("Missing patched MaaWin32ControlUnit.dll")
    env = dict(os.environ)
    env.pop("ARK_HARNESS_CONFIG", None)
    env["PATH"] = os.pathsep.join(
        [str(out / "runtime"), os.environ["WINDIR"] + "/System32", os.environ["WINDIR"]]
    )
    subprocess.run(
        [out / "runtime/python.exe", "-B", "-X", "utf8", "packaging/smoke.py", variant],
        cwd=out,
        env=env,
        check=True,
        timeout=150,
    )


def archive(stage, target, seven_zip=None, *, release=False, variant):
    root = stage.parent
    pending = root / target.name
    members = [
        file.relative_to(root).as_posix() for file in sorted(stage.rglob("*"))
        if file.is_file() and file.relative_to(stage).parts[0] not in {"logs", "debug", "samples", "config", "update"}
        and "__pycache__" not in file.parts and "commander-card" not in file.parts
    ]
    if seven_zip:
        manifest = root / "files.txt"
        manifest.write_text("\n".join(members), encoding="utf8")
        subprocess.run(
            [seven_zip, "a", "-t7z", "-mx=7", "-md=64m", "-ms=on", "-mmt=4", "-scsUTF-8",
             pending, "@" + manifest.name], cwd=root, check=True,
        )
    else:
        with zipfile.ZipFile(pending, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
            for name in members:
                bundle.write(root / name, name)
    if release:
        destination = root / ("解压 测试 " + target.suffix[1:])
        if seven_zip:
            subprocess.run([seven_zip, "x", pending, "-o" + str(destination)], cwd=root, check=True)
        else:
            with zipfile.ZipFile(pending) as bundle:
                bundle.extractall(destination)
        check(destination / "ArkHarness", variant)
    pending.replace(target)
    with target.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    target.with_suffix(target.suffix + ".sha256").write_text(f"{digest}  {target.name}\n", encoding="ascii")
    print(target, target.stat().st_size, digest, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--launcher-only", action="store_true", help="Build ArkHarness.exe in the checkout using .venv"
    )
    parser.add_argument("--engine", type=Path, default=ROOT.parent / "ArkHarness-engine/newsim-lifted")
    parser.add_argument("--variant", choices=["portable", "full"], default="portable")
    parser.add_argument("--strong", type=Path, default=ROOT.parent / "ArkHarness-engine/hyouv-strong-v070")
    parser.add_argument("--win32-dll", type=Path, default=Path(sys.prefix) / WIN32_DLL)
    parser.add_argument("--seven-zip", type=Path, help="Also build a solid 7z using this 7z.exe or 7za.exe")
    parser.add_argument("--release", action="store_true",
                        help="Recheck each extracted package under a path with spaces and Chinese characters")
    parser.add_argument("--update-from", type=Path, help="Create update assets only for a compatible previous version.json")
    args = parser.parse_args()
    if args.launcher_only:
        build_launcher(ROOT)
        print(ROOT / "ArkHarness.exe")
        return
    DIST.mkdir(exist_ok=True)
    BUILD.mkdir(exist_ok=True)
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf8"))["project"]["version"]
    target = DIST / f"ArkHarness-v{version}-windows-x64-{args.variant}.zip"
    with tempfile.TemporaryDirectory(dir=BUILD) as temp:
        stage = Path(temp) / "ArkHarness"
        assemble(stage, args.engine, args.strong if args.variant == "full" else None, args.win32_dll)
        manifest = write_manifest(stage, version)
        check(stage, args.variant)
        if args.update_from and json.loads(args.update_from.read_bytes())["base"] != manifest["base"]:
            raise SystemExit("Runtime changed. Build without --update-from and distribute the full ZIP.")
        archive(stage, target, release=args.release, variant=args.variant)
        if args.update_from:
            patch(stage, manifest)
        if args.seven_zip:
            archive(stage, target.with_suffix(".7z"), args.seven_zip.resolve(), release=args.release, variant=args.variant)


if __name__ == "__main__":
    main()
