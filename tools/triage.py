"""Inspect one local problem report. Never execute or extract paths supplied by the zip."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def replay(bundle, names, member, log, rnd):
    manifest = log.with_name("frames.jsonl")
    with manifest.open("w", encoding="utf-8") as stream:
        for line in log.read_text(encoding="utf-8-sig").splitlines():
            row = json.loads(line)
            key = row.get("frameId", "")
            if row.get("decision") != "screen read" or not re.fullmatch("[0-9a-f]{32}", key):
                continue
            if rnd is not None and row.get("round") != rnd:
                continue
            name = f"prep-{key}.png"
            src = member.rsplit("/", 1)[0] + "/" + name
            if src not in names:
                continue
            log.with_name(name).write_bytes(bundle.read(src))
            fields = {k: row[k] for k in ("lp", "funds") if row.get(k) is not None}
            if row.get("lpCarried"):
                fields.pop("lp", None)
            state = {"match": {"round": row["round"]}, "self": fields}
            print(json.dumps(dict(profile="prep", image=name, expect={"state": state})), file=stream)
    if not manifest.stat().st_size:
        print("No paired preparation frame. Skipping vision.", file=sys.stderr)
        return 0
    return subprocess.run([sys.executable, "-m", "tools.replay_vision", manifest, "--compare", "--roster"],
                          cwd=ROOT, stdout=sys.stderr, check=False).returncode


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["inspect"])
    p.add_argument("zip", type=Path)
    p.add_argument("--game", type=int, default=-1, help="1-based log index, default last")
    p.add_argument("--core", type=Path, default=ROOT.parent / "ArkGuardRL-Core")
    p.add_argument("--core-python", default=sys.executable)
    p.add_argument("--data", type=Path, default=ROOT / "assets/static")
    p.add_argument("--round", type=int)
    p.add_argument("--battles", type=int, default=8)
    p.add_argument("--vision", action="store_true")
    p.add_argument("--truth", type=Path)
    p.add_argument("--export-start", type=Path)
    args = p.parse_args()
    with zipfile.ZipFile(args.zip) as bundle, TemporaryDirectory() as tmp:
        names = set(bundle.namelist())
        if len(names) != len(bundle.infolist()):
            p.error("duplicate ZIP member")
        if sum(member.file_size for member in bundle.infolist()) > 256 * 1024**2:
            p.error("uncompressed report exceeds 256 MiB")
        logs = sorted(n for n in names if re.fullmatch(r"logs/live/[^/]+/game\d+/decisions\.jsonl", n))
        if not logs or not (args.game == -1 or 1 <= args.game <= len(logs)):
            p.error(f"found {len(logs)} game logs")
        member = logs[args.game-1 if args.game > 0 else -1]
        print(member, file=sys.stderr)
        log = Path(tmp) / "decisions.jsonl"
        log.write_bytes(bundle.read(member))
        vision = replay(bundle, names, member, log, args.round) if args.vision else 0
        core = args.core.resolve()
        env = os.environ.copy()
        if any((core / "src/arkguardrl_core").glob("_act3.*")):
            env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(core / "src"), env.get("PYTHONPATH"))))
        cmd = [args.core_python, core / "tools/stronghold_bench.py", args.data.resolve(), log,
               "--battles", str(args.battles)]
        if args.round is not None:
            cmd.extend(["--round", str(args.round)])
        if args.export_start:
            cmd.extend(["--export-start", args.export_start.resolve()])
        if args.truth:
            cmd.extend(["--truth", args.truth.resolve()])
        return subprocess.run(cmd, env=env, check=False).returncode or vision
