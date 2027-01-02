"""Package built content (tools/build_content.py) as two Windows x64 archives.

full holds everything. lite leaves out the Python packages and the models, which the launcher downloads.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path

from build_content import ASSETS, BUILD, CONTENT, DIST, ROOT, copy, files, sha256, take, version

ENV = BUILD / "portable-env"


def runtime(out):
    base = Path(sys.base_prefix)
    if sys.version_info[:2] != (3, 12) or sys.platform != "win32" or sys.maxsize < 2**32:
        raise SystemExit("Build with the project's x64 Windows Python 3.12 environment")
    subprocess.run(
        ["uv", "sync", "--locked", "--no-dev",
         "--link-mode", "copy", "--python", sys.executable],
        cwd=ROOT,
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(ENV)},
        check=True,
    )
    dest = out / "runtime"
    files(base, dest, "python*.dll", "python.exe", "pythonw.exe", "LICENSE.txt")
    skip = shutil.ignore_patterns(
        "__pycache__", "*.pyc", "*.pyo", "site-packages", "idlelib", "ensurepip", "test", "tests",
        "tkinter", "_tkinter.pyd", "tcl*.dll", "tk*.dll", "_tkinter*.pyd"
    )
    for name in ("Lib", "DLLs"):
        shutil.copytree(base / name, dest / name, ignore=skip)
    shutil.copytree(
        ENV / "Lib/site-packages",
        dest / "Lib/site-packages",
        ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "_virtualenv.*", "*.pth", "include",
            "tests", "*.lib", "*.pdb", "protoc.exe",
        ),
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
    copy(Path(shutil.which("uv")), dest / "uv.exe")
    requirements = out / "tools/runtime.txt"
    subprocess.run(["uv", "export", "--locked", "--no-dev", "--no-emit-project", "--no-header",
                    "--output-file", requirements, "--quiet"], cwd=ROOT, check=True)
    (dest / "Lib/site-packages/.requirements").write_text(sha256(requirements), encoding="ascii")
    build_launcher(out)


def build_launcher(out):
    npm = shutil.which("npm")
    if not npm or not shutil.which("cargo"):
        raise SystemExit("Building the Windows desktop app needs Node.js and Rust")
    subprocess.run([npm, "ci"], cwd=ROOT / "ui", check=True)
    subprocess.run([npm, "run", "tauri", "--", "build", "--no-bundle", "--ci", "--", "--locked"],
                   cwd=ROOT / "ui", check=True)
    copy(ROOT / "ui/src-tauri/target/release/arkharness.exe", out / "tools/ArkHarnessDesktop.exe")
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


def assemble(out, content):
    take(content, out)
    files(ASSETS, out, "public/arkharness.ico")
    files(ROOT, out, "tools/components.py", "tools/hotkey.py", "tools/adb_discovery.py", "tools/desktop.py",
          "packaging/Launcher.cs", "packaging/smoke.py", "packaging/README.md")
    copy(ROOT / "packaging/README.md", out / "使用说明.txt")
    runtime(out)


def components(out, version):
    """Publish stable archives for models. Both distributions use exactly the same catalog."""
    sys.path.insert(0, str(ROOT))
    from tools.components import GROUPS

    lock = tomllib.loads((out / "uv.lock").read_text(encoding="utf8"))
    core = next(p["version"] for p in lock["package"] if p["name"] == "arkguardrl-core"
                and "win_amd64" in p["source"].get("url", ""))
    groups = {key: [] for key in ("common", *GROUPS)}
    for path in sorted(out.rglob("*")):
        if not path.is_file():
            continue
        name = path.relative_to(out).as_posix()
        # Must match the .genrs exception in tools.bootstrap.patchable.
        shared = name.startswith("models/alpha-ark/") and name.endswith(".genrs")
        if name.startswith("models/") and not shared:
            key = {"adapter": "alpha", "alpha-ark": "alpha", "alpha-ark-v040": "alpha040", "siracusa-ai": "siracusa", "solo20": "solo20"}[name.split("/")[1]]
        elif (name.startswith(("resource/model/", "static/resource/model/"))
              or name.startswith("integrations/field-recognition/") and name.endswith(".onnx")
              or shared):
            key = "common"
        else:
            continue
        groups[key].append(name)
    catalog = dict(tag=f"v{version}", core=core, revision=1, groups={})
    for key, names in groups.items():
        if not names:
            raise ValueError(f"Empty model group: {key}")
        archive = DIST / f"{key}.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            for name in names:
                entry = zipfile.ZipInfo(name)
                entry.create_system = 3
                bundle.writestr(entry, (out / name).read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        value = sha256(archive)
        catalog["groups"][key] = dict(sha256=value, size=archive.stat().st_size,
                                      files={name: sha256(out / name) for name in names})
        archive.replace(DIST / f"ArkHarness-{key}-{value}.zip")
    (out / "components.json").write_text(json.dumps(catalog, sort_keys=True), encoding="utf8")
    copy(out / "components.json", DIST / "components.json")
    return catalog


def write_manifest(out, version):
    """Record app files and the base fingerprint that decides whether a hot patch fits."""
    sys.path.insert(0, str(ROOT))
    from tools.bootstrap import patchable

    app = {}
    for path in sorted(out.rglob("*")):
        name = path.relative_to(out).as_posix()
        if path.is_file() and "__pycache__" not in path.parts and patchable(name):
            app[name] = sha256(path)
    identity = json.dumps({"python": sys.version_info[:2], "bootstrap": sha256(out / "tools/bootstrap.py"),
                           "launcher": sha256(out / "packaging/Launcher.cs")}, sort_keys=True)
    manifest = {"version": version, "variant": "portable", "base": hashlib.sha256(identity.encode()).hexdigest()[:16], "files": app}
    (out / "version.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def patch(out, manifest, catalog):
    """Common models are shipped separately from the program patch."""
    # Names must match tools/updater.assets.
    stem = f"ArkHarness-v{manifest['version']}-update"
    archive = DIST / f"{stem}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        for name in manifest["files"]:
            if name not in catalog["groups"]["common"]["files"]:
                bundle.write(out / name, name)
    whole = dict(sha256=sha256(archive), size=archive.stat().st_size)
    (DIST / f"{stem}.json").write_text(json.dumps({**manifest, "archive": whole}, ensure_ascii=False), encoding="utf-8")
    print(archive, archive.stat().st_size, len(manifest["files"]), "files", "base", manifest["base"], flush=True)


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
        timeout=260,
    )


def check_update(out):
    """Install one working and one broken update through the real ArkHarness.exe."""
    def start(name, data):
        pending, manifest = out / "update/pending", json.loads((out / "version.json").read_text(encoding="utf-8"))
        target = pending / "files" / name
        target.parent.mkdir(parents=True)
        target.write_bytes(data)
        manifest["files"][name] = sha256(target)
        manifest["version"] += "+test"
        (pending / "version.json").write_text(json.dumps(manifest), encoding="utf-8")
        subprocess.run([out / "ArkHarness.exe", "--smoke"], check=True, timeout=300)
        assert not pending.exists() and not (out / "update/applying").exists() and not (out / "update/trial").exists()
        return manifest, json.loads((out / "version.json").read_text(encoding="utf-8"))

    wanted, good = start("packaging/README.md", b"updated")
    assert good == wanted and (out / "packaging/README.md").read_bytes() == b"updated"
    desktop = out / "tools/ArkHarnessDesktop.exe"
    before = sha256(desktop)
    _, kept = start("tools/ArkHarnessDesktop.exe", b"broken")
    assert kept == good and sha256(desktop) == before
    assert list(json.loads((out / "update/rejected.json").read_text(encoding="utf-8")).values())[0]["count"] == 1
    print("OK hot update and rollback", flush=True)


def archive(stage, target, seven_zip=None, *, release=False):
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
        check(destination / "ArkHarness")
        check_update(destination / "ArkHarness")
    pending.replace(target)
    print(target, target.stat().st_size, sha256(target), flush=True)


def check_lite(out):
    """Exercise the shipped uv and the actual model archives before publication."""
    code = """
