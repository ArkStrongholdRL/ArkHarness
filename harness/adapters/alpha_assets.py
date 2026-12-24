"""Pinned upstream inference inputs shared by setup, packaging and runtime."""
RELEASE = "v0.3.2"
ALPHA_WEIGHT = f"econ-{RELEASE}"
REVISION = "7fe74d65d6de1d714be5e34b2bdf54d84c04758b"
UPSTREAM = {
    "placement-v0.2.0.pt": "b5784964118a66db122afc436fba0849502b654c4b9832cf8330fe92deebf162",
    ALPHA_WEIGHT: "2e51dfd217980aad5158dc97c5221c68218aa0aa0d561cb1267a8db8915aa41c",
    ALPHA_WEIGHT + ".json": "b64b91aad4e715c2234b2abe6691124f7758ac757077980a92ee06dbd1fc7de6",
}


DIGESTS = {
    ALPHA_WEIGHT: UPSTREAM[ALPHA_WEIGHT],
    ALPHA_WEIGHT + ".json": UPSTREAM[ALPHA_WEIGHT + ".json"],
    "placement.onnx": "22876ee8148012ac36d79f60dc6f1078b8fb7e1fd3e3e63c2c7598b1012beb1b",
}


def alpha_source(root):
    bundled = root / "engines/alpha-ark"
    return bundled if bundled.is_dir() else root / ".local/alpha-ark"
