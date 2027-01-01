"""Download the board, hand and equipment models from pinned ModelScope commits. Files already in place are kept,
except the versions this script installed earlier.

field_infer.py ships with the repository. Harness supplies geometry from the stage catalog and camera calibrations.
To switch models, change the commit and the digests together, and move the old digests to SUPERSEDED. The digests are in SHA256SUMS of the model repository.
"""

import hashlib
import sys
import time
from pathlib import Path
from urllib.request import urlopen

URL = "https://modelscope.cn/models/HarcoChen/ark-field/resolve/"
TARGET = Path(__file__).resolve().parents[1] / "integrations/field-recognition"
# Board and hand v12, with summons and substitute operators. The vocabulary must come from the same commit as the weights.
BOARD = "9979fb9d028a93f3b14b301e4f1ca9f2fbf1903a"
# Golden operators on the board and in hand.
GOLD = "7e00602e28dd19d02aaf8900b7a001d5aa98786a"
# equip11 with the golden model.
EQUIPMENT = "9d4d15ed503bc5cc8e0c577675665e3e37d56707"
FILES = {
    "field_model.onnx": (BOARD, "81986f5b5ad37336827ff411c36e6bee6c15732fbbd71b0c402e5a6ccab73962"),
    "field_meta.json": (BOARD, "08e1fb2b3bbeafe1ff32fa19b3e06063ad503ba530cfb582aab6db9d91b1985f"),
    "field_gold.onnx": (GOLD, "52fb17709dea7aa134816923e3af48af67649a498685f843462e7c2a0d7553d1"),
    "equip_infer.py": (EQUIPMENT, "360cc846816a0af010690b760d7de16cb3d8cdf0b2c6b9559ae15edb550b34f4"),
    "item_model.onnx": (EQUIPMENT, "9d1673f2db0cc171f7e9e4ae4d848631ec489a1c4a68e261ab49350bd0c2fae0"),
    "item_meta.json": (EQUIPMENT, "26b1f23fe87df90b0eb6e112c426319f3cae8d0f94e118355a73669b0b4f94d5"),
    "item_gold.onnx": (EQUIPMENT, "6c2b0ca108e0934f63fcfb93ce07745703f9133be1e1862a817c0d7ffd6a4315"),
}
# Digests this script installed before. They are upgraded in place, unlike a model someone put there.
SUPERSEDED = {
    "e619078c321b161999e6011f264ca863df702f40f5debd6b3f99316682ae917b",  # field_model.onnx v5
    "cc97609d8e49a2b0a6eb3c9e0547cee00da5f5ce562f604d2b158aa6ca26b83c",  # field_meta.json v5
    "9fef1421bf3057cfa6ea1dd49b4e236597a9b6e1e6563c7a075273d4dd622f43",  # field_model.onnx v10
    "7e8817871855a6fbe22205fe9cfb9626a357d8c13578f46390662d25075c0223",  # field_model.onnx v11
    "f324913be2e6c3d3d542e6c71633ace085cdee0d9cf0ce1ff03826714356df9c",  # item_model.onnx equip9
    "af8161e7a878ad05eb43b106013c83118099c434e7edb34a4dba90ce22d25a91",  # item_gold.onnx equip9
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
    missing = []
    for name, (_, digest) in FILES.items():
        path = TARGET / name
        found = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        if found == digest:
            print(f"ok       {name}")
        elif found is None or found in SUPERSEDED:
            missing.append(name)
        else:
            # Never replace a model someone put there on purpose.
            sys.exit(f"{path} differs from the pinned model. Remove it to download again.")
    # Everything arrives before anything is replaced, so a failed download never leaves weights with another vocabulary.
    pending = []
    for name in missing:
        commit, digest = FILES[name]
        data = download(f"{URL}{commit}/{name}")
        if hashlib.sha256(data).hexdigest() != digest:
            sys.exit(f"Checksum mismatch: {URL}{commit}/{name}")
        path = TARGET / (name + ".tmp")
        path.write_bytes(data)
        pending.append(path)
    for path in pending:
        path.replace(path.with_suffix(""))
        print(f"fetched  {path.stem}")


if __name__ == "__main__":
    main()
