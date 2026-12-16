"""Pinned upstream inference inputs shared by setup, packaging and runtime."""
ALPHA_WEIGHT = "econ-v0.3.0"
REVISION = "393a6cae23bc9e83455260c50568ac8325348459"
UPSTREAM = {
    "placement-v0.1.0.pt": "137889334e32c96b2c5f6e82a3cedc6b6600778ccf8b012e2b3cdd3ab75a93e3",
    "placement-scorer-v0.1.0.pt": "554dba3c8ffb33b0ad1f213b6f7b8313c8a0bdd89970c0b4758463195257364a",
    ALPHA_WEIGHT: "ada427681431824c859ba67b968232b29745b1d8f49114aec7ba2be34098b131",
    ALPHA_WEIGHT + ".json": "b64b91aad4e715c2234b2abe6691124f7758ac757077980a92ee06dbd1fc7de6",
}


DIGESTS = {
    ALPHA_WEIGHT: UPSTREAM[ALPHA_WEIGHT],
    ALPHA_WEIGHT + ".json": UPSTREAM[ALPHA_WEIGHT + ".json"],
    "placement.onnx": "64c7bd518eecbbf6b7daca24fe73371f8eea1c87bbb85e454443c0415bbdff61",
    "scorer.onnx": "b1d909bf976b12d7bd31765ad46097e35778e9d2510d5cb2f205a117e49f2723",
}


def alpha_source(root):
    bundled = root / "engines/alpha-ark"
    return bundled if bundled.is_dir() else root / ".local/alpha-ark"
