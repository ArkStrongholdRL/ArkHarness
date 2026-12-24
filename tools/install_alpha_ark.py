"""Install the pinned upstream AlphaArk sources and CPU inference weights."""
import argparse
import ast
import hashlib
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.adapters.alpha_assets import ALPHA_WEIGHT, DIGESTS, RELEASE, REVISION, UPSTREAM

REPO = "Archettto/alpha-ark"
SOURCE = ROOT / ".local/alpha-ark"
WEIGHTS = ROOT / "models/alpha-ark"


def prepare_features():
    """Retain upstream NumPy features, token constraints and plan validation without the training imports."""
    folder = SOURCE / "training/train/gen"
    tree = ast.parse((folder / "online.py").read_text(encoding="utf8"))
    tree.body = [node for node in tree.body
                 if not (isinstance(node, ast.Import) and node.names[0].name == "torch")
                 and not (isinstance(node, ast.ImportFrom) and node.module == "model")
                 and getattr(node, "name", None) not in {"Batch", "load_gen", "range_tables"}]
    header = "# Derived from Archettto/alpha-ark online.py (GPL-3.0-or-later). Torch code removed.\n"
    (folder / "online_numpy.py").write_text(header + ast.unparse(tree) + "\n", encoding="utf8")


def install(engine):
    if not SOURCE.exists():
        SOURCE.parent.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=SOURCE.parent) as temp:
            checkout = Path(temp) / "src"
            subprocess.run(["git", "init", "-q", checkout], check=True)
            subprocess.run(["git", "-C", checkout, "fetch", "--depth=1",
                            f"https://github.com/{REPO}.git", REVISION], check=True)
            subprocess.run(["git", "-C", checkout, "checkout", "--detach", REVISION], check=True)
            checkout.rename(SOURCE)
    revision = subprocess.check_output(["git", "-C", SOURCE, "rev-parse", "HEAD"], text=True).strip()
    if revision != REVISION:
        raise SystemExit(f"Expected {REVISION} at {SOURCE}, found {revision}. Existing checkout preserved.")
    subprocess.run(["git", "-C", SOURCE, "diff", "--exit-code", REVISION], check=True)
    WEIGHTS.mkdir(parents=True, exist_ok=True)
    for name, digest in UPSTREAM.items():
        dest = WEIGHTS / name
        if dest.exists():
            if hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
                raise SystemExit(f"Unexpected digest for {dest}. Existing file preserved.")
            continue
        with TemporaryDirectory(dir=WEIGHTS) as temp:
            subprocess.run(["gh", "release", "download", RELEASE, "-R", REPO,
                            "--pattern", name, "--dir", temp], check=True)
            path = Path(temp) / name
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise SystemExit(f"Invalid digest for {name}")
            path.rename(dest)
    prepare_features()
    subprocess.run([sys.executable, "-B", "-X", "utf8", ROOT / "tools/export_alpha_ark.py",
                    SOURCE, WEIGHTS, engine], check=True)
    for name, digest in DIGESTS.items():
        if hashlib.sha256((WEIGHTS / name).read_bytes()).hexdigest() != digest:
            raise SystemExit(f"Unexpected export for {name}. Check the locked torch and engine versions.")
    print(f"AlphaArk {RELEASE} verified: {WEIGHTS / ALPHA_WEIGHT}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, default=ROOT.parent / "ArkHarness-engine/newsim-lifted")
    install(parser.parse_args().engine)
