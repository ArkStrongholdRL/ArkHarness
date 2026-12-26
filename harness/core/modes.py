"""Supported solo levels and multiplayer labels."""

SOLO_MODES = {f"mode_single_{level}": level for level in range(1, 21)}

MODE_BY_LABEL = {
    "标准模拟": "mode_multi_funny",
    "险境模拟": "mode_multi_normal",
    "绝境模拟": "mode_multi_hard",
    "终极模拟": "mode_multi_abyss",
}

MULTI_MODES = frozenset(MODE_BY_LABEL.values())
