"""Offline problem report triage. Inputs are data only, never extract or run archive paths."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
LOG = re.compile(r"logs/live/([^/]+)/game(\d+)/decisions\.jsonl")
FRAME = re.compile(r"[a-f0-9]{32}")
LIMIT = 256 * 1024 * 1024


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def write_lines(path, rows):
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            print(json.dumps(row, ensure_ascii=False), file=stream)


def records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines()]


def run(args, folder, label, *, core=None):
    env = os.environ.copy()
    if core and any((core / "src/arkguardrl_core").glob("_act3.*")):
        env["PYTHONPATH"] = str(core / "src")
    with (folder / f"{label}.log").open("wb") as log:
        process = subprocess.run(args, cwd=core or ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                 timeout=300, check=False)
    return process.returncode


def private_candidate(image, target, label, testset):
    """Keep the reviewed ROI only. Local private testset import is explicit."""
    from PIL import Image
    box = label.get("keep", [0, 410, 1280, 720])
    if (len(box) != 4 or not all(type(x) is int for x in box)
            or not (0 <= box[0] < box[2] <= 1280 and 0 <= box[1] < box[3] <= 720)
            or (box[2]-box[0]) * (box[3]-box[1]) > 1280*360):
        raise ValueError("keep requires a reviewed ROI no larger than half a frame")
    with Image.open(image) as src:
        if src.size != (1280, 720):
            return
        masked = Image.new("RGB", src.size)
        masked.paste(src.crop(tuple(box)), tuple(box[:2]))
        masked.save(target)
    if testset and "keep" in label and label.get("approved") is True:
        testset.mkdir(parents=True, exist_ok=True)
        dest = testset / target.name
        if not dest.exists():
            with dest.open("xb") as stream:
                stream.write(target.read_bytes())
        elif dest.read_bytes() != target.read_bytes():
            raise ValueError("conflicting private testset frame")


def vision(bundle, member, rows, folder, labels, testset):
    manifest, refs, verdict = [], [], {}
    for row in rows:
        key = row.get("frameId")
        if row.get("decision") != "screen read" or not isinstance(key, str) or not FRAME.fullmatch(key):
            continue
        r = row["round"]
        name = member.rsplit("/", 1)[0] + "/prep-" + key + ".png"
        if name not in bundle.namelist():
            verdict[r] = "missing"
            continue
        target = folder / f"prep-{key}.png"
        target.write_bytes(bundle.read(name))
        expected = {k: row.get(k) for k in ("round", "lp", "funds")}
        verified = labels.get(key)
        if verified is not None:
            if not isinstance(verified, dict) or not all(type(verified.get(k)) is int for k in expected):
                raise ValueError("review requires numeric round, LP and funds")
            if any(verified[k] != expected[k] for k in expected):
                verdict[r] = "mismatch"
            expected = verified
        fields = {k: expected[k] for k in ("lp", "funds") if expected.get(k) is not None}
        manifest.append(dict(profile="prep", image=target.name,
                             expect=dict(state=dict(match=dict(round=expected["round"]), self=fields))))
        refs.append((r, target, verified))
    if not manifest and "screenshot.png" in bundle.namelist():
        # The last stop frame is not evidence for a particular round.
        (folder / "stop.png").write_bytes(bundle.read("screenshot.png"))
        manifest.append(dict(image="stop.png"))
    if not manifest:
        return verdict
    write_lines(folder / "frames.jsonl", manifest)
    report = folder / "vision.json"
    code = run([sys.executable, "-m", "tools.replay_vision", folder / "frames.jsonl", "--report", report,
                "--compare", "--roster"], folder, "vision")
    if code not in (0, 1) or not report.exists():
        return {r: "error" for r, *_ in refs}
    results = json.loads(report.read_bytes())["cases"]
    if len(results) != len(manifest):
        raise ValueError("incomplete vision replay")
    for (r, path, verified), record in zip(refs, results):
        if record["errors"] or verdict.get(r) == "mismatch":
            verdict[r] = "mismatch"
            private_candidate(path, folder / ("review-" + path.name), verified or {}, testset)
        elif not verified and verdict.get(r) in (None, "pass"):
            verdict[r] = "unverified"
        else:
            verdict.setdefault(r, "pass")
    return verdict


def append_new(path, entries, key):
    """One local writer. Never replace an existing reference measurement or prefix."""
    path.parent.mkdir(parents=True, exist_ok=True)
    known = {key(x): x for x in records(path)} if path.exists() else {}
    fresh = []
    for item in entries:
        index = key(item)
        if index not in known:
            fresh.append(item)
            known[index] = item
        elif known[index] != item:
            raise ValueError(f"conflicting record {index}")
    if fresh:
        with path.open("a", encoding="utf-8") as stream:
            for item in fresh:
                print(json.dumps(item, ensure_ascii=False, allow_nan=False), file=stream)


def diagnose(args, bundle, member, folder, review):
    log = folder / "decisions.jsonl"
    log.write_bytes(bundle.read(member))
    rows = records(log)
    verified = vision(bundle, member, rows, folder, review.get("frames", {}), args.testset)
    core = args.core.resolve()

    def invoke(tool, label, *params):
        return run([args.core_python, core / "tools" / (tool + ".py"), args.data, folder / label, *params],
                   folder, label, core=core)

    extra = []
    if "truth" in review:
        save(folder / "truth.json", review["truth"])
        extra = ["--truth", folder / "truth.json"]
    code = invoke("stronghold_bench", "audit", "extract", log, *extra)
    if code not in (0, 2) or not (folder / "audit/rejects.jsonl").exists():
        raise RuntimeError("Core audit failed, see audit.log")
    rejected = records(folder / "audit/rejects.jsonl")
    cases = records(folder / "audit/cases.jsonl")
    if not cases and not rejected:
        raise ValueError("empty match")
    parity = {}
    if cases:
        code = invoke("stronghold_bench", "combat", "run", folder / "audit/cases.jsonl", "--split", "all")
        if code not in (0, 1):
            raise RuntimeError("Core replay failed, see combat.log")
        parity = {c["round"]: c for c in records(folder / "combat/results.jsonl") if c["kind"] == "B"}
    stages, eligible = [], set()
    for record in sorted([c for c in cases if c["kind"] == "A"] + rejected, key=lambda x: x.get("round", 0)):
        r = record.get("round")
        issues = record.get("issues", [])
        seen = verified.get(r, "missing")
        match = parity.get(r, {})
        measured = review.get("truth", {}).get("rounds", {}).get(str(r), {})
        needs_next = "loss" in match.get("truth", {}) and "loss" not in measured
        route = next((i["route"] for i in issues if i["route"] in ("vision", "execution", "ledger")), None)
        if seen == "mismatch" or route == "vision":
            route = "vision"
        elif not route and issues:
            route = issues[0]["route"]
        elif not route and (seen != "pass" or needs_next and verified.get(r+1) != "pass"):
            route = "review"
        elif not route and match.get("status") != "pass":
            route = "realfix" if match.get("status") == "alert" else "missing-truth"
        elif not route and not ({"loss", "cleared", "leaks", "leaked"} & match["truth"].keys()):
            route = "missing-truth"
        elif not route:
            route = "strategy" if record["failed"] else "control"
            eligible.add(r)
        stages.append(dict(round=r, game=record.get("game"), vision=seen, frames=[
                               e["frameId"] for e in rows if e.get("round") == r and e.get("frameId")],
                           nextLpVision=verified.get(r+1, "missing") if needs_next else None,
                           ledger="blocked" if issues else "pass", issues=issues,
                           parity=match.get("status", "missing"), deviations=match.get("flags", []),
                           wave=record.get("wave"), route=route))
    targets = {s["round"] for s in stages if s["route"] == "strategy"}
    selected = [c for c in cases if c["round"] in eligible and
                (c["round"] in targets or c["kind"] == "C" and any(t-c["round"] in (1, 2) for t in targets))]
    if selected:
        pending = folder / "selected.jsonl"
        write_lines(pending, selected)
        restarts = []
        if any(c["split"] == "train" for c in selected):
            code = invoke("restart_pool", "restart", "--cases", pending)
            if code not in (0, 2) or not (folder / "restart/pool.jsonl").exists():
                raise RuntimeError("restart validation failed, see restart.log")
            if (folder / "restart/rejected.jsonl").stat().st_size or code == 2:
                raise RuntimeError("unusable restart, see restart/rejected.jsonl")
            restarts = records(folder / "restart/pool.jsonl")
        pending.rename(folder / "stronghold.jsonl")
        if args.library:
            append_new(args.library / "cases.jsonl", selected, lambda c: c["id"])
            append_new(args.library / "pool.jsonl", restarts, lambda x: (x["task"], x["signature"]))
    return stages


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--core", required=True, type=Path, help="trusted Core source checkout")
    parser.add_argument("--data", type=Path, required=True, help="Core training bundle")
    parser.add_argument("--core-python", type=Path, default=Path(sys.executable))
    parser.add_argument("--review", type=Path, help="local JSON labels indexed by archive member name")
    parser.add_argument("--library", type=Path, help="append accepted cases and training restarts here")
    parser.add_argument("--testset", nargs=3, metavar=("CONTROLLER", "RESOURCE", "SCENE"),
                        help="also copy explicitly approved masked mismatches into the local private submodule")
    args = parser.parse_args()
    args.data, args.core_python, args.out = args.data.resolve(), args.core_python.resolve(), args.out.resolve()
    labels = json.loads(args.review.read_bytes()) if args.review else {}
    if args.testset:
        base = ROOT / "test/ArkHarnessTestset"
        if not (base / ".git").exists() or not all(re.fullmatch(r"[\w-]+", s) for s in args.testset):
            parser.error("initialize the private testset and use plain directory names")
        args.testset = base.joinpath(*args.testset).resolve()
        if not args.testset.is_relative_to(base.resolve()):
            parser.error("invalid testset destination")
    args.out.mkdir(parents=True)
    report = []
    with zipfile.ZipFile(args.zip) as bundle:
        names = bundle.namelist()
        if len(names) != len(set(names)) or sum(i.file_size for i in bundle.infolist()) > LIMIT:
            parser.error("duplicate zip paths or report over 256 MiB uncompressed")
        logs = sorted(n for n in names if LOG.fullmatch(n))
        if not logs:
            parser.error("no per-game decision logs found")
        for index, member in enumerate(logs, 1):
            folder = args.out / f"match-{index:03d}"
            folder.mkdir()
            try:
                stages = diagnose(args, bundle, member, folder, labels.get(member, {}))
            except (OSError, ValueError, RuntimeError, KeyError, AttributeError, TypeError, subprocess.TimeoutExpired) as e:
                stages = [dict(route="error", reason=str(e))]
            report.append(dict(member=member, folder=folder.name, rounds=stages))
    save(args.out / "triage.json", report)
    print(json.dumps(report, ensure_ascii=False))
    return int(any(s["route"] not in ("strategy", "control") for game in report for s in game["rounds"]))