import json, sys, subprocess
from pathlib import Path
from tools.components import GROUPS, ROOT, SITE, extract, inventory
catalog = json.loads((ROOT / 'components.json').read_bytes())
assert not SITE.exists() and not any(row['installed'] for row in inventory(catalog))
for key in ("common", *GROUPS):
    item = catalog["groups"][key]
    extract(Path(sys.argv[1]) / f"ArkHarness-{key}-{item['sha256']}.zip", item, ROOT)
    if key == "common":
        subprocess.run([ROOT / "ArkHarness.exe", "--smoke"], check=True, timeout=180)
assert all(row['ready'] for row in inventory(catalog))
"""
    subprocess.run([out / "runtime/python.exe", "-B", "-X", "utf8", "-c", code, DIST], cwd=out, check=True)
    check(out)


def smoke():
    """Run the checks of --release on the ZIPs already in dist/."""
    stem = f"ArkHarness-v{version()}-windows-x64"
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD, ignore_cleanup_errors=True) as temp:
        for edition, folder in (("full", "解压 测试 zip"), ("lite", "lite 测试")):
            test = Path(temp) / folder
            with zipfile.ZipFile(DIST / f"{stem}-{edition}.zip") as bundle:
                bundle.extractall(test)
            if edition == "full":
                check(test / "ArkHarness")
                check_update(test / "ArkHarness")
            else:
                check_lite(test / "ArkHarness")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--launcher-only", action="store_true", help="Build ArkHarness.exe in the checkout using .venv"
    )
    parser.add_argument("--content", type=Path, help="Built content folder (default: build/content)")
    parser.add_argument("--seven-zip", type=Path, help="Also build a solid 7z using this 7z.exe or 7za.exe")
    parser.add_argument("--release", action="store_true",
                        help="Recheck each extracted package under a path with spaces and Chinese characters")
    parser.add_argument("--update", action="store_true",
                        help="Also create the hot update assets. Installations with another base ignore them.")
    parser.add_argument("--smoke", action="store_true", help="Only check the ZIPs in dist/, without building")
    parser.add_argument("--no-check", action="store_true", help="Package only, for a later --smoke")
    args = parser.parse_args()
    if args.smoke:
        smoke()
        return
    if args.launcher_only:
        build_launcher(ROOT)
        print(ROOT / "ArkHarness.exe")
        return
    DIST.mkdir(exist_ok=True)
    BUILD.mkdir(exist_ok=True)
    target = DIST / f"ArkHarness-v{version()}-windows-x64-full.zip"
    # The packages are complete by the time this is deleted, so a leftover process must not fail the build.
    with tempfile.TemporaryDirectory(dir=BUILD, ignore_cleanup_errors=True) as temp:
        stage = Path(temp) / "ArkHarness"
        assemble(stage, args.content or CONTENT)
        catalog = components(stage, version())
        manifest = write_manifest(stage, version())
        edition = stage / "runtime/edition"  # Under runtime, so a hot update keeps it.
        edition.write_text("full", encoding="ascii")
        if not args.no_check:
            check(stage)
        archive(stage, target, release=args.release)
        if args.update:
            patch(stage, manifest, catalog)
        if args.seven_zip:
            archive(stage, target.with_suffix(".7z"), args.seven_zip.resolve(), release=args.release)
        for group in catalog["groups"].values():
            for name in group["files"]:
                (stage / name).unlink()
        shutil.rmtree(stage / "runtime/Lib/site-packages")
        edition.write_text("lite", encoding="ascii")
        lite = DIST / f"ArkHarness-v{version()}-windows-x64-lite.zip"
        archive(stage, lite)
        if args.release:
            test = Path(temp) / "lite 测试"
            with zipfile.ZipFile(lite) as bundle:
                bundle.extractall(test)
            check_lite(test / "ArkHarness")


if __name__ == "__main__":
    main()
