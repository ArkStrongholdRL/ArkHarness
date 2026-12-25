# /// script
# requires-python = ">=3.12"
# dependencies = ["dpkt==1.9.8"]
# ///
"""Watch enemy effects on a local Android Emulator. Run: uv run --script tools/capture_difficulty.py

Start before entering a match. Ctrl+C stops and processes the last segment.
The emulator has only one capture slot. Do not run alongside another capture.
Raw segments briefly contain all emulator traffic. Only enemy effect summaries
are retained. --read accepts existing PCAPs in chronological order without ADB.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
import re
import struct
import subprocess
import time
from uuid import uuid4

import dpkt


ROOT = Path(__file__).resolve().parents[1]
HEADER = re.compile(rb"(?=(....\x00\x00\x01\x2e\x01))", re.DOTALL)
EFFECT = re.compile(rb"aceffect_enemy_\d+(?:_\d+)*")


def effects(data):
    # Preserve every occurrence, including repeated stacks and mixed effect lists.
    return [name.decode("ascii") for name in EFFECT.findall(data)]


class Reader:
    def __init__(self):
        self.tails = {}
        self.packets = self.messages = 0
        self.fragments = []

    def fragment(self, ts, data):
        # A capture can start mid-message. Keep the observed IDs separately
        # instead of assigning a partial list to an invented round.
        if ids := effects(data):
            stamp = datetime.fromtimestamp(ts).isoformat(timespec="milliseconds")
            self.fragments.append(dict(time=stamp, effects=ids))
            print(f"{stamp} 未定位回合的片段  {dict(Counter(ids))}", flush=True)

    def read(self, path):
        streams = defaultdict(list)
        with path.open("rb") as src:
            capture = dpkt.pcap.Reader(src)
            if capture.datalink() != dpkt.pcap.DLT_EN10MB:
                raise ValueError("Expected Ethernet PCAP from Android Emulator")
            for ts, raw in capture:
                try:
                    ip = dpkt.ethernet.Ethernet(raw).data
                except dpkt.UnpackError:
                    continue
                tcp = getattr(ip, "data", None)
                if not isinstance(tcp, dpkt.tcp.TCP) or tcp.sport != 6101:
                    continue
                key = ip.src, ip.dst, tcp.dport
                if tcp.flags & dpkt.tcp.TH_SYN:
                    self.tails.pop(key, None)
                if tcp.data:
                    self.packets += 1
                    streams[key].append((tcp.seq, ts, tcp.data))
        events = []
        for key, segments in streams.items():
            end, buf, last = self.tails.get(key, (None, b"", None))
            for seq, ts, data in sorted(segments):
                if end is None or seq > end:
                    self.fragment(last, buf)
                    buf, end = b"", seq
                if seq + len(data) <= end:
                    continue
                buf += data[end - seq:]
                last = ts
                end = seq + len(data)
                # Resynchronise on a complete frame after joining mid-stream or a gap.
                consumed = 0
                for match in HEADER.finditer(buf):
                    start = match.start()
                    if start < consumed:
                        continue
                    size = struct.unpack_from(">I", buf, start)[0] + 8
                    if not 11 <= size <= 65536 or start + size > len(buf):
                        continue
                    self.fragment(ts, buf[consumed:start])
                    frame = buf[start:start + size]
                    consumed = start + size
                    self.messages += 1
                    ids = effects(frame)
                    if ids:
                        events.append((ts, frame[10], ids))
                buf = buf[consumed:]
                if len(buf) > 131072:
                    self.fragment(ts, buf[:-65536])
                    buf = buf[-65536:]
            self.tails[key] = end, buf, last
        return sorted(events, key=lambda e: e[0])

    def finish(self):
        for _, buf, ts in self.tails.values():
            self.fragment(ts, buf)
        self.tails.clear()


def adb(*args):
    result = subprocess.run(["adb", *args], capture_output=True, text=True, timeout=15, check=True)
    output = result.stdout.strip()
    if output.startswith("KO:"):
        raise RuntimeError(output)
    return output


def emulator(serial):
    devices = re.findall(r"^(emulator-\d+)\s+device\b", adb("devices"), re.M)
    if not serial and len(devices) == 1:
        serial = devices[0]
    if serial not in devices:
        raise RuntimeError(f"Select one local emulator with --serial. Available: {devices}")
    return serial


def record(args):
    serial = emulator(args.serial)
    console = ("-s", serial, "emu")
    avd = Path(adb(*console, "avd", "path").splitlines()[0]).resolve(strict=True)
    directory = avd / "console_out"
    if directory.resolve().parent != avd:
        raise RuntimeError("Unexpected emulator output directory")
    deadline = time.monotonic() + args.duration
    while (remaining := deadline - time.monotonic()) > 0:
        name = f"ark-difficulty-{uuid4().hex}.pcap"
        path = directory / name
        interrupted = False
        try:
            reply = adb(*console, "network", "capture", "start", name)
            if not reply.startswith("OK"):
                raise RuntimeError(reply)
            try:
                print(f"{serial} 录制中，Ctrl+C 结束  {name}", flush=True)
                time.sleep(min(args.interval, remaining))
            except KeyboardInterrupt:
                interrupted = True
            finally:
                adb(*console, "network", "capture", "stop")
            if not path.is_file() or path.is_symlink():
                raise RuntimeError(f"Expected capture at {path}, got {reply}")
            if path.stat().st_size > 24:
                yield path
            else:
                print("本段没有网络数据", flush=True)
        finally:
            if path.is_file() and not path.is_symlink() and path.resolve().parent == directory:
                path.unlink()
        if interrupted:
            break


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--read", type=Path, nargs="+", help="离线解析已有 PCAP，按时间顺序传入")
    source.add_argument("--serial", help="ADB 模拟器序列号，单个设备自动选择")
    parser.add_argument("--interval", type=int, default=60, help="每段秒数，默认 60")
    parser.add_argument("--duration", type=int, default=1800, help="录制秒数上限，默认 1800")
    args = parser.parse_args()
    if min(args.interval, args.duration) <= 0:
        parser.error("interval and duration must be positive")
    reader = Reader()
    folder = ROOT / "logs/difficulty" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True)
    output = folder / "effects.json"
    print(output, flush=True)
    rows = []
    source = args.read or record(args)
    def save():
        stats = dict(serverPackets=reader.packets, messages302=reader.messages)
        tmp = output.with_suffix(".tmp")
        result = dict(stats=stats, snapshots=rows, fragments=reader.fragments)
        tmp.write_text(json.dumps(result, indent=2), encoding="utf8")
        tmp.replace(output)

    try:
        for path in source:
            for ts, hint, ids in reader.read(path):
                stamp = datetime.fromtimestamp(ts).isoformat(timespec="milliseconds")
                if rows and rows[-1]["roundHint"] == hint and Counter(rows[-1]["effects"]) == Counter(ids):
                    rows[-1]["lastSeen"] = stamp
                    rows[-1]["reports"] += 1
                else:
                    rows.append(dict(roundHint=hint, effects=ids, firstSeen=stamp, lastSeen=stamp, reports=1))
                    print(f"{stamp} 推测 R{hint}  {dict(Counter(ids))}", flush=True)
            save()
    finally:
        if not args.read:
            source.close()
        reader.finish()
        save()
    if not rows and not reader.fragments:
        print("未捕获敌方增益 ID，不能据此判断增益为零。")


if __name__ == "__main__":
    main()
