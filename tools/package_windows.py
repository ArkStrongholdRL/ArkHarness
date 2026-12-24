"""Package built content (tools/build_content.py) as a self-contained Windows x64 archive."""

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

from build_content import ASSETS, BUILD, CONTENT, DIST, ROOT, copy, files, sha256, take, version

ENV = BUILD / "portable-env"
WIN32_DLL = Path("Lib/site-packages/maa/bin/MaaWin32ControlUnit.dll")
STOCK_SHA = "17ea2e0b854a3845e7072b1fa1dcb8346edc29f2cbc55c703b8e29dc73ca0b27"
PATCHED_SHA = "fe7e7ba0d7fa11ed0ede4d19f8d1e1b6fa10b7b83584f43ea153193f5ef7132f"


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
    files(base, dest, "python*.dll", "python.exe", "pythonw.exe", "LICENSE.txt")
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


def assemble(out, content, full, patched):
    take(content, out)
    files(ASSETS, out, "public/arkharness.ico")
    files(ROOT, out, "tools/hotkey.py", "tools/adb_discovery.py",
          "packaging/Launcher.cs", "packaging/smoke.py", "packaging/README.md")
    copy(ROOT / "packaging/README.md", out / "使用说明.txt")
    runtime(out, full, patched)


def write_manifest(out, version, variant):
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
    manifest = {"version": version, "variant": variant, "base": hashlib.sha256(identity.encode()).hexdigest()[:16], "files": app}
    (out / "version.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def patch(out, manifest):
    """Release assets for hot updates: the manifest and every app file it lists."""
    # Names must match tools/updater.assets.
    stem = f"ArkHarness-v{manifest['version']}-update" + ("-full" if manifest["variant"] == "full" else "")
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
    print(target, target.stat().st_size, sha256(target), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--launcher-only", action="store_true", help="Build ArkHarness.exe in the checkout using .venv"
    )
    parser.add_argument("--variant", choices=["portable", "full"], default="portable")
    parser.add_argument("--content", type=Path, help="Built content folder (default: build/content/<variant>)")
    parser.add_argument("--win32-dll", type=Path, default=Path(sys.prefix) / WIN32_DLL)
    parser.add_argument("--seven-zip", type=Path, help="Also build a solid 7z using this 7z.exe or 7za.exe")
    parser.add_argument("--release", action="store_true",
                        help="Recheck each extracted package under a path with spaces and Chinese characters")
    parser.add_argument("--update", action="store_true",
                        help="Also create the hot update assets. Installations with another base ignore them.")
    args = parser.parse_args()
    if args.launcher_only:
        build_launcher(ROOT)
        print(ROOT / "ArkHarness.exe")
        return
    DIST.mkdir(exist_ok=True)
    BUILD.mkdir(exist_ok=True)
    target = DIST / f"ArkHarness-v{version()}-windows-x64-{args.variant}.zip"
    with tempfile.TemporaryDirectory(dir=BUILD) as temp:
        stage = Path(temp) / "ArkHarness"
        assemble(stage, args.content or CONTENT / args.variant, args.variant == "full", args.win32_dll)
        manifest = write_manifest(stage, version(), args.variant)
        check(stage, args.variant)
        archive(stage, target, release=args.release, variant=args.variant)
        if args.update:
            patch(stage, manifest)
        if args.seven_zip:
            archive(stage, target.with_suffix(".7z"), args.seven_zip.resolve(), release=args.release, variant=args.variant)


if __name__ == "__main__":
    main()
