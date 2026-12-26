"""Local Solo20 checkpoints and their trained opening combinations, in commander preference order."""

SOLO20 = {
    "solo20-siracusa.onnx": ("叙拉古", "siracusaShip",
        ("band_bonus", "band_bond", "band_siracusa", "band_gain"),
        ("莫菲丝", "赤刃明霄陈")),
    "solo20-yan.onnx": ("炎", "yanShip",
        ("band_bonus", "band_jesica", "band_yan", "band_gain", "band_yan2", "band_mess", "band_limit", "band_closeout"),
        ("赤刃明霄陈", "莫菲丝")),
    "solo20-ursus.onnx": ("乌萨斯", "ursusShip",
        ("band_bonus", "band_mech", "band_damaztic", "band_jesica", "band_random", "band_ursus", "band_mess", "band_limit"),
        ("莫菲丝", "赤刃明霄陈")),
    "solo20-kjerag.onnx": ("谢拉格", "kjeragShip",
        ("band_bonus", "band_kjerag", "band_damaztic", "band_kjerag2", "band_jesica", "band_pith", "band_mess", "band_support", "band_limit", "band_gain"),
        ("莫菲丝", "赤刃明霄陈")),
    "solo20-victoria.onnx": ("维多利亚", "victoriaShip",
        ("band_bonus", "band_harold", "band_jesica", "band_damaztic", "band_mech", "band_weakness", "band_victoria", "band_prepfin"),
        ("莫菲丝", "赤刃明霄陈")),
    "solo20-sargon.onnx": ("萨尔贡", "sargonShip", ("band_sargon",), ("赤刃明霄陈", "莫菲丝")),
    "solo20-lethania.onnx": ("莱塔尼亚", "lethaniaShip",
        ("band_bonus", "band_jesica", "band_lethania", "band_mess", "band_random", "band_damaztic", "band_support"),
        ("莫菲丝", "赤刃明霄陈")),
}
