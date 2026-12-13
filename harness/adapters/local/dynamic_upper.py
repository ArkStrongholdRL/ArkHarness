"""Dynamic upper observations and live equipment target translation."""

import numpy as np


def encode_dynamic(sidecar, encoder, spec, state, ctx, *, selected_uid=None, plan_ready=False):
    result = sidecar.request(
        "dynamicEncode", state, contract=spec,
        context={"kind": ctx.kind, "actions": ctx.actions, "freezes": ctx.freezes, "lp0": ctx.lp0,
                 "newUids": sorted(ctx.new_uids), "soldBases": sorted(ctx.sold_bases),
                 "selectedUid": selected_uid, "planReady": plan_ready},
    )
    owned = encoder.owned(state["self"])
    if result["ownedUids"] != [p["uid"] if p else None for p in owned]:
        raise ValueError("Dynamic encoder owned UID order differs from the live executor")
    obs = np.asarray(result["obs"], dtype=np.float32)
    training = np.asarray(result["mask"], dtype=np.uint8)
    base = spec["dynamicUpper"]["baseActions"]
    if obs.shape != (spec["dim"],) or training.shape != (spec["actions"],):
        raise ValueError("Dynamic observation or action mask differs from the checkpoint dimensions")
    # Fixed-plan inference has no lineup/switch commands. Fuzou is passive.
    # Never reinterpret an unexpected active command as an equipment target.
    if training[base:].any():
        unexpected = (np.flatnonzero(training[base:]) + base).tolist()
        raise ValueError(f"Unexpected legal actions in the fixed-plan encoder: {unexpected}")

    mask = training.copy()
    act = spec["act"]
    if ctx.kind == "prep":
        for action in np.flatnonzero(mask[act["UPPER_EQUIP"]:act["UPPER_TARGET"]]):
            i = int(action)
            item = encoder.gd.item(owned[i]["id"]) or {}
            mask[act["UPPER_EQUIP"] + i] = bool(
                encoder.targets(owned, i, state, encoder.target_rows(owned, item))
            )
    elif ctx.kind == "target":
        source = next((i for i, item in enumerate(owned) if item and item["uid"] == selected_uid), None)
        targets = mask[act["UPPER_TARGET"]:base]
        legal = list(np.flatnonzero(targets))
        targets.fill(0)
        if source is not None:
            targets[encoder.targets(owned, source, state, legal)] = 1
    return obs, mask, training, result["policyPlan"]
