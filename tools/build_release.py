"""Build the source ZIP from a committed tree, without local settings."""

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
DIGIT_FILES = ("assets/resource/model/ocr/digits/keys.txt", "assets/resource/model/ocr/digits/rec.onnx")
FILES = [
    "pyproject.toml", "uv.lock", "package.json", "assets/interface.json", "LICENSE", "NOTICE", "licenses/*.txt", "README.md",
    "config_example.yaml", "packaging/Launcher.cs", "packaging/README.md", "packaging/smoke.py",
    "assets/public/hero.png", "assets/public/hero-compact.png", "assets/public/arkharness.ico", "docs/images/arkharness*.png", "docs/images/*.svg",
    "models/README.md", "models/strong/README.md", "models/lifted/README.md",
    "models/r4/README.md", "docs/README.md", "docs/images/hero.webp", "docs/images/arkharness-small.webp", "docs/images/multiplayer.webp",
    "harness/*.py", "harness/*.html", "bridge/*.mjs", "bridge/*.json", "assets/calib/*.json", "assets/calib/pc/*.json",
    "assets/data/stages-act3-hazard.json", "assets/resource/model/classify/shop_faces.onnx", *DIGIT_FILES,
    "assets/resource/default_pipeline.json", "assets/resource/pipeline/*.json", "assets/resource/image/*.png",
    "assets/resource_pc/pipeline/*.json", "assets/resource_pc/image/*.png", "assets/resource_pc_keys/pipeline/*.json",
    "tools/*.py", "tools/*.mjs", "tools/obs_hud.html",
    "tools/guide_rag/README.md", "tools/guide_rag/guide_index.json",
    "tools/guide_rag/guide_mcp.py", "tools/guide_rag/guide_rag.py",
]


def git(*args, env=None):
    return subprocess.check_output(["git", "-c", "core.autocrlf=false", *args], cwd=ROOT, env=env)


def working_tree():
    """Snapshot only release inputs without modifying the developer's Git index."""
    with tempfile.TemporaryDirectory() as temp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temp) / "index")}
        git("read-tree", "HEAD", env=env)
        git("add", "-A", "--", *FILES, "packaging/config.yaml", "assets/data/wave_tables.json", env=env)
        return git("write-tree", env=env).decode().strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--tag", help="Require a matching vX.Y.Z tag for this build")
    source.add_argument("--working-tree", action="store_true", help="Include local release inputs for a candidate build")
    args = parser.parse_args()
    commit = working_tree() if args.working_tree else git("rev-parse", "HEAD").decode().strip()
    git("diff", "--ignore-cr-at-eol", "--exit-code", commit, "--", "pyproject.toml", "uv.lock")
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
        waves = json.loads(git("show", f"{commit}:assets/data/wave_tables.json"))
        waves["source"].pop("engine", None)
        bundle.writestr(zipfile.ZipInfo("ArkHarness/assets/data/wave_tables.json", timestamp),
                        json.dumps(waves, ensure_ascii=False, separators=(",", ":")), zipfile.ZIP_DEFLATED)
        for path in ("harness/adapters/alpha_layout.py", "bridge/alpha_ark.mjs", "tools/export_alpha_ark.py",
                     "tools/install_alpha_ark.py", "harness/live.py", "assets/resource/pipeline/LIVE.json", "bridge/sidecar.mjs",
                     "assets/calib/board.json", "tools/obs_hud.html", "uv.lock", "tools/agent_bridge.py", "tools/agent_mcp.py",
                     "tools/adb_discovery.py", "harness/adapters/guides.py", "assets/resource/image/entry/start.png",
                     "tools/guide_rag/guide_index.json", "docs/images/modavd.svg", "assets/resource/pipeline/SHOP_FACES.json",
                     "assets/resource/model/classify/shop_faces.onnx", *DIGIT_FILES):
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
