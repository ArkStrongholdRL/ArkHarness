"""Download the board, hand and equipment models from pinned ModelScope commits. Files already in place are kept.

field_infer.py and field_geom.json belong to this repository and are not downloaded.
To switch models, change the commit and the digests together. The digests are in SHA256SUMS of the model repository.
"""

import hashlib
import sys
import time
from pathlib import Path
from urllib.request import urlopen

URL = "https://modelscope.cn/models/HarcoChen/ark-field/resolve/"
TARGET = Path(__file__).resolve().parents[1] / "integrations/field-recognition"
# Board and hand v5. The vocabulary must come from the same commit as the weights.
BOARD = "a79f4f6df718b90d8235f09213fb4475f5526d8b"
# equip9 with the golden model.
EQUIPMENT = "96fd67d3824d16eabc7381fe70f767b2c5c4c837"
FILES = {
    "field_model.onnx": (BOARD, "e619078c321b161999e6011f264ca863df702f40f5debd6b3f99316682ae917b"),
    "field_meta.json": (BOARD, "cc97609d8e49a2b0a6eb3c9e0547cee00da5f5ce562f604d2b158aa6ca26b83c"),
    "equip_infer.py": (EQUIPMENT, "360cc846816a0af010690b760d7de16cb3d8cdf0b2c6b9559ae15edb550b34f4"),
    "item_model.onnx": (EQUIPMENT, "f324913be2e6c3d3d542e6c71633ace085cdee0d9cf0ce1ff03826714356df9c"),
    "item_meta.json": (EQUIPMENT, "26b1f23fe87df90b0eb6e112c426319f3cae8d0f94e118355a73669b0b4f94d5"),
    "item_gold.onnx": (EQUIPMENT, "af8161e7a878ad05eb43b106013c83118099c434e7edb34a4dba90ce22d25a91"),
}


def download(url, attempts=3):
    for attempt in range(1, attempts + 1):
        try:
            with urlopen(url, timeout=60) as response:
                return response.read()
        except OSError as error:
            if attempt == attempts:
                sys.exit(f"Download failed: {url}: {error}")
            time.sleep(5 * attempt)


def main():
    TARGET.mkdir(parents=True, exist_ok=True)
    for name, (commit, digest) in FILES.items():
        path = TARGET / name
        if path.is_file():
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                # Never replace a model someone put there on purpose.
                sys.exit(f"{path} differs from the pinned model. Remove it to download again.")
            print(f"ok       {name}")
            continue
        data = download(f"{URL}{commit}/{name}")
        if hashlib.sha256(data).hexdigest() != digest:
            sys.exit(f"Checksum mismatch: {URL}{commit}/{name}")
        pending = path.with_name(path.name + ".tmp")
        pending.write_bytes(data)
        pending.replace(path)
        print(f"fetched  {name}  {len(data)}")


if __name__ == "__main__":
    main()
