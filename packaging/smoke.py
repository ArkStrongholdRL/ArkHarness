"""Offline smoke checks run from both staging and a relocated extraction."""

import json
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import numpy as np
import yaml

from harness.catalog import GAME_DATA, load
from harness.config import settings
from harness.decision import checkpoint_backend
from harness.engine import SOLO, engine_for, squad
from harness.adapters.alpha_layout import evaluate, layout, prepare
from harness.adapters.profiles import AUTO_PROFILE, PROFILES, installed_profiles
from harness.core.modes import MULTI_MODES
from harness.live import Live
from harness.screen.capture import session
from harness.screen.board.field import recognizer
from harness.screen.equipment_read import equipment_recognizer
from harness.screen.native import OfflineController
from tools.adb_discovery import scan
from tools.agent_bridge import Bridge
from tools.guide_rag.guide_mcp import local_index
from tools.bootstrap import digest
from tools.launcher_log import display_line

root = Path.cwd()
manifest = json.loads((root / "version.json").read_text(encoding="utf-8"))
for name, value in manifest["files"].items():
    assert digest(root / name) == value, f"version.json does not match {name}"
assert (root / "tools/bootstrap.py").is_file() and "tools/bootstrap.py" not in manifest["files"]
assert find_spec("tkinter") is None
subprocess.run([root / "ArkHarness.exe", "--smoke"], check=True, timeout=180)
assert Path(sys.executable).parent == root / "runtime"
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
print("OK Agent + guide index", flush=True)
gd = load()
prepare()
assert find_spec("torch") is None
assert not list(paths.models.rglob("*.pt"))
profiles = installed_profiles(root)
assert profiles.pop(AUTO_PROFILE.label) == AUTO_PROFILE
assert profiles == {p.label: p for p in PROFILES.values() if p.bundled}, profiles
assert paths.fallback_policy.resolve() == root / profiles["AlphaArk"].path
assert config["live"]["policy"] == profiles["AlphaArk"].path
for profile in profiles.values():
    backend = checkpoint_backend(root / profile.path)
    assert backend.log_subdir == profile.log_dir
    live = Live.__new__(Live)
    live.backend = backend
    assert all(live.supports_mode(mode) for mode in MULTI_MODES)
    backend.configure(gd)
    backend.check_width()
    from harness.core.opening import opening_view
    own = opening_view(gd.for_mode(SOLO))
    own.update(bandId=next(iter(profile.choices)), lp=25, funds=2, deployCount=1, deployCap=1,
               board=[dict(kind="chess", uid=1, id="chess_char_1_05_a", row=9, col=6, dir="RIGHT", items=[])],
               deployTiles={f"{r},{c}": True for r in range(9, 13) for c in range(2, 11)})
    state = dict(config={"modeId": SOLO}, self=own,
                 match=dict(stageId="act3autochess_m11", round=1, disabledBonds=[], bossId="boss_13"))
    engine = engine_for(SOLO)
    # Name the enemies of one wave of this map as the enemy panel would.
    wave = engine.preview(1, ["enemy_1007_slime"], "boss_13", partial=True)
    own["nextEnemies"] = wave["preview"]
    result = backend.choose(state, "econ", stats=dict(steps=0, buys=0, sells=0, refreshes=0))
    assert result["action"]["kind"]
    plan = backend.plan_end(state, seconds=10)["adapterLayout"]
    assert not plan["fallback"] and "prepfinError" not in plan, plan
    assert not layout(state, fill=True)["adapterLayout"]["fallback"]
    assert evaluate(state)["loss"] >= 0
    records, _ = squad(backend.capabilities.squad_picks, SOLO)
    gd.with_squad(records)
    print("OK", backend.probe_info(), flush=True)
    backend.close()
controller = OfflineController(np.zeros((720, 1280, 3), dtype=np.uint8))
controller.set_screenshot_use_raw_size(True)
controller.post_connection().wait()
screen = session(
    controller=controller, catalog=GAME_DATA, log_dir=root / "logs/verify"
)
assert screen.reader.face_keys
assert (root / "static/resource/model/classify/shop_faces.onnx").is_file()
for bundle in ("resource", "resource_pc"):
    assert (root / "static" / bundle / "image/shop/sold.png").is_file(), bundle
assert (root / "static/resource/image/shop/sold-label.png").is_file()
assert (root / "static/resource/image/board/hand-monstr-prosthesis.png").is_file()
assert not (root / "static/resource/image/portrait").exists()
for bundle in ("resource", "resource_pc"):
    assert any((root / bundle / "image/commander-card").glob("*.png"))
assert (root / "resource_macos/pipeline/DEPLOY.json").is_file()
assert recognizer() is not None and equipment_recognizer() is not None
assert any((root / "static/commander").glob("*.png"))
print("OK field + equipment + commander portraits", flush=True)
print("OK MaaFramework + OCR + shop labels", len(screen.reader.face_keys), flush=True)
