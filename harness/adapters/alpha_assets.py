"""Pinned upstream inference inputs shared by setup, packaging and runtime."""
from ..paths import assets

RELEASE = "v0.3.2"
ALPHA_WEIGHT = f"econ-{RELEASE}"
ALPHA_MULTI = "alpha-multi.zip"
MULTI_PATH = f"models/adapter/{ALPHA_MULTI}"
MULTI_SHA256 = "42f7fae50f1253305689c295d2b2287660ab0b8c1e8bdeec5194dc8477cfa8f1"
REVISION = "7fe74d65d6de1d714be5e34b2bdf54d84c04758b"
PLACEMENT = "placement-v0.2.0.genrs"
DIGESTS = {
    PLACEMENT: "f97cef538b69e0e194a7924ef482cf2c3ec282c14700ec036704024c09bfa82a",
    ALPHA_WEIGHT: "2e51dfd217980aad5158dc97c5221c68218aa0aa0d561cb1267a8db8915aa41c",
    ALPHA_WEIGHT + ".json": "b64b91aad4e715c2234b2abe6691124f7758ac757077980a92ee06dbd1fc7de6",
}

# Download separately until Core exposes the v0.4.0 policy inputs and prep finalization.
V040_DIGESTS = {
    "econ-v0.4.0": "fff9ab4cd64867fc10311d0bebe95e0bcd771b8488c649d2595e3241e853af3f",
    "econ-v0.4.0.json": "38fc2d6619bb91cce96203ab951a26ac0dee55e8ebf788a4f21ebe04c718064a",
    "placement-v0.3.0.genrs": "b3a5b983090815574388e5d53534c6b194c93095cae14b90e76d66c655e1fca6",
    "layer-table-solo-v0.4.0.json": "9e9f966c00b864904a034e309aeae354ea1d2319c762d2eebbfe169f7aaca17f",
    "layer-table-coop-v0.4.0.json": "cdf89a7395c4b94a81dde5e4c9d543aff952c3bfc50193d8f436bc100aa7f596",
}

# The generated and upstream files read at run time, by Core except for the squad's skills and modules in diy_pool.json.
SOURCE_FILES = ("LICENSE", "NOTICE.md", "training/econ/versions/v3_1_2", "data/pool/diy_pool.json",
                "engine/tables_v3_1_2.json", "engine/diy_v3_1_2_all.json",
                "data/simdata_v3_1_2_diy_p1.json")


def alpha_source(root):
    bundled = root / "engines/alpha-ark"
    return bundled if bundled.is_dir() else assets(root) / "static/alpha-ark"
