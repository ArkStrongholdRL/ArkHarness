"""Stage deployment tiles in the player's board coordinates."""
from collections.abc import Iterator


def board_tiles(stage: dict, field: str, *, include_changed: bool = False) -> Iterator[tuple[tuple[int, int], str]]:
    """Keep device-affected cells for observation only. They can overlap a deployable tile."""
    groups = stage["deployTiles"][field]
    kinds = groups if include_changed else ("melee", "rangedOnly")
    for kind in kinds:
        for row, col in groups[kind]:
            if field == "normal":
                yield (row, col), kind
            elif 2 <= row <= 5:
                # Core's board_tile_of maps the player's four rows on the shared boss field.
                yield (row + 7, 20 - col if field == "bossRight" else col), kind
