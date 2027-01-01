"""Stage deployment tiles in the player's board coordinates."""
from collections.abc import Iterator


def board_tiles(stage: dict, field: str) -> Iterator[tuple[tuple[int, int], str]]:
    """The deployable tiles. Device-blocked cells are neither deployed to nor read."""
    groups = stage["deployTiles"][field]
    for kind in ("melee", "rangedOnly"):
        for row, col in groups[kind]:
            if field == "normal":
                yield (row, col), kind
            elif 2 <= row <= 5:
                # Core's board_tile_of maps the player's four rows on the shared boss field.
                yield (row + 7, 20 - col if field == "bossRight" else col), kind
