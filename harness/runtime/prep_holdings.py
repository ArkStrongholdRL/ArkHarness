"""Choose which holdings need a screen read at the start of regulation prep."""

from ..core.track import AREAS, TEMP, Track


def can_carry_roster(state, track, observation, board, previous, view, *, force):
    """A contiguous, settled preparation may inherit all unmodified areas."""
    match, own = observation["match"], observation["self"]
    rnd, shop = match["round"], own["shop"]
    return (not force and previous == rnd - 1 == state.holdings_round
            and state.stage_id == match.get("stageId") == board["stageId"]
            and board.get("deployField", "normal") == "normal"
            and bool(track.gd.band(state.band_id))
            and not (state.reconnecting or state.pending_action or state.layout_step or state.layout_before
                     or state.reward_input or state.pending_equipment_reward
                     or any(track.temp[TEMP:]))
            and view is not None and view["expanded"] and shop.get("rewardPhase") is False
            and not (shop.get("rewardOffer") or shop.get("rewardPending") or shop.get("levelPreview"))
            and type(own.get("deployCount")) is int and own["deployCount"] == track.deployed_chess_count())


def prep_read_details(track: Track, current_round: int, tracked_round: int | None,
                      deploy_count: int | None, *, force: bool = False) -> dict[str, str]:
    """Core already ran preparation effects. Only plan device calibration here."""
    if force or tracked_round not in (current_round - 1, current_round):
        return dict.fromkeys(AREAS, "requested or uncertain holdings" if force else "initial calibration")
    if tracked_round and (not track.session or track.session.view()["state"]["match"]["round"] != current_round):
        return dict.fromkeys(AREAS, "no current projection")
    reads = {}
    deployed = track.deployed_chess_count()
    if deploy_count != deployed:
        reads["board"] = "deployment count unreadable" if deploy_count is None else "deployment count changed"
        if tracked_round != current_round and type(deploy_count) is int and deploy_count < deployed:
            reads["hand"] = "a planned deployment may still be in hand"
    return reads
