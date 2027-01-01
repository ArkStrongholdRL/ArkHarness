"""Install the Siracusa V23 economy network from its pinned upstream commit."""
import hashlib
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fetch_field_models import download
from install_alpha_ark import install_graph

from harness.adapters.siracusa.assets import DIGESTS, DIRECTORY, REVISION


def install():
    install_graph()
    dest = ROOT / DIRECTORY
    dest.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest) as temp:
        for name, digest in DIGESTS.items():
            path = dest / name
            if path.exists():
                if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                    raise SystemExit(f"Unexpected local file, preserved: {path}")
                continue
            data = download(f"https://raw.githubusercontent.com/JayziLi/siracusa-ai/{REVISION}/model/{name}")
            if hashlib.sha256(data).hexdigest() != digest:
                raise SystemExit(f"Invalid download for {name}")
            (Path(temp) / name).write_bytes(data)
        for path in Path(temp).iterdir():
            path.replace(dest / path.name)
    print(f"JayziLi/siracusa-ai V23 (CC BY-NC 4.0) verified: {dest}")


if __name__ == "__main__":
    install()
