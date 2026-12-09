"""Replay an occupancy checkpoint against labeled boards and simulated stale ledgers."""

import argparse
import json
from collections import defaultdict
from pathlib import Path

import torch

from tools.train_board_occupancy import load_tiles, tensors


def plan_reads(probabilities, ledger, low, high, *, changed=()):
    return set(changed) | {
        tile for tile, score in probabilities.items()
        if low < score < high or (score >= high) != (tile in ledger)
    }


def replay_frame(probabilities, actual, low, high):
    tiles = set(probabilities)
    empty = tiles - actual
    scenarios = {"stable": [actual],
                 "missing": [actual - {tile} for tile in actual],
                 "extra": [actual | {tile} for tile in empty],
                 "moved": [(actual - {source}) | {destination} for source in actual for destination in empty]}
    results = {}
    for scenario, ledgers in scenarios.items():
        counts = {"cases": len(ledgers), "point_reads": 0, "reference_reads": 0, "reads_with_fallback": 0,
                  "count_fallbacks": 0, "missed_after_count_check": 0}
        for ledger in ledgers:
            reads = plan_reads(probabilities, ledger, low, high)
            # Simulate a perfect point read and an independently visible deployment count.
            reconciled = (ledger - reads) | (actual & reads)
            reference = len(ledger | actual)
            counts["point_reads"] += len(reads)
            counts["reference_reads"] += reference
            counts["reads_with_fallback"] += len(reads)
            if len(reconciled) != len(actual):
                counts["count_fallbacks"] += 1
                counts["reads_with_fallback"] += reference
            elif reconciled != actual:
                counts["missed_after_count_check"] += 1
        results[scenario] = counts
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--empty", type=float, default=0.1)
    parser.add_argument("--occupied", type=float, default=0.9)
    args = parser.parse_args()
    if not 0 <= args.empty < args.occupied <= 1:
        parser.error("Expected 0 <= empty < occupied <= 1")

    torch.set_num_threads(4)
    splits, stages = load_tiles(args.manifest)
    model = torch.jit.load(str(args.model)).eval()
    frames = defaultdict(list)
    for row in splits["test"]:
        frames[row[2]].append(row)
    aggregate = defaultdict(lambda: defaultdict(int))
    per_frame = {}
    with torch.inference_mode():
        for name, rows in frames.items():
            images, _ = tensors(rows)
            scores = model(images).sigmoid().tolist()
            probabilities = {row[3]: p for row, p in zip(rows, scores, strict=True)}
            actual = {row[3] for row in rows if row[1]}
            results = replay_frame(probabilities, actual, args.empty, args.occupied)
            per_frame[name] = {
                "tiles": len(rows), "placed": len(actual), "scenarios": results,
                "stable_read_tiles": sorted(plan_reads(probabilities, actual, args.empty, args.occupied)),
            }
            for scenario, counts in results.items():
                for key, value in counts.items():
                    aggregate[scenario][key] += value
    report = {
        "test_maps": sorted(stages["test"]), "thresholds": [args.empty, args.occupied],
        "scenarios": aggregate, "frames": per_frame,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(aggregate, indent=2))


if __name__ == "__main__":
    main()
