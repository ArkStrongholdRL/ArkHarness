"""Local Solo20 checkpoints and their trained opening combinations, in commander preference order."""

SOLO20 = {
    "solo20-siracusa.onnx": ("叙拉古", "siracusaShip",
        ("band_gain", "band_bond", "band_bonus", "band_siracusa"),
        ("莫菲丝", "赤刃明霄陈")),
    "solo20-yan.onnx": ("炎", "yanShip",
        ("band_bonus", "band_gain", "band_mess", "band_jesica", "band_yan", "band_yan2", "band_limit", "band_closeout"),
        ("赤刃明霄陈", "莫菲丝")),
    "solo20-ursus.onnx": ("乌萨斯", "ursusShip",
        ("band_damaztic", "band_bonus", "band_jesica", "band_mess", "band_ursus", "band_random", "band_mech", "band_limit"),
        ("莫菲丝", "赤刃明霄陈")),
    "solo20-kjerag.onnx": ("谢拉格", "kjeragShip",
        ("band_bonus", "band_jesica", "band_damaztic", "band_kjerag", "band_limit", "band_kjerag2", "band_mess", "band_support", "band_gain", "band_pith"),
        ("莫菲丝", "赤刃明霄陈")),
    "solo20-victoria.onnx": ("维多利亚", "victoriaShip",
        ("band_damaztic", "band_bonus", "band_harold", "band_prepfin", "band_jesica", "band_mech", "band_weakness", "band_victoria"),
        ("莫菲丝", "赤刃明霄陈")),
    "solo20-sargon.onnx": ("萨尔贡", "sargonShip", ("band_sargon",), ("赤刃明霄陈", "莫菲丝")),
    "solo20-lethania.onnx": ("莱塔尼亚", "lethaniaShip",
        ("band_bonus", "band_jesica", "band_lethania", "band_mess", "band_random", "band_damaztic", "band_support"),
        ("莫菲丝", "赤刃明霄陈")),
}
