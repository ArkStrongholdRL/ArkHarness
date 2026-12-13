"""Build the source ZIP from a committed tree, without local settings."""

import argparse
import hashlib
import subprocess
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
FILES = [
    "pyproject.toml", "uv.lock", "package.json", "interface.json", "LICENSE", "README.md",
    "config_example.yaml", "packaging/Launcher.cs", "packaging/README.md", "packaging/smoke.py",
    "public/hero.png", "public/*.svg", "models/README.md", "models/strong/README.md", "models/lifted/README.md",
    "models/r4/README.md", "guide/README.md", "public/multiplayer.png",
    "harness/*.py", "harness/*.html", "bridge/*.mjs", "bridge/*.json", "calib/*.json",
    "data/stages-act3-hazard.json", "data/wave_tables.json",
    "resource/default_pipeline.json", "resource/pipeline/*.json", "resource/image/*.png",
    "tools/*.py", "tools/*.mjs", "tools/obs_hud.html",
    "tools/guide_rag/README.md", "tools/guide_rag/guide_index.json",
    "tools/guide_rag/guide_mcp.py", "tools/guide_rag/guide_rag.py",
]


def git(*args):
    return subprocess.check_output(["git", "-c", "core.autocrlf=false", *args], cwd=ROOT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", help="Require a matching vX.Y.Z tag for this build")
    args = parser.parse_args()
    commit = git("rev-parse", "HEAD").decode().strip()
    git("diff", "--exit-code", commit, "--", "pyproject.toml", "uv.lock")
    subprocess.run(["uv", "lock", "--check"], cwd=ROOT, check=True)
    project = tomllib.loads(git("show", f"{commit}:pyproject.toml").decode())["project"]
    tag = "v" + project["version"]
    if args.tag and args.tag != tag:
        parser.error(f"tag {args.tag} does not match pyproject.toml ({tag})")

    DIST.mkdir(exist_ok=True)
    target = DIST / f"ArkHarness-{tag}-source.zip"
    pending = target.with_suffix(".zip.tmp")
    git("archive", "--format=zip", "--prefix=ArkHarness/", f"--output={pending}", commit, "--", *FILES)
    with zipfile.ZipFile(pending, "a") as bundle:
        timestamp = bundle.getinfo("ArkHarness/pyproject.toml").date_time
        config = zipfile.ZipInfo("ArkHarness/config.yaml", timestamp)
        bundle.writestr(config, git("show", f"{commit}:packaging/config.yaml"))
        for path in ("harness/live.py", "resource/pipeline/LIVE.json", "bridge/sidecar.mjs",
                     "calib/board.json", "tools/obs_hud.html", "uv.lock"):
            bundle.getinfo("ArkHarness/" + path)
        if broken := bundle.testzip():
            raise SystemExit(f"ZIP checksum failed for {broken}")
    pending.replace(target)
    with target.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    target.with_suffix(".zip.sha256").write_text(f"{digest}  {target.name}\n", encoding="ascii", newline="\n")
    print(f"{commit} -> {target}\nSHA256 {digest}")


if __name__ == "__main__":
    main()
