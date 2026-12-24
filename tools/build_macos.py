"""Build the macOS arm64 archive from the Windows Portable ZIP of the same commit.

Everything outside runtime/ is platform independent, so only the runtime, launcher and settings change.
"""

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path

import yaml

from build_portable import BUILD, DIST, ROOT, copy, sha256

ENV = BUILD / "macos-env"
NODE = "node-v24.12.0-darwin-arm64"
NODE_SHA = "319f221adc5e44ff0ed57e8a441b2284f02b8dc6fc87b8eb92a6a93643fd8080"
WINDOWS_ONLY = ("runtime/", "ArkHarness.exe", "version.json", "packaging/Launcher.cs", "tools/hotkey.py",
                "使用说明.txt")


def extract(archive, out):
    with zipfile.ZipFile(archive) as bundle:
        for item in bundle.infolist():
            name = item.filename.removeprefix("ArkHarness/")
            if not item.is_dir() and not name.startswith(WINDOWS_ONLY):
                bundle.extract(item, out.parent)


def runtime(dest):
    if sys.version_info[:2] != (3, 12) or sys.platform != "darwin" or os.uname().machine != "arm64":
        raise SystemExit("Build with a uv-managed arm64 macOS Python 3.12")
    base = Path(sys.base_prefix)
    if not (base / "lib/libpython3.12.dylib").is_file():
        raise SystemExit(f"{base} is not a relocatable uv-managed Python")
    subprocess.run(["uv", "sync", "--locked", "--no-default-groups", "--link-mode", "copy", "--python", sys.executable],
                   cwd=ROOT, env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(ENV)}, check=True)
    lib = Path("lib/python3.12")
    shutil.copytree(base, dest, symlinks=True, ignore=shutil.ignore_patterns(
        "__pycache__", "site-packages", "idlelib", "ensurepip", "test", "include", "pkgconfig", "share"))
    shutil.copytree(ENV / lib / "site-packages", dest / lib / "site-packages", symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", "_virtualenv.*", "*.pth", "tests"))
    archive = BUILD / f"{NODE}.tar.gz"
    if not archive.exists():
        urllib.request.urlretrieve(f"https://nodejs.org/dist/{NODE.split('-')[1]}/{archive.name}", archive)
    if sha256(archive) != NODE_SHA:
        raise SystemExit(f"Unexpected Node.js archive: {archive}")
    with tarfile.open(archive) as bundle:
        for member, target in (("bin/node", "bin/node"), ("LICENSE", "NODE-LICENSE.txt")):
            with bundle.extractfile(f"{NODE}/{member}") as src, (dest / target).open("wb") as out:
                shutil.copyfileobj(src, out)
    (dest / "bin/node").chmod(0o755)


def configure(out):
    path = out / "config.yaml"
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    cfg["device"] = {"controller": "macos"}
    cfg["live"]["use_mumu"] = False
    path.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")


def bundle(app):
    """A small native shell. It carries no version, so an unchanged shell keeps its privacy permissions."""
    contents = app / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    subprocess.run(["clang", "-Os", "-Wall", "-Werror", "-arch", "arm64", "-mmacosx-version-min=13.0",
                    "-framework", "CoreFoundation", "-o", contents / "MacOS/ArkHarness",
                    ROOT / "packaging/ArkHarness.c"], check=True)
    icons = app / "ArkHarness.iconset"
    icons.mkdir()
    for size in (16, 32, 128, 256, 512):
        for scale, suffix in ((1, ""), (2, "@2x")):
            subprocess.run(["sips", "-z", str(size * scale), str(size * scale), ROOT / "docs/images/arkharness.png",
                            "--out", icons / f"icon_{size}x{size}{suffix}.png"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["iconutil", "-c", "icns", icons, "-o", contents / "Resources/ArkHarness.icns"], check=True)
    shutil.rmtree(icons)
    (contents / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": "com.arkstrongholdrl.arkharness",
        "CFBundleName": "ArkHarness",
        "CFBundleDisplayName": "ArkHarness",
        "CFBundleExecutable": "ArkHarness",
        "CFBundleIconFile": "ArkHarness",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": "1",
        "CFBundleDevelopmentRegion": "zh_CN",
        "LSMinimumSystemVersion": "13.0",
        "LSApplicationCategoryType": "public.app-category.utilities",
        "NSHighResolutionCapable": True,
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    }))
    subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)


def check(package):
    """Start the extracted package once: the window must load, then the default model and engine."""
    env = {**os.environ, "PATH": "/usr/bin:/bin"}
    subprocess.run([package / "ArkHarness.app/Contents/MacOS/ArkHarness", "--smoke"], env=env, check=True, timeout=120)
    subprocess.run(["codesign", "--verify", "--strict", package / "ArkHarness.app"], check=True)
    out = package / "app"
    code = ("from harness.config import settings; from harness.decision import checkpoint_backend; "
            "from harness.sidecar import Sidecar; import maa.tasker; "
            "checkpoint_backend(settings('live').policy); sc = Sidecar(); sc.request('capabilities', {}); sc.close()")
    env["PATH"] = f"{out / 'runtime/bin'}:/usr/bin:/bin"
    subprocess.run([out / "runtime/bin/python3.12", "-B", "-X", "utf8", "-c", code], cwd=out, env=env, check=True,
                   timeout=120)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("portable", type=Path, help="ArkHarness-v*-windows-x64-portable.zip")
    parser.add_argument("--release", action="store_true", help="Start the extracted package once before accepting it")
    args = parser.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if args.portable.name != f"ArkHarness-v{version}-windows-x64-portable.zip":
        raise SystemExit(f"Expected the v{version} Portable ZIP")
    DIST.mkdir(exist_ok=True)
    BUILD.mkdir(exist_ok=True)
    target = DIST / f"ArkHarness-v{version}-macos-arm64.zip"
    with tempfile.TemporaryDirectory(dir=BUILD) as temp:
        unpacked = Path(temp) / "portable/ArkHarness"
        extract(args.portable, unpacked)
        package = Path(temp) / "ArkHarness"
        package.mkdir()
        out = unpacked.rename(package / "app")
        runtime(out / "runtime")
        configure(out)
        copy(ROOT / "tools/launcher_app.py", out / "tools/launcher_app.py")
        bundle(package / "ArkHarness.app")
        copy(ROOT / "packaging/README-macos.md", package / "使用说明.md")
        # ditto keeps symlinks and executable bits, which zipfile drops.
        pending = Path(temp) / target.name
        subprocess.run(["ditto", "-c", "-k", "--norsrc", "--keepParent", package, pending], check=True)
        if args.release:
            moved = Path(temp) / "解压 测试"
            subprocess.run(["ditto", "-x", "-k", pending, moved], check=True)
            check(moved / "ArkHarness")
        pending.replace(target)
    print(target, target.stat().st_size, sha256(target), flush=True)


if __name__ == "__main__":
    main()
