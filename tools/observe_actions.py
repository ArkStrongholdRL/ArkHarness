"""Infer a person's actions from observe-mode logs, offline.

    python tools/observe_actions.py logs/observe/<session>          # every game in the session
    python tools/observe_actions.py logs/observe/<session>/game00

Reads each game's observations.jsonl and writes actions.jsonl beside it. Only the log is read (no
harness, catalog or model), so the inference can be rerun on old logs whenever it improves.

A read counts only once the holdings and funds are the same on two ticks in a row, so a one-tick
misread never becomes an action. Between two settled reads of the same round:
- the same id leaving one position and appearing at another is a move (deploy, withdraw, move);
- new pieces with funds spent are purchases, or a merge when pieces also left;
- pieces gone with funds gained are sales;
- the unsold shop cards changing with funds spent is a refresh; a higher shop level is a level-up.
Anything else is written as "unexplained" with the difference, never dropped. Each round also gets
its final lineup, the life lost in the battle that followed, and the notes the player was shown.
"""
import argparse
import json
from pathlib import Path


def snapshot(row):
    own = row["state"].get("self") or {}
    shop = own.get("shop") or {}
    slots = shop.get("slots")
    pieces = row["pieces"]
    held = {("hand", index): piece["id"] for index, piece in enumerate(pieces.get("hand") or []) if piece}
    held.update({("board", piece["row"], piece["col"]): piece["id"] for piece in pieces.get("board") or []})
    return {"round": row["round"], "t": row["t"], "funds": own.get("funds"), "lp": own.get("lp"),
            "level": shop.get("level"), "held": held, "shown": row.get("shown") or [],
            "dirs": {("board", p["row"], p["col"]): p.get("dir") for p in pieces.get("board") or []},
            "shop": [None if not slot or slot.get("sold") else slot.get("id") for slot in slots] if slots else None}


def settled(rows):
    """Preparation reads that held still for two ticks, without repeats."""
    reads = [snapshot(row) for row in rows if row.get("scene") == "preparation" and row.get("pieces")]
    out = []
    for this, after in zip(reads, reads[1:]):
        if (this["round"] == after["round"] and this["held"] == after["held"] and this["funds"] == after["funds"]
                and not (out and out[-1]["round"] == this["round"] and out[-1]["held"] == this["held"]
                         and out[-1]["funds"] == this["funds"] and out[-1]["level"] == this["level"]
                         and out[-1]["shop"] == this["shop"])):
            out.append(this)
    return out


def where(position):
    return {"area": position[0], **({"tile": list(position[1:])} if position[0] == "board" else {"slot": position[1]})}


MOVES = {("hand", "board"): "deploy", ("board", "hand"): "withdraw", ("board", "board"): "move", ("hand", "hand"): "arrange"}


def diff(before, after):
    gone = {pos: pid for pos, pid in before["held"].items() if after["held"].get(pos) != pid}
    new = {pos: pid for pos, pid in after["held"].items() if before["held"].get(pos) != pid}
    spent = (before["funds"] - after["funds"]) if None not in (before["funds"], after["funds"]) else None
    actions = []
    for pos, pid in sorted(new.items()):
        source = next((src for src, gid in sorted(gone.items()) if gid == pid), None)
        if source is None:
            continue
        action = {"action": MOVES[source[0], pos[0]], "id": pid, "from": where(source), "to": where(pos)}
        if pos[0] == "board":
            action["dir"] = after["dirs"].get(pos)
        actions.append(action)
        del gone[source], new[pos]
    if after["level"] is not None and before["level"] is not None and after["level"] > before["level"]:
        actions.append({"action": "levelUp", "level": after["level"], "spent": spent})
        spent = None
    gained, lost = sorted(new.values()), sorted(gone.values())
    if gained and lost and spent and spent > 0:
        actions.append({"action": "merge", "gained": gained, "lost": lost, "spent": spent})
    elif gained and not lost and spent and spent > 0:
        actions.extend({"action": "buy", "id": pid, **({"spent": spent} if len(gained) == 1 else {})} for pid in gained)
        if len(gained) > 1:
            actions[-1]["groupSpent"] = spent
    elif lost and not gained and spent is not None and spent < 0:
        actions.extend({"action": "sell", "id": pid, **({"earned": -spent} if len(lost) == 1 else {})} for pid in lost)
    elif gained or lost:
        actions.append({"action": "unexplained", "gained": gained, "lost": lost, "spent": spent})
    elif spent and spent > 0 and before["shop"] and after["shop"] and len(before["shop"]) == len(after["shop"]) \
            and sum(a is not None and b is not None and a != b for a, b in zip(before["shop"], after["shop"])) >= 2:
        actions.append({"action": "refresh", "spent": spent})
    elif spent:
        actions.append({"action": "unexplained", "gained": [], "lost": [], "spent": spent})
    return actions


def infer(rows):
    """Yield action rows and one result row per round."""
    reads = settled(rows)
    lp_at = {}
    for row in rows:
        own = (row.get("state") or {}).get("self") or {}
        if row.get("scene") == "preparation" and own.get("lp") is not None:
            lp_at.setdefault(row["round"], own["lp"])
    for before, after in zip(reads, reads[1:]):
        if before["round"] == after["round"]:
            for action in diff(before, after):
                yield {"type": "action", "round": after["round"], "t": after["t"], **action}
    for index, read in enumerate(reads):
        if index + 1 < len(reads) and reads[index + 1]["round"] == read["round"]:
            continue
        lp, following = lp_at.get(read["round"]), lp_at.get(read["round"] + 1) if read["round"] is not None else None
        yield {"type": "round", "round": read["round"], "t": read["t"],
               "hand": [pid for pos, pid in sorted(read["held"].items()) if pos[0] == "hand"],
               "board": [{"id": pid, **where(pos), "dir": read["dirs"].get(pos)}
                         for pos, pid in sorted(read["held"].items()) if pos[0] == "board"],
               "lp": lp, "loss": lp - following if None not in (lp, following) else None, "shown": read["shown"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("path", type=Path, help="an observe session directory or one of its gameNN directories")
    games = parser.parse_args().path
    for game in ([games] if (games / "observations.jsonl").is_file() else sorted(games.glob("game*"))):
        with open(game / "observations.jsonl", encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
        out = list(infer(rows))
        with open(game / "actions.jsonl", "w", encoding="utf-8") as f:
            f.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in out)
        counts = {}
        for row in out:
            counts[row.get("action", row["type"])] = counts.get(row.get("action", row["type"]), 0) + 1
        print(f"{game}: " + "  ".join(f"{key} {value}" for key, value in sorted(counts.items())))


if __name__ == "__main__":
    main()
