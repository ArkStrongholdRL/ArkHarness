"""Steady the field model's per-tile reads by pooling recent frames of the same unchanged board."""
from collections import defaultdict
from time import monotonic

WINDOW = 4
MAX_AGE = 12.0
BUFFERS = 4
# One read's naming. These travel together, so a fused row never mixes two units.
IDENTITY_KEYS = ("operator", "summon", "summon_id", "owner_missing", "substitute", "candidates",
                 "confidence", "top", "tier", "gold", "tier_confidence", "templateIdentity")


def label(row):
    """Vote with the verified name when available, retaining the unmodified model top-k."""
    if row.get("templateIdentity"):
        return row["operator"]
    top = row.get("top")
    return top[0][0] if top else None


def occupancy_score(row):
    empty = row.get("p_empty")
    if empty is None:
        return None
    return 1 - empty if row.get("occupied", True) else empty


def contradicts(old, new, params):
    """Two confident reads of one tile that cannot both be true mean the board changed between frames."""
    occupancy, identity, direction = (params.get(key, 0.8) for key in ("occupancy", "identity", "direction"))
    for tile, row in new.items():
        before = old.get(tile)
        if before is None:
            continue
        first, second = occupancy_score(before), occupancy_score(row)
        if (first is not None and second is not None and first >= occupancy and second >= occupancy
                and before.get("occupied", True) != row.get("occupied", True)):
            return True
        if not (before.get("occupied", True) and row.get("occupied", True)):
            continue
        if (before.get("confidence", 0) >= identity and row.get("confidence", 0) >= identity
                and label(before) != label(row)):
            return True
        if (before.get("dir_confidence") or 0) >= direction and (row.get("dir_confidence") or 0) >= direction \
                and before.get("dir") != row.get("dir"):
            return True
    return False


def settle(rows, name, score):
    """Vote by summed confidence among labels seen twice, else take the single most confident read."""
    votes, members = defaultdict(float), defaultdict(list)
    for row in rows:
        value = name(row)
        if value is not None:
            votes[value] += score(row)
            members[value].append(row)
    if not members:
        return None
    repeated = [value for value, group in members.items() if len(group) > 1]
    winner = (max(repeated, key=votes.get) if repeated
              else max(members, key=lambda value: score(members[value][0])))
    return max(members[winner], key=score)


def merge(rows, params):
    """Fuse one tile's reads, oldest first; the last entry is the current frame."""
    current = rows[-1]
    if len(rows) == 1:
        return current
    fused = dict(current)
    used = 1
    occupancy = params.get("occupancy", 0.8)
    score = occupancy_score(current)
    if score is None or score < occupancy:
        mean = sum(row["p_empty"] for row in rows if row.get("p_empty") is not None) / len(rows)
        fused.update(p_empty=round(mean, 4), occupied=mean < 0.5)
        used = len(rows)
        if not fused["occupied"]:
            return {key: fused[key] for key in ("row", "col", "occupied", "p_empty", "fusedFrames") if key in fused}
    occupied = [row for row in rows if row.get("occupied", True) and "confidence" in row]
    if not fused["occupied"] or not occupied:
        return fused
    identity = params.get("identity", 0.8)
    if (current.get("confidence") or 0) < identity or not any(
            current.get(key) for key in ("operator", "summon", "substitute")):
        best = settle(occupied, label, lambda row: row["confidence"])
        if best is not None and best is not current:
            for key in IDENTITY_KEYS:
                fused.pop(key, None)
            fused.update({key: best[key] for key in IDENTITY_KEYS if key in best})
            used = max(used, len(occupied))
    direction = params.get("direction", 0.8)
    if (current.get("dir_confidence") or 0) < direction:
        best = settle(occupied, lambda row: row.get("dir"), lambda row: row.get("dir_confidence") or 0)
        if best is not None and best is not current:
            if used == 1:
                fused["fusedDirectionOnly"] = True
            fused.update(dir=best["dir"], dir_confidence=best["dir_confidence"])
            used = max(used, len(occupied))
    if used > 1:
        fused["fusedFrames"] = used
    return fused


class FieldFusion:
    """Rolling per-view buffers of raw rows. A confident contradiction or age clears the stale frames."""

    def __init__(self, clock=monotonic):
        self.clock = clock
        self.buffers = {}

    def fuse(self, key, rows, params):
        now = self.clock()
        current = {(row["row"], row["col"]): row for row in rows}
        frames = [(at, frame) for at, frame in self.buffers.pop(key, []) if now - at <= MAX_AGE]
        if frames and contradicts(frames[-1][1], current, params):
            frames = []
        frames = (frames + [(now, current)])[-WINDOW:]
        self.buffers[key] = frames
        while len(self.buffers) > BUFFERS:
            self.buffers.pop(next(iter(self.buffers)))
        history = [frame for _, frame in frames]
        return [merge([frame[tile] for frame in history[:-1] if tile in frame] + [row], params)
                for row in rows for tile in [(row["row"], row["col"])]]
