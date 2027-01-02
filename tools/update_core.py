"""Pin the latest stable ArkGuardRL-Core release before preparing a Harness release."""

import argparse
import json
import re
import subprocess
import tomllib
from pathlib import Path

REPO = "ArkStrongholdRL/ArkGuardRL-Core"
PROJECT = Path("pyproject.toml")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    release = json.loads(subprocess.check_output(["gh", "api", f"repos/{REPO}/releases/latest"]))
    tag = release["tag_name"]
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag) or release["prerelease"] or release["draft"]:
        raise SystemExit(f"Expected a stable Core release, got {tag}")
    version = tag[1:]
    assets = {asset["name"]: asset["digest"] for asset in release["assets"]}
    project = PROJECT.read_text(encoding="utf-8")
    pins = re.findall(r"arkguardrl-core==([0-9.]+);", project)
    if len(pins) != 2 or len(set(pins)) != 1 or tuple(map(int, pins[0].split("."))) > tuple(map(int, version.split("."))):
        raise SystemExit(f"Cannot update Core pins {pins} to {tag}")
    project = project.replace(f"arkguardrl-core=={pins[0]};", f"arkguardrl-core=={version};")
    expected = {}
    for source in tomllib.loads(project)["tool"]["uv"]["sources"]["arkguardrl-core"]:
        old = source["url"]
        if old.endswith("-win_amd64.whl"):
            platforms = ("win_amd64",)
        elif "-macosx_" in old:
            platforms = ("macosx_11_0_arm64", "macosx_11_0_universal2")
        else:
            raise SystemExit(f"Unknown Core platform in {old}")
        for platform in platforms:
            name = f"arkguardrl_core-{version}-cp310-abi3-{platform}.whl"
            if name in assets:
                break
        else:
            raise SystemExit(f"Missing Core wheel for {platforms} in {tag}")
        url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
        expected[url] = assets[name]
        project = project.replace(old, url)

    if args.check:
        if project != PROJECT.read_text(encoding="utf-8"):
            raise SystemExit(f"Stale Core pins. Run python tools/update_core.py to update to {tag}.")
    else:
        PROJECT.write_text(project, encoding="utf-8")
        subprocess.run(["uv", "lock"], check=True)
    lock = tomllib.loads(Path("uv.lock").read_text(encoding="utf-8"))
    actual = {wheel["url"]: wheel["hash"] for package in lock["package"]
              if package["name"] == "arkguardrl-core" for wheel in package["wheels"]}
    if len(expected) != 2 or actual != expected:
        raise SystemExit(f"Locked Core wheels do not match GitHub release {tag}")
    print(f"Core {pins[0]} -> {version}")


if __name__ == "__main__":
    main()
