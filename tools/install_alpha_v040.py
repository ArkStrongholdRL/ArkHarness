"""Install AlphaArk v0.4.0 from a pinned ModelScope commit, next to v0.3.2. Needs no token."""
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fetch_field_models import download
from harness.adapters.alpha_ark_v040.assets import DIGESTS, DIRECTORY, ENGINE, ENGINES, REVISION

URL = f"https://modelscope.cn/models/HarcoChen/ark-field/resolve/{REVISION}/alpha-ark/v0.4.0/"


def install(root=ROOT, engines=(ENGINE,)):
    target = root / DIRECTORY
    target.mkdir(parents=True, exist_ok=True)
    for name, digest in DIGESTS.items():
        if name in ENGINES and name not in engines:
            continue
        path = target / name
        if not path.is_file():
            data = download(URL + name)
            if hashlib.sha256(data).hexdigest() != digest:
                raise SystemExit(f"Invalid digest for {name}")
            pending = path.with_name(name + ".tmp")
            pending.write_bytes(data)
            pending.chmod(0o755 if name in ENGINES else 0o644)
            pending.replace(path)
        elif hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise SystemExit(f"Unexpected digest for {path}. Existing file preserved.")
    print(f"AlphaArk v0.4.0 verified: {target}")


if __name__ == "__main__":
    install()
