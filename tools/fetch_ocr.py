"""Install the static recognizer and fetch the PP-OCRv6 detector and the digit recognizer into the ignored runtime cache."""

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

URL = "https://raw.githubusercontent.com/MaaXYZ/MaaCommonAssets/dabcd4681ac990dc4361de26416d986abd80e4aa/OCR/ppocr_v6/small/"
DIGITS = "digits/rec.onnx"
LOCK = json.loads(Path(__file__).with_name("recognition.json").read_text(encoding="utf-8"))
DIGITS_URL = f"https://modelscope.cn/models/HarcoChen/ark-field/resolve/{LOCK['ark_field']}/ocr/{DIGITS}"
DETECTOR_URL = f"https://raw.githubusercontent.com/MaaXYZ/MaaCommonAssets/{LOCK['detector']['revision']}/OCR/ppocr_v6/small/det.onnx"
ASSETS = Path(__file__).resolve().parents[1] / "assets"
TARGET = ASSETS / "resource/model/ocr"
STATIC_OCR = ASSETS / "static/ocr"
# Only upgrade files installed by the old downloader.
UPSTREAM = {
    "rec.onnx": "7dcf6298d77d2a6eb44c1ebeed990826ca895a9c68d955a3eace00763d052949",
    "keys.txt": "b5f2bfe2bdd9448429e3e82b51c789775d9b42f2403d082b00662eb77e401c5d",
}
# The same bytes ship in the Windows packages.
FILES = {
    "det.onnx": LOCK["detector"]["sha256"],
    "rec.onnx": "42b3b90a2717b731ebbfb17b42a8df6566c60759fdfbd5b30d6948be37a9544e",
    "keys.txt": "187cd956b33f1b6d81d81f727463cf1874fe934292edcbae7f20b504aedc4cc8",
    DIGITS: LOCK["files"]["ocr/" + DIGITS],
}


def download(url, attempts=5):
    # GitHub limits anonymous downloads per address, and CI runners share theirs. A token lifts that limit.
    token = os.environ.get("GITHUB_TOKEN") if url.startswith("https://raw.githubusercontent.com/") else None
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
    pending = {}
    for name, digest in FILES.items():
        path = TARGET / name
        if path.is_file():
            current = hashlib.sha256(path.read_bytes()).hexdigest()
            if current == digest:
                print(f"ok       {name}")
                continue
            if current != UPSTREAM.get(name) and current not in LOCK["superseded"]:
                sys.exit(f"{path} differs from the pinned model. Check its source before continuing.")
        if name == "det.onnx":
            data = download(DETECTOR_URL)
        elif name == DIGITS:
            data = download(DIGITS_URL)
        else:
            source = STATIC_OCR / name
            if not source.is_file():
                sys.exit(f"Missing {source}. Run git submodule update --init assets/static")
            data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            sys.exit(f"Checksum mismatch: {name}")
        pending[path] = data

    for path, data in pending.items():
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        print(f"installed {path.relative_to(TARGET)}  {len(data)}")


if __name__ == "__main__":
    main()
