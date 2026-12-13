"""Bond availability shared by rule planning and local policy observations.

Ported from server/match/match/infra.js and server/match/gamedata.js.
"""

from ..catalog import GameData

NAT_PLAN = {"assign": "order", "order": ["ursusShip", "lethaniaShip"], "bonus": 0, "sec": 0, "phiCount": 0, "phiLayers": 0}


class BondPool:
    def __init__(self, gd: GameData, order=tuple(NAT_PLAN["order"])):
        self.gd = gd
        self.order = list(order)
        raw = gd.raw.get("chess", {})
        self.visible = [i for i in sorted(raw) if raw[i].get("visible") and not raw[i].get("isGolden")
                        and not raw[i].get("isDiy") and not raw[i].get("isHidden") and isinstance(raw[i].get("tier"), int)]

    def _excluded(self, rec, off: set) -> bool:
        bonds = rec.get("bonds") if isinstance(rec.get("bonds"), list) else []
        if not self.gd.regulation_bond_draw:
            return bool(bonds) and all(b in off for b in bonds)
        core = [b for b in bonds if (self.gd.bond(b) or {}).get("isCore")]
        rel = core or bonds
        return bool(rel) and all(b in off for b in rel)

    def playable(self, bond_id: str, disabled: list) -> bool:
        gd = self.gd
        if bond_id in gd.mode_inactive_bonds:
            return False
        off = set(disabled) | gd.mode_inactive_bonds
        in_pool = any(bond_id in (gd.chess(i).get("bonds") or []) and not self._excluded(gd.chess(i), off) for i in self.visible)
        if not in_pool:
            return False
        return not (gd.regulation_bond_draw and (gd.bond(bond_id) or {}).get("isCore") and bond_id in disabled)
