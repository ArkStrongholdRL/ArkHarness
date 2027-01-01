"""Pinned files of AlphaArk v0.4.0, kept apart from the v0.3.2 assets."""
import sys

WEIGHT = "alpha-v040.onnx"
DIRECTORY = "models/alpha-ark-v040"
ENGINE = "sh_env.exe" if sys.platform == "win32" else "sh_env-macos-arm64"
ENGINES = ("sh_env.exe", "sh_env-macos-arm64")
# The prep end reads the upstream weights itself. Its placement file is upstream's, relabelled for V3_1_2.
ECON = "econ-v0.4.0"
PLACEMENT = "placement-v0.3.0-v3_1_2.genrs"
LAYERS = {False: "layer-table-solo-v0.4.0.json", True: "layer-table-coop-v0.4.0.json"}
BUFFS = {False: "enemy_buffs_single20.json", True: "enemy_buffs_multi_abyss.json"}
BOSS_RULES = "bossrules_mode_multi_abyss.json"
# The ModelScope commit of HarcoChen/ark-field, alpha-ark/v0.4.0/.
REVISION = "46921968f238075a6cfab003de72502300f55ae7"
DIGESTS = {
    WEIGHT: "7f8a75643d219850425a6257a7a0e19879d82466477b26b9a8d51b8ec0381070",
    ECON: "fff9ab4cd64867fc10311d0bebe95e0bcd771b8488c649d2595e3241e853af3f",
    ECON + ".json": "38fc2d6619bb91cce96203ab951a26ac0dee55e8ebf788a4f21ebe04c718064a",
    PLACEMENT: "d82c5da144612eedf18b031c8270412180764f8a0616032073ea6e4d99e1f00f",
    LAYERS[False]: "9e9f966c00b864904a034e309aeae354ea1d2319c762d2eebbfe169f7aaca17f",
    LAYERS[True]: "cdf89a7395c4b94a81dde5e4c9d543aff952c3bfc50193d8f436bc100aa7f596",
    BUFFS[False]: "c51b41b17d57e6c3e728f0c295415ac7ff3e433edf51f3ae5915b80d0199be1d",
    BUFFS[True]: "1897d365c0153378d2d52de1e44b91b3b8d1aeb56bd93e17c78a89239b22d8e3",
    BOSS_RULES: "aa3efd77aa50241612d501d3994e89df3c068286f497ab1032602968551c3ca6",
    "sh_env.exe": "38e0397e138832108ff763b76924c9d4ef807ec698fea7825a4696bb9cb1b613",
    "sh_env-macos-arm64": "a4f093ddfa7026f29d54a3013c9b15bc011ba143bd8d7030cf88e54d340c65c5",
}
