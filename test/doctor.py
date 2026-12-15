"""Offline Doctor tests with a real event thread and an isolated fake CLI."""
import json
import os
from pathlib import Path
import shutil
import sys
import time
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from harness.core.checkpoint import GameState
from harness.core.events import Events
from harness.core.track import Piece, Track
from harness.config import settings
from harness.live import Live, main as live_main
from harness.plugins import attach, doctor


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def failure(root):
    live = object.__new__(Live)
    live.a = SimpleNamespace(start="new", loop=False, multi=False)
    live.state = GameState(game=2, round=7)
    live.track = Track(SimpleNamespace(raw={}))
    live.track.hand[0] = Piece(1, "chess", "hand-test")
    live.track.board["1,2"] = Piece(2, "chess", "board-test")
    live.log_dir = root / "live"
    live.events = Events()
    live.mode, live.resume_doc = "auto", None
    live.save = Mock()
    live.tasker = Mock()
    live.stop_frame = Mock(return_value="maa/on_error/1_Scene.Navigate.png")
    directory = live.game_dir()
    (directory / "decisions.jsonl").write_text("".join(
        json.dumps({"i": i, "token": "private"}) + "\n" for i in range(40)), encoding="utf8")
    maa = live.log_dir / "maa"
    maa.mkdir()
    (maa / "on_error").mkdir()
    (maa / "on_error" / "1_Scene.Navigate.png").write_bytes(b"shot")
    (maa / "maafw.log").write_text("Authorization: Bearer private\n127.0.0.1:5555", encoding="utf8")
    config = SimpleNamespace(enabled=True, agent="local", auto_fix=False)
    with patch("harness.plugins.settings", side_effect=lambda key: config if key == "doctor" else SimpleNamespace(enabled=False)):
        attach(live.events, live.log_dir, False)
    stop = Event()
    with patch("harness.screen.live_bridge.dispatch", side_effect=RuntimeError("scan failed https://localhost/private")):
        assert live.run(1, stop_event=stop) == 2
    stop.set()
    live.report_incident(RuntimeError("manual stop"))
    live.events.close()
    live.stop_frame.assert_called_once_with()
    live.save.assert_called_once()
    folder, = doctor.ARCHIVE.iterdir()
    data = read(folder / "incident.json")
    assert data["round"] == 7 and "RuntimeError" in data["traceback"]
    assert data["track"]["hand"][0]["id"] == "hand-test" and data["track"]["board"]["1,2"]["uid"] == 2
    assert len(data["decisions"]) == 30 and data["decisions"][0]["i"] == 11
    assert (folder / "screen.png").read_bytes() == b"shot"
    assert read(folder / "status.json")["status"] == "archived"
    for name in ("incident.json", "maafw.log"):
        content = (folder / name).read_text(encoding="utf8")
        assert "private" not in content and "127.0.0.1" not in content


def startup():
    existing = set(doctor.ARCHIVE.iterdir())

    def options(section):
        if section == "doctor":
            return SimpleNamespace(enabled=True, agent="local", auto_fix=False)
        return settings(section)

    with patch("harness.live.settings", side_effect=options), patch("harness.config.settings", side_effect=options):
        try:
            live_main(live_type=Mock(side_effect=ValueError("fake initialization failure")),
                      launch=SimpleNamespace(start="resume", backend=None))
        except SystemExit as exc:
            assert exc.code == 3
        else:
            raise AssertionError("Doctor swallowed a startup failure")
    folder, = set(doctor.ARCHIVE.iterdir()) - existing
    data = read(folder / "incident.json")
    assert data["screen"] == "startup" and "fake initialization failure" in data["traceback"]
    assert "track" not in data and not (folder / "screen.png").exists()


def supervisor(root):
    # Run the production supervisor in a temporary tree, with no real Codex on PATH.
    script = root / "harness/plugins/doctor.py"
    script.parent.mkdir(parents=True)
    shutil.copyfile(doctor.__file__, script)
    (root / ".git").mkdir()
    fake = root / "fake.py"
    fake.write_text("""import os,sys
from pathlib import Path
assert os.environ['ARK_DOCTOR_CHILD']=='1'
assert not os.environ.get('GITHUB_TOKEN')
assert sys.argv[1]=='exec' and '--ephemeral' in sys.argv
assert 'incident.json' in sys.stdin.buffer.read().decode()
Path(sys.argv[sys.argv.index('-o')+1]).write_text(sys.argv[sys.argv.index('--sandbox')+1])
""", encoding="utf8")
    if os.name == "nt":
        (root / "codex.cmd").write_text(f'@"{sys.executable}" fake.py %*\n', encoding="utf8")
    else:
        cli = root / "codex"
        cli.write_text(f'#!/bin/sh\nexec "{sys.executable}" fake.py "$@"\n', encoding="utf8")
        cli.chmod(0o755)
    with patch.object(doctor, "__file__", str(script)), patch.dict(os.environ, PATH=str(root), GITHUB_TOKEN="private"):
        os.environ.pop("ARK_DOCTOR_CHILD", None)
        for fix in (False, True):
            existing = set(doctor.ARCHIVE.iterdir())
            plugin = doctor.Doctor(root, SimpleNamespace(agent="codex", auto_fix=fix))
            plugin.record(None, None, {"error": "fake"})
            folder, = [p for p in doctor.ARCHIVE.iterdir() if p not in existing and p.is_dir()]
            deadline = time.monotonic() + 8
            while read(folder / "status.json")["status"] in {"queued", "running"}:
                assert time.monotonic() < deadline, (folder / "doctor.log").read_bytes()
                time.sleep(0.05)
            assert read(folder / "status.json")["status"] == "completed", (folder / "doctor.log").read_bytes()
            assert (folder / "report.md").read_text() == ("workspace-write" if fix else "read-only")
        with (doctor.ARCHIVE / "codex.lock").open("a+b") as lock:
            doctor.lock_job(lock)
            doctor.supervise(folder, "read-only")
            assert read(folder / "status.json")["status"] == "skipped"
        with patch("shutil.which", return_value=None):
            doctor.supervise(folder, "read-only")
            assert read(folder / "status.json")["status"] == "failed"


def main():
    with TemporaryDirectory(prefix="Doctor test ") as tmp:
        root = Path(tmp)
        with patch.object(doctor, "ROOT", root), patch.object(doctor, "ARCHIVE", root / "logs/doctor"):
            failure(root)
            startup()
            supervisor(root)
    print("Doctor incident, redaction, suppression, background CLI and lock passed")


if __name__ == "__main__":
    main()
