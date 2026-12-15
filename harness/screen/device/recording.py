"""Record the emulator's screen into a local MP4."""

import logging
import subprocess
from pathlib import Path
from uuid import uuid4


LOG = logging.getLogger(__name__)


def start_clip(path: Path):
    """Expose only completion of this clip to consumers."""
    from ...config import settings

    device = settings("device")
    return ScreenRecording(device.adb, device.address, path).finish


class ScreenRecording:
    def __init__(self, adb: Path, address: str, path: Path):
        self.path = path
        self.remote = f"/data/local/tmp/arkharness-boss-{uuid4().hex}.mp4"
        self.command = [str(adb), "-s", address]
        launch = (f"nohup screenrecord --size 1280x720 --bit-rate 4M {self.remote} "
                  "</dev/null >/dev/null 2>&1 & echo $!")
        self.pid = self._adb("shell", launch).strip()
        if not self.pid.isascii() or not self.pid.isdecimal():
            raise RuntimeError(f"ADB did not return a screen recorder PID for {self.remote}")

    def _adb(self, *args: str, timeout: int = 5) -> str:
        result = subprocess.run([*self.command, *args], capture_output=True, text=True,
                                timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or f"ADB {args[0]} failed for {self.remote}")
        return result.stdout

    def finish(self) -> None:
        # Match the clip path before signalling a PID that may have been reused.
        stop = (
            f"running() {{ tr '\\000' '\\n' </proc/{self.pid}/cmdline | grep -Fxq {self.remote}; }}; "
            f"if running 2>/dev/null; then kill -2 {self.pid} 2>/dev/null; fi; "
            "for i in 1 2 3 4 5 6 7 8 9 10; do "
            "if ! running 2>/dev/null; then exit 0; fi; sleep 0.2; done; exit 1"
        )
        self._adb("shell", stop)
        partial = self.path.with_suffix(".mp4.part")
        try:
            self._adb("pull", self.remote, str(partial), timeout=30)
            with partial.open("rb") as clip:
                if clip.read(8)[4:] != b"ftyp":
                    raise RuntimeError(f"The screen recorder did not produce an MP4 at {self.remote}")
            partial.replace(self.path)
        finally:
            partial.unlink(missing_ok=True)
        try:
            self._adb("shell", "rm", "-f", self.remote)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            LOG.warning("Saved %s; could not remove device copy %s", self.path, self.remote, exc_info=True)
