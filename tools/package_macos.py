"""Package built content (tools/build_content.py) as a self-contained macOS arm64 archive."""

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from build_content import BUILD, CONTENT, DIST, ROOT, copy, sha256, take, version

ENV = BUILD / "macos-env"
MACOS = "13.0"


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


def configure(out):
    path = out / "config.yaml"
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    cfg["device"] = {"controller": "macos"}
    cfg["live"]["use_mumu"] = False
    path.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")


def shell(out):
    """Build the desktop shell with its page. ArkHarness.app loads it from the program folder."""
    npm, npx = shutil.which("npm"), shutil.which("npx")
    if not npm or not shutil.which("cargo"):
        raise SystemExit("Building the desktop app needs Node.js and Rust")
    subprocess.run([npm, "ci"], cwd=ROOT / "ui", check=True)
    subprocess.run([npx, "tauri", "build", "--no-bundle", "--ci", "--", "--lib", "--locked"], cwd=ROOT / "ui",
                   env={**os.environ, "MACOSX_DEPLOYMENT_TARGET": MACOS}, check=True)
    copy(ROOT / "ui/src-tauri/target/release/libarkharness_lib.dylib", out / "libarkharness.dylib")


def bundle(app):
    """The main program carries no version, so it keeps its signature and with it the privacy permissions."""
    contents = app / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    subprocess.run(["clang", "-Os", "-Wall", "-Werror", "-arch", "arm64", f"-mmacosx-version-min={MACOS}",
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
        "LSMinimumSystemVersion": MACOS,
        "LSApplicationCategoryType": "public.app-category.utilities",
        "NSHighResolutionCapable": True,
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    }))
    subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)


def check(package):
    """Start the extracted package once: the window must load, then the default model and the engine."""
    env = {**os.environ, "PATH": "/usr/bin:/bin"}
    subprocess.run([package / "ArkHarness.app/Contents/MacOS/ArkHarness", "--smoke"], env=env, check=True, timeout=180)
    subprocess.run(["codesign", "--verify", "--strict", package / "ArkHarness.app"], check=True)
    out = package / "app"
    code = ("from harness.config import settings; from harness.decision import checkpoint_backend; "
            "from harness.adapters.alpha_layout import prepare; from harness.engine import SOLO, engine_for; import maa.tasker; "
            "checkpoint_backend(settings('live').policy); prepare(); engine_for(SOLO)")
    env["PATH"] = f"{out / 'runtime/bin'}:/usr/bin:/bin"
    subprocess.run([out / "runtime/bin/python3.12", "-B", "-X", "utf8", "-c", code], cwd=out, env=env, check=True,
                   timeout=120)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--content", type=Path, default=CONTENT, help="Built content folder")
    parser.add_argument("--release", action="store_true", help="Start the extracted package once before accepting it")
    args = parser.parse_args()
    DIST.mkdir(exist_ok=True)
    BUILD.mkdir(exist_ok=True)
    target = DIST / f"ArkHarness-v{version()}-macos-arm64.zip"
    with tempfile.TemporaryDirectory(dir=BUILD) as temp:
        package = Path(temp) / "ArkHarness"
        out = package / "app"
        take(args.content, out)
        runtime(out / "runtime")
        configure(out)
        copy(ROOT / "tools/desktop.py", out / "tools/desktop.py")
        shell(out)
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
