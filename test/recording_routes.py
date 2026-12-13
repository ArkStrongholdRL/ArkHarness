"""Exercise the recorder subscriber without a running emulator."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from harness.core.events import Events
from harness.plugins.recording import BossClips
from harness.plugins import attach
from types import SimpleNamespace


def main():
    with TemporaryDirectory() as root:
        folder = Path(root)
        events = Events()
        save_clip = Mock()
        start = Mock(return_value=save_clip)
        recorder = BossClips(folder, start)
        events.subscribe(recorder, "phase", "boss_timing", "match_result")
        events.emit("phase", 1, 3, phase="battle", acting=True, observed=True, leader=False)
        events.emit("phase", 1, 15, phase="battle", acting=False, observed=True, leader=True)
        events.emit("phase", 1, 15, phase="battle")
        events.emit("boss_timing", 1, 15, phase="start")
        events.emit("phase", 1, 15, phase="battle", acting=True, observed=True, leader=True)
        events.emit("boss_timing", 1, 15, phase="end")
        events.emit("phase", 1, 15, phase="settlement", battleEnded=True)
        events.emit("phase", 2, 16, phase="battle", acting=True, observed=True, leader=True)
        events.close()
        if start.call_count != 2 or save_clip.call_count != 2:
            raise ValueError((start.call_args_list, save_clip.call_args_list))
        for game, rnd in [(1, 15), (2, 16)]:
            path = folder / f"game{game:02d}" / "recordings.jsonl"
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            if [(r["round"], r["status"]) for r in rows] != [(rnd, "started"), (rnd, "saved")]:
                raise ValueError(rows)

        events = Events()
        with patch("harness.plugins.settings", return_value=SimpleNamespace(enabled=False)):
            attach(events, folder, False)
        if events.subscriptions:
            raise ValueError("Disabled extensions loaded")
        with patch("harness.plugins.settings", side_effect=lambda section: SimpleNamespace(enabled=section == "recording")):
            attach(events, folder, False)
        if events.wants("decision") or not events.wants("boss_timing"):
            raise ValueError("Recording depends on HUD")
        events.close()
    print("Boss-only recording, duplicate boundaries, shutdown and plugin toggles passed")


if __name__ == "__main__":
    main()
