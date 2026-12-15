"""Stream a bounded excerpt from a MaaTrace 0.2.1 session without loading its images."""
import argparse
from collections import deque
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--run", help="Exact run_id, e.g. run-1")
    parser.add_argument("--node", help="Substring in a node name or task entry")
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--end", type=int)
    parser.add_argument("--tail", type=int, default=30)
    parser.add_argument("--raw", action="store_true", help="Include full records, including start events")
    args = parser.parse_args()
    if args.tail < 1:
        parser.error("--tail must be positive")
    path = args.path / "events.jsonl" if args.path.is_dir() else args.path
    rows = deque(maxlen=args.tail)
    with path.open(encoding="utf-8-sig") as stream:
        for line_no, line in enumerate(stream, 1):
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                parser.error(f"{path}:{line_no}: {exc}")
            seq, kind = event["seq"], event["type"]
            if seq < args.start or (args.end is not None and seq > args.end):
                continue
            if args.run and event.get("run_id") != args.run:
                continue
            data = event.get("data") or {}
            native, flow = data.get("native_details") or {}, data.get("flow") or {}
            name = flow.get("executed_node_name") or native.get("name") or native.get("entry") or native.get("action") or ""
            if args.node and args.node not in name:
                continue
            if args.raw:
                rows.append(line.rstrip())
            elif kind.endswith(".finished") or kind.startswith("trace."):
                rows.append(" ".join(str(v) for v in (
                    seq, event.get("timestamp"), event.get("run_id") or "-", kind, name,
                    data.get("native_status"), data.get("outcome"), flow.get("reason"),
                    flow.get("provenance"), event.get("span_id")) if v))
    if not rows:
        parser.exit(1, "No matching events. Check the session and filters, or use --raw.\n")
    print(*rows, sep="\n")


if __name__ == "__main__":
    main()
