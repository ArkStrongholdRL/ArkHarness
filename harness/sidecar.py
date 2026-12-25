"""Optional independent check of single-player trades against newsim."""

import json
import subprocess
import sys
import threading
from queue import Empty, Queue

from .catalog import load
from .config import ROOT


class TradeSimulator:
    """One lazy worker per live session. On failure the ledger uses the normal screen read."""

    def __init__(self, engine):
        self.engine = engine
        self.process = None
        self.responses = Queue()
        self.lock = threading.Lock()
        self.seq = 0

    def _read(self, stream):
        with stream:
            try:
                for line in stream:
                    self.responses.put(line)
            finally:
                self.responses.put(None)

    def project(self, state, trade, counters):
        with self.lock:
            if self.engine is None:
                return None
            try:
                if self.process is None:
                    command = ["node", str(ROOT / "bridge/sidecar.mjs"), str(self.engine),
                               "--version", load().raw["config"]["version"]["id"]]
                    self.process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE,
                                                    stdout=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
                    threading.Thread(target=self._read, args=(self.process.stdout,), daemon=True).start()
                self.seq += 1
                request = dict(id=self.seq, op="projectTrade", state=state, trade=trade, refreshCounters=counters)
                self.process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
                line = self.responses.get(timeout=5)
                if not line:
                    raise OSError("trade simulator exited")
                result = json.loads(line)
                if not isinstance(result, dict) or result.get("id") != self.seq:
                    raise ValueError("unexpected trade simulator response")
                return result if result.get("ok") else None
            except (OSError, ValueError, Empty) as error:
                self.close()
                reason = "timeout" if isinstance(error, Empty) else str(error)
                print(f"单人交易模拟不可用，改用画面校准（{reason}）", file=sys.stderr, flush=True)
                return None

    def close(self):
        self.engine = None
        if self.process is not None:
            self.process.kill()
            self.process.wait()
            self.process.stdin.close()
            self.process = None
