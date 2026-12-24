"""Offline smoke checks run from both staging and a relocated extraction."""

import json
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import numpy as np
import yaml

from harness.catalog import NEWSIM_CATALOG, NEWSIM_DATA_DIR, NEWSIM_VERSION, load
from harness.config import settings
from harness.decision import checkpoint_backend
from harness.adapters.profiles import installed_profiles
from harness.core.modes import MULTI_MODES
from harness.live import Live
from harness.screen.capture import session
from harness.screen.board.field import recognizer
from harness.screen.equipment_read import equipment_recognizer
from harness.screen.native import OfflineController
from harness.sidecar import Sidecar
from tools.adb_discovery import scan
from tools.agent_bridge import Bridge
from tools.guide_rag.guide_mcp import local_index
from tools.launcher_log import display_line

root = Path.cwd()
mac = sys.platform == "darwin"
if not mac:  # The macOS package has no hot updates.
    from tools.bootstrap import digest

    manifest = json.loads((root / "version.json").read_text(encoding="utf-8"))
    for name, value in manifest["files"].items():
        assert digest(root / name) == value, f"version.json does not match {name}"
    assert (root / "tools/bootstrap.py").is_file() and "tools/bootstrap.py" not in manifest["files"]
subprocess.run([root / ("ArkHarness.command" if mac else "ArkHarness.exe"), "--smoke"], check=True, timeout=60 if mac else 30)
assert Path(sys.executable).parent == root / ("runtime/bin" if mac else "runtime")
assert not any((root / "logs/live").rglob("state.json")), "Only run in a fresh extraction"
# Resume can now attach without a checkpoint. Stop deterministically at the
# offline device preflight, even on a build machine with a running emulator.
offline = root / "logs/verify/offline.yaml"
offline.parent.mkdir(parents=True, exist_ok=True)
config = yaml.safe_load((root / "config.yaml").read_text(encoding="utf8"))
config["device"].update(controller="adb", address="")
offline.write_text(yaml.safe_dump(config), encoding="utf8")
resume = subprocess.run(
    [
        sys.executable,
        "-B",
        "-X",
        "utf8",
        "-m",
        "tools.launcher",
        "--worker",
        "--config",
        offline,
        "--resume",
    ],
    check=False,
    input="",
    capture_output=True,
    encoding="utf8",
    timeout=30,
)
assert resume.returncode == 1 and "请填写 ADB 地址或序列号" in resume.stderr, resume.stderr
paths = settings("paths")
assert callable(scan)
assert display_line('{"decision":"starting battle"}', dev=False) == "开始战斗"
assert local_index().search("乌萨斯", 1)
bridge = Bridge()
try:
    assert "agent_mcp.py" in bridge.prompt() and (root / "tools/agent_mcp.py").is_file()
    probe = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-u", root / "tools/agent_mcp.py"],
        input=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
        cwd=root.parent, stdout=subprocess.PIPE, timeout=10, check=True,
    )
    names = {tool["name"] for tool in json.loads(probe.stdout)["result"]["tools"]}
    if "start_match" in names or not {"next_decision", "guide_context", "choose_action", "move"} <= names:
        raise ValueError(names)
    assert bridge.invoke("next_decision", {})["status"] == "idle"
finally:
    bridge.close()
agent_engine = Sidecar()
try:
    assert agent_engine.request("capabilities", {})["version"] == load().raw["config"]["version"]["id"]
finally:
    agent_engine.close()
print("OK Agent + guide index + default engine", flush=True)
gd = load(NEWSIM_CATALOG)
full = sys.argv[1] == "full"
assert bool(find_spec("torch")) == full
assert len(list(paths.models.rglob("*.pt"))) == int(full)
assert (root / "engines/hyouv-strong-v070").exists() == full
profiles = installed_profiles(root)
assert set(profiles) == ({"AlphaArk", "复奏β", "Strong"} if full else {"AlphaArk", "复奏β"}), profiles
assert paths.fallback_policy.resolve() == root / profiles["AlphaArk"].path
assert config["live"]["policy"] == profiles["AlphaArk"].path
for profile in profiles.values():
    backend = checkpoint_backend(root / profile.path)
    assert backend.log_subdir == profile.log_dir
    live = Live.__new__(Live)
    live.backend = backend
    assert all(live.supports_mode(mode) for mode in MULTI_MODES)
    if profile.label == "Strong":
        subprocess.run(["node", "--input-type=module", "-e",
                        "import {actionsFor} from './engines/hyouv-strong-v070/simulator/js/candidates.mjs'"],
                       check=True)
    elif profile.label == "复奏β":
        policy = backend.policy
        assert policy.session is not None
        mask = np.zeros((1, policy.actions), dtype=bool)
        mask[0, 0] = True
        assert policy.act(np.zeros((1, policy.dim)), mask).tolist() == [0]
    backend.configure(gd)
    backend.check_width()
    sc = Sidecar(str(paths.newsim_engine), version=NEWSIM_VERSION, **backend.engine_options)
    try:
        assert sc.request("capabilities", {})["version"] == NEWSIM_VERSION
        backend.bind_engine(sc)
        if profile.label == "AlphaArk":
            from harness.core.opening import opening_view
            own = opening_view(gd.for_mode("mode_single_20"))
            own.update(bandId="band_bonus", lp=25, funds=2, deployCount=1,
                       board=[dict(kind="chess", uid=1, id="chess_char_1_05_a", row=9, col=6, dir="RIGHT", items=[])],
                       deployTiles={f"{r},{c}": True for r in range(9, 13) for c in range(2, 11)},
                       nextEnemies=[dict(enemyKey=key, count=2, gate="lower", t=t, fly=False, elite=False, boss=False)
                                    for key, t in (("enemy_1007_slime", 3), ("enemy_10043_sailor", 12))])
            state = dict(config={"modeId": "mode_single_20"}, self=own,
                         match=dict(stageId="act3autochess_m11", round=1, disabledBonds=[], bossId="boss_13"))
            result = backend.policy.predict(sc, state, "econ", stats=dict(steps=0, buys=0, sells=0, refreshes=0))
            assert result["action"]["kind"]
            assert backend.plan_end(sc, state)["adapterLayout"]["candidates"] > 0
        print("OK", backend.probe_info(), flush=True)
    finally:
        sc.close()
        backend.close()
controller = OfflineController(np.zeros((720, 1280, 3), dtype=np.uint8))
controller.set_screenshot_use_raw_size(True)
controller.post_connection().wait()
screen = session(
    controller=controller, catalog=paths.newsim_engine / NEWSIM_DATA_DIR, log_dir=root / "logs/verify"
)
assert screen.reader.face_keys
assert not (root / "resource/image/portrait").exists()
for bundle in ("resource", "resource_pc"):
    assert any((root / bundle / "image/commander-card").glob("*.png"))
assert recognizer() is not None and equipment_recognizer() is not None
assert any((root / "resource/image/commander").glob("*.png"))
print("OK field + equipment + commander portraits", flush=True)
print("OK MaaFramework + OCR + shop labels", len(screen.reader.face_keys), flush=True)
