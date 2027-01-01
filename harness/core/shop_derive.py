"""Shop prices the screen can leave unread, derived from the mode's price table and the match's own level history.

Mirrors the engine: upgradePrice starts at upgradeBase(1), drops by one at each round start after the first
(player/round.js startRound) and resets to upgradeBase(level) when the shop is upgraded (player/economy.js levelUp);
refreshPrice is the economy's refreshPrice, or 0 while a free refresh is held (player/views.js privateView). Band and
command discounts (bandCommandEffects.js onGain, the upgrade discount) are not derived.
"""

from typing import TYPE_CHECKING

from ..catalog import GameData

if TYPE_CHECKING:
    from .checkpoint import GameState

DEFAULT_MAX_SHOP_LEVEL = 6  # gamedata.js DEFAULTS.maxShopLevel
DEFAULT_REFRESH_PRICE = 1  # gamedata.js DEFAULTS.refreshPrice


def upgrade_price(gd: GameData, level: int | None, level_round: int | None, round_no: int | None) -> int | None:
    """Upgrade price at `round_no` of a shop at `level`, reached in `level_round`.

    None when any input is unknown, or the mode has no price table. 0 at the maximum level (the engine view's value).
    """
    return _upgrade_price(gd.mode, level, level_round, round_no)


def _upgrade_price(mode: dict, level: int | None, level_round: int | None, round_no: int | None) -> int | None:
    maximum = mode.get("maxShopLevel", DEFAULT_MAX_SHOP_LEVEL)
    if type(level) is not int or type(maximum) is not int or not 1 <= level <= maximum:
        return None
    if level == maximum:
        return 0
    if type(level_round) is not int or type(round_no) is not int or not 1 <= level_round <= round_no:
        return None
    table = mode.get("upgradePrices")
    if not isinstance(table, list) or not 1 <= level <= len(table):
        return None
    base = table[level - 1]
    if type(base) is not int or base < 0:
        return None
    return max(0, base - (round_no - level_round))


def known_level_round(state: "GameState | None", level: int | None) -> int | None:
    """Only carry pricing history attributable to the displayed tier."""
    if level == 1:
        return 1
    if state is None or level is None:
        return None
    if level == state.shop_level:
        return state.shop_level_round
    if state.shop_level_uncertain and state.shop_level and level == state.shop_level + 1:
        return state.pending_upgrade_round
    return None


def known_upgrade_price(mode: dict, state: "GameState | None", level: int | None,
                        round_no: int | None) -> int | None:
    """Use the acquisition round of the displayed level, including a pending level-up."""
    price = _upgrade_price(mode, level, known_level_round(state, level), round_no)
    # A command can reduce the price after three Sargon gains at this level.
    if price and (state is None or state.command_price_unknown
                  or state.band_id in {None, "band_random", "band_sargon"}):
        return None
    return price


def refresh_price(gd: GameData, free_refreshes: int = 0) -> int:
    """The refresh price: 0 while a free refresh is held, else the economy's price."""
    if free_refreshes > 0:
        return 0
    economy = (gd.raw.get("config") or {}).get("economy") or {}
    price = economy.get("refreshPrice", DEFAULT_REFRESH_PRICE)
    return price if isinstance(price, int) and not isinstance(price, bool) and price >= 0 else DEFAULT_REFRESH_PRICE
