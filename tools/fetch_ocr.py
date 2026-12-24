"""Download the PP-OCRv6 small model from a pinned MaaCommonAssets commit. Files already in place are kept."""

import hashlib
import os
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

URL = "https://raw.githubusercontent.com/MaaXYZ/MaaCommonAssets/dabcd4681ac990dc4361de26416d986abd80e4aa/OCR/ppocr_v6/small/"
TARGET = Path(__file__).resolve().parents[1] / "assets/resource/model/ocr"
# The same bytes ship in the Windows packages.
FILES = {
    "det.onnx": "66c0f34caaf432553710fd9973a7134d8cf924db7109310c3d2562dcc39b209d",
    "rec.onnx": "7dcf6298d77d2a6eb44c1ebeed990826ca895a9c68d955a3eace00763d052949",
    "keys.txt": "b5f2bfe2bdd9448429e3e82b51c789775d9b42f2403d082b00662eb77e401c5d",
}


def download(url, attempts=5):
    # GitHub limits anonymous downloads per address, and CI runners share theirs. A token lifts that limit.
    token = os.environ.get("GITHUB_TOKEN")
    request = Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    for attempt in range(1, attempts + 1):
        try:
            with urlopen(request, timeout=60) as response:
                return response.read()
        except OSError as error:
            if attempt == attempts:
                sys.exit(f"Download failed: {url}: {error}")
            time.sleep(5 * 2**attempt)


def main():
    TARGET.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        path = TARGET / name
        if path.is_file():
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                # Never replace a model someone put there on purpose.
                sys.exit(f"{path} differs from the pinned model. Remove it to download again.")
            print(f"ok       {name}")
            continue
        data = download(URL + name)
        if hashlib.sha256(data).hexdigest() != digest:
            sys.exit(f"Checksum mismatch: {URL + name}")
        pending = path.with_suffix(".tmp")
        pending.write_bytes(data)
        pending.replace(path)
        print(f"fetched  {name}  {len(data)}")


if __name__ == "__main__":
    main()
