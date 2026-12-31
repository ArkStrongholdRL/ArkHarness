"""Python side of the desktop app in ui/. Every command is its own short-lived process.

  options       print the choices and the saved selection as one JSON object
  devices       print the emulators and game windows found on this computer
  saved MODEL MODE   print whether MODEL has an unfinished match, MODE being solo or multi
  update        read {"token": str | null} from stdin, print the newer release or null
  migrate       import settings and pending matches into a fresh Windows package
  remember FLAG save the selection from stdin without playing, for a restart as administrator
  run FLAG      read the selection from stdin, then play; stdout carries one JSON event per line and another
                line on stdin asks the match to stop after its current action

Event kinds are listed in ui/src/bridge.js. One more, `end`, is for the shell alone: its `status` or `error` replaces
what the exit code would say.
"""

import contextlib
import io
import json
import os
import re
import sys
import threading
from pathlib import Path
from time import strftime

import yaml

from tools.launcher import ANSI_COLOR, ROOT, SETTINGS, TOKEN_FILE, github_token, local_version, saved_match

MAC = sys.platform == "darwin"
CAPTURE_FAILED = "ControllerAgent::handle_screencap] controller screencap failed"
ERRORS = ("STOP:", "Traceback", "harness startup:", "运行停止")


def load_config():
    if not MAC:
        from tools.launcher import load_config as windows_config

        cfg = windows_config()
        cfg["live"].update(mode="auto", games=1, mcp_command=None, mcp_url=None)
        return cfg
    source = ROOT / "config.yaml"
    cfg = yaml.safe_load((source if source.exists() else ROOT / "config_example.yaml").read_text(encoding="utf-8-sig"))
    if SETTINGS.exists():
        previous = yaml.safe_load(SETTINGS.read_text(encoding="utf-8-sig"))
        cfg["live"].update({key: previous["live"][key] for key in ("policy", "commander", "bond") if key in previous["live"]})
        cfg["device"] = previous["device"]
    if cfg["device"].get("controller") != "avd":
        cfg["device"] = {"controller": "macos"}
    # The only combination harness.screen.device.macos.prepare_launch accepts. The emulator plays the same way.
    cfg["live"].update(mode="auto", backend="local", games=1, multi=False, room="manual", loop=False, restart=False,
                       overrides=False, use_mumu=False, recognition_overlay=False, observe_record=False)
    cfg["recording"] = {"enabled": False}
    return cfg


# The ways to reach the game, in the order the page shows them.
CONNECTIONS = {"macos": "Mac 客户端", "avd": "安卓官方模拟器（AVD）"} if MAC else {
    "win32": "PC 客户端", "mumu": "MuMu 模拟器", "avd": "安卓官方模拟器（AVD）", "modavd": "ModAVD", "adb": "其他模拟器（ADB）"}


def devices():
    """Every game window and Android device on this computer: the connections it suits, and the fields it fills in."""
    from tools.adb_discovery import discover

    found = []
    if not MAC:
        from harness.screen.device.win32 import windows
        found = [dict(key=token, name=title, via=["win32"], settings=dict(window=token)) for title, token in windows().items()]
    for address, (name, adb, modavd, mumu) in discover(load_config()["device"].get("adb")).items():
        settings = dict(address=address, adb=adb)
        settings.update({key: value for key, value in (("modavd", modavd), ("mumu", mumu)) if value})
        found.append(dict(key=address, name=f"{name}  ·  {address}", settings=settings,
                          via=["avd"] * address.startswith("emulator-") + ["adb"] + ["mumu"] * bool(mumu) + ["modavd"] * bool(modavd)))
    return found


def connection(cfg):
    """The saved connection, as the page edits it."""
    device = cfg["device"]
    via = device.get("controller")
    if via not in ("macos", "win32", "avd", "modavd"):
        via = "mumu" if cfg["live"].get("use_mumu") else "adb"
    fields = {key: device.get(key) or "" for key in ("address", "adb", "mumu", "modavd")}
    if not SETTINGS.exists():  # The example's address is nobody's choice.
        fields["address"] = ""
    return dict(via=via, window="", **fields)


def use_connection(cfg, selection):
    """Write the page's connection into the settings, or stop with what is missing."""
    device, via = cfg["device"], selection["via"]
    if via == "macos":
        cfg["device"] = {"controller": "macos"}
        return
    cfg["live"]["use_mumu"] = via == "mumu"
    device.update(controller=via if via in ("win32", "avd", "modavd") else "adb", win32_input=selection["input"], win32_ipc=False)
    if via == "win32":
        if not selection["window"]:
            raise SystemExit("请先选择游戏窗口。没有找到时，打开游戏后点「搜索」。")
        return
    filled = {key: selection[key].strip() for key in ("address", "adb", "mumu", "modavd")}
    if not filled["address"]:
        raise SystemExit("请填写设备地址或序列号。")
    if not Path(filled["adb"]).is_file():
        raise SystemExit("没有找到 ADB 程序，请在设备页检查它的位置。")
    if via == "mumu" and not (filled["mumu"] and Path(filled["mumu"]).is_dir()):
        raise SystemExit("没有找到 MuMu 安装目录，请在设备页检查。")
    if via == "modavd" and not (Path(filled["modavd"]) / "extras/modavd_extras.dll").is_file():
        raise SystemExit("ModAVD 目录里没有 extras/modavd_extras.dll，请在设备页检查。")
    device.update({key: value for key, value in filled.items() if value})


def profiles():
    from harness.adapters.profiles import ALPHA_MULTI, ALPHA_WEIGHT, PROFILES, installed_profiles

    found = installed_profiles(ROOT)
    if not found:
        raise SystemExit("没有找到模型，请重新解压完整的安装包。")
    # Keep the original AlphaArk available until its multi-commander replacement is installed.
    if PROFILES[ALPHA_MULTI].label in found:
        found.pop(PROFILES[ALPHA_WEIGHT].label, None)
    if not MAC:
        from harness.adapters.profiles import MCP_PROFILE
        found["MCP"] = MCP_PROFILE
    return found


def attach_maps(gd):
    return sorted(key.split("_")[-1].upper() for key in gd.raw["stages"] if key.startswith("act3autochess_m"))


def solo_weights(installed):
    from harness.adapters.solo20_assets import SOLO20

    return {SOLO20[key][1]: p for p in installed.values() if (key := Path(p.path or "").name) in SOLO20}


def selected_profile(selection):
    installed = profiles()
    if selection["model"] != "Solo20":
        return installed[selection["model"]]
    weights = solo_weights(installed)
    band, bond = selection["commander"], selection["bond"]
    for key, profile in weights.items():
        if (not bond or key == bond) and (not band or band in profile.choices):
            return profile
    raise SystemExit("没有安装匹配此盟约和指挥官的 Solo20 权重。")


def options():
    from harness.adapters.profiles import routes_for
    from harness.catalog import load
    from harness.screen.commander import available_portraits

    gd, installed = load(), profiles()
    portraits = available_portraits(gd.band(key)["name"] for key in gd.band_ids())
    weights = solo_weights(installed)
    rows = []
    for name, profile in installed.items():
        if profile in weights.values():
            continue
        targets = {key: routes for key, routes in profile.openings(gd).items() if gd.band(key)["name"] in portraits}
        rows.append(dict(name=name, commanders=[
            dict(key=key or "", name=gd.band(key)["name"] if key else "自动",
                 bonds=[dict(key=b, name=gd.bond(b)["name"]) for b in routes_for(targets, key)])
            for key in (None, *targets)
        ]))
    if weights:
        # A single option also works with launchers that only know commander → bond.
        commanders = {"": dict(key="", name="自动", bonds=[])}
        for bond, profile in weights.items():
            route = dict(key=bond, name=gd.bond(bond)["name"], model=profile.label)
            commanders[""]["bonds"].append(route)
            for key in profile.openings(gd):
                name = gd.band(key)["name"]
                if name in portraits:
                    commanders.setdefault(key, dict(key=key, name=name, bonds=[]))["bonds"].append(route)
        rows.insert(next((i for i, row in enumerate(rows) if row["name"] == "MCP"), len(rows)),
                    dict(name="Solo20", commanders=list(commanders.values()), routes=commanders[""]["bonds"]))
    cfg = load_config()
    live = cfg["live"]
    policy = Path(live["policy"] or "").name
    route = next((key for key, p in weights.items() if Path(p.path).name == policy), None)
    label = "Solo20" if route else next((p.label for p in installed.values() if p.path and Path(p.path).name == policy), None)
    chosen = next((p for p in rows if p["name"] == label), rows[0])
    if not MAC and live.get("backend") == "mcp":
        chosen = next(p for p in rows if p["name"] == "MCP")
    commander = next((c for c in chosen["commanders"] if live.get("commander") in (c["key"], c["name"])),
                     chosen["commanders"][0])
    bond = next((b["key"] for b in commander["bonds"] if live.get("bond") in (b["key"], b["name"])), "")
    if chosen["name"] == "Solo20":
        bond = route or chosen["routes"][0]["key"]
        if not any(b["key"] == bond for b in commander["bonds"]):
            commander = chosen["commanders"][0]
    token = TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.is_file() else ""
    selected = dict(model=chosen["name"], commander=commander["key"], bond=bond, **connection(cfg),
                    input=cfg["device"].get("win32_input") or "seize")
    shared = dict(version=local_version(), token=token, profiles=rows, selected=selected,
                  connections=[dict(key=key, name=name) for key, name in CONNECTIONS.items()])
    if MAC:
        return dict(system="macos", **shared)
    from tools.launcher import is_admin

    from tools.agent_bridge import Bridge
    selected.update(multi=live.get("multi", False), room=live.get("room", "manual"), alliance="",
                    search=live.get("search", False), loop=live.get("loop", False),
                    overlay=live.get("recognition_overlay", False), record=live.get("observe_record", False), stage="")
    return dict(system="windows", canImport=can_import(), admin=is_admin(), prompt=Bridge.connection_prompt(), maps=attach_maps(gd), **shared)


def saved(model, mode="solo"):
    if model == "Solo20":
        policy = Path(load_config()["live"]["policy"] or "").name
        return any(Path(p.path).name == policy and saved_match(p, mode == "multi")
                   for p in solo_weights(profiles()).values())
    # An Agent takes over whichever match is unfinished, as Live does without a named model.
    return saved_match(None if model == "MCP" else profiles()[model], mode == "multi")


def can_import():
    return (sys.platform == "win32" and (ROOT / "version.json").is_file()
            and not SETTINGS.exists() and not (ROOT / "logs/live").exists())


def migrate():
    """Import only launcher preferences and unfinished games. The shell holds both launcher locks."""
    import shutil
    from tempfile import TemporaryDirectory

    from harness.adapters.profiles import AUTO_PROFILE, installed_profiles
    from harness.core.checkpoint import load_checkpoint, match_ended
    from tools.launcher import load_config as windows_config

    if not can_import():
        raise SystemExit("仅全新解压的 Windows 版可导入，已有设置或存档不会被覆盖。")
    old = Path(json.load(sys.stdin)).resolve()
    previous = old / "config/launcher.yaml"
    if old == ROOT or not (old / "ArkHarness.exe").is_file() or not previous.is_file():
        raise SystemExit("请选择用过的旧版目录，里面应有 ArkHarness.exe 和 config/launcher.yaml。")
    cfg = windows_config(previous)
    installed = installed_profiles(ROOT)
    if not installed:
        raise SystemExit("没有找到已安装的模型，请重新解压完整安装包。")
    policies = {Path(p.path): p for p in installed.values() if p != AUTO_PROFILE}
    count = skipped = 0
    with TemporaryDirectory(dir=ROOT) as temp:
        pending = Path(temp)
        for name in {"mcp", *(p.log_dir for p in installed.values())}:
            folder = old / "logs/live" / name
            games = (d for d in folder.glob("game*") if d.name[4:].isdigit() and (d / "state.json").is_file())
            game = max(games, key=lambda d: int(d.name[4:]), default=None)
            if game is None or match_ended(game):
                continue
            source = game / "state.json"
            try:
                doc = load_checkpoint(source)
            except (ValueError, OSError):
                skipped += 1
                continue
            if not isinstance(doc, dict) or not isinstance(doc.get("state"), dict):
                skipped += 1
                continue
            if name != "mcp":
                policy = Path(doc.get("policy") or "")
                if policy.is_absolute():
                    policy = policy.relative_to(old) if policy.is_relative_to(old) else None
                if policy not in policies or name not in (AUTO_PROFILE.log_dir, policies[policy].log_dir):
                    skipped += 1
                    continue
                doc["policy"] = str(ROOT / policy)
            target = pending / "live" / name / game.name / "state.json"
            target.parent.mkdir(parents=True)
            target.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            shutil.copystat(source, target)
            count += 1

        settings = pending / "launcher.yaml"
        settings.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")
        settings.rename(SETTINGS)
        try:
            if count:
                (pending / "live").rename(ROOT / "logs/live")
        except OSError:
            SETTINGS.rename(settings)
            raise
    return dict(count=count, skipped=skipped)


def update():
    from tools.updater import check, installed, latest, package_url

    token = json.load(sys.stdin)["token"]
    if token is not None:
        TOKEN_FILE.parent.mkdir(exist_ok=True)
        TOKEN_FILE.write_text(token.strip(), encoding="utf-8")
    if not MAC and (ROOT / "version.json").is_file():
        release, patch = check(local_version(), github_token())
    else:
        release, patch = latest(local_version(), github_token()), None
    if not release:
        return None
    local = installed()
    package = None
    source = not (ROOT / "runtime").is_dir() and not local
    if MAC and not source:
        package = "macos-arm64"
    elif local and local.get("variant") in ("portable", "full"):
        package = f"windows-x64-{local['variant']}"
    url = package_url(release, package) if package and not patch else None
    return dict(latest=release["tag_name"], url=release["html_url"], staged=bool(patch),
                download=url, package=package, source=source)


class EventStream(io.TextIOBase):
    """Replaces stdout and stderr of a match: everything printed leaves as an event."""

    def __init__(self, output):
        self.output = output
        self.lock = threading.Lock()
        self.pending = threading.local()  # print() writes the text and its newline separately

    def send(self, kind, **data):
        with self.lock:
            self.output.write(json.dumps(dict(kind=kind, **data), ensure_ascii=False) + "\n")
            self.output.flush()

    def write(self, text):
        *lines, rest = (getattr(self.pending, "text", "") + text).split("\n")
        self.pending.text = rest
        for line in lines:
            if line.strip():
                self.line(line)
        return len(text)

    def line(self, line):
        from tools.launcher_log import display_line, status_update

        line = ANSI_COLOR.sub("", line)
        facts = status_update(line)
        if facts:
            self.send("facts", **facts)
        text = display_line(line, dev=False, prefix=False)
        if text is None:
            return
        if "No saved match found" in text:
            text = "STOP: 当前模型没有可继续的存档。"
        if text.startswith("连接成功"):
            self.send("end", status=text)
        self.send("line", time=strftime("%H:%M:%S"), text=text.rstrip(), tag="error" if text.startswith(ERRORS) else "")


def feed(stream):
    """A Broadcast whose screen is the app window instead of the OBS page."""
    from harness.plugins.broadcast import Broadcast

    class Screen:
        def decision(self, game, state, phase, gd, metrics, chosen):
            from tools.obs_hud import describe

            # A model that reports only its choice yields one option.
            options = metrics.get("actionProbabilities") or [(chosen, metrics.get("selectedProbability"))]
            own = state["self"]
            bonds = [dict(name=gd.bond(b["bondId"])["name"], count=b.get("count") or 0, tier=b.get("tier") or 0,
                          layers=b.get("layers") or 0) for b in own.get("bonds") or [] if b.get("count")]
            bonds.sort(key=lambda b: (-b["tier"], -b["layers"], -b["count"]))
            stream.send("decision", hp=own.get("lp"), level=(own.get("shop") or {}).get("level"), bonds=bonds[:6],
                        winProb=metrics.get("winProbability"), options=[
                            dict(label=describe(action, state, gd)[1], prob=probability, chosen=action == chosen)
                            for action, probability in options[:3]])

        def forecast(self, game, rnd, hp, loss):
            stream.send("forecast", round=rnd, loss=loss, hp=hp)

        def ignore(self, *_, **__):
            pass

        phase = confirmed = record_result = flush = close = ignore

    class Feed(Broadcast):
        def __init__(self):
            from harness.catalog import load

            self.outputs, self.catalog, self.hud = frozenset(), load(), Screen()

    return Feed()


def require_permissions(control):
    """Let macOS ask for missing permissions. It lists the app that started this process, not Python."""
    from maa.define import MaaMacOSPermissionEnum as Permission
    from maa.toolkit import Toolkit

    needed = [("屏幕录制", Permission.ScreenCapture)] + [("辅助功能", Permission.Accessibility)] * control
    missing = [(name, permission) for name, permission in needed if not Toolkit.macos_check_permission(permission)]
    if missing:
        name, permission = missing[0]
        Toolkit.macos_request_permission(permission)
        Toolkit.macos_reveal_permission_settings(permission)
        raise SystemExit(f"STOP: 缺少「{name}」权限。请在系统设置中允许 ArkHarness，再退出并重新打开。")


def native_output(stream):
    """MaaFramework writes to the file descriptors directly. Route those lines through the stream as well."""
    reading, writing = os.pipe()
    os.dup2(writing, 1)
    os.dup2(writing, 2)
    os.close(writing)

    def read():
        with os.fdopen(reading, encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if line.strip():
                    if "[ERR]" in line and CAPTURE_FAILED in line and not stopped.is_set():
                        # The match stops as if asked to, so say why before it ends without an error.
                        stream.send("end", error="截图失败，已停止。请检查游戏窗口或设备连接。")
                        stream.send("line", time=strftime("%H:%M:%S"), tag="error",
                                    text="运行停止  ·  截图失败，正在安全停止。")
                        stopped.set()
                    stream.line(line.rstrip("\n"))

    stopped = threading.Event()
    threading.Thread(target=read, daemon=True).start()
    return stopped


def force_stop_key(stream):
    """F12 ends the process at once: in foreground mode the game owns the mouse, and a drag may be under way."""
    import ctypes

    from tools.hotkey import VK_F12, GlobalHotkey

    def stop():
        ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)  # release a button held by a drag
        stream.send("line", time=strftime("%H:%M:%S"), tag="error",
                    text="已按 F12 强制停止，当前操作可能中断。继续对局前请检查游戏画面。")
        os._exit(4)

    hotkey = GlobalHotkey(VK_F12, stop)
    print("运行中可按 F12 强制停止。" if hotkey.start() else "F12 监听启动失败，请用「停止」按钮结束运行。")
    return hotkey


def remember(flag):
    """Save the selection from stdin, as the next match and the next start of the app read it."""
    selection = json.loads(sys.stdin.readline())
    # config.CONFIG binds at import time, before the worker parses --config.
    os.environ["ARK_HARNESS_CONFIG"] = str(SETTINGS)
    cfg = load_config()
    use_connection(cfg, selection)
    if not MAC:
        from harness.config import ALLIANCE_KEY_ENV, ALLIANCE_KEY_PATTERN

        multi = selection["multi"]
        room = selection["room"] if multi and flag == "--new" else "manual"
        os.environ.pop(ALLIANCE_KEY_ENV, None)
        if room == "join":
            key = selection["alliance"].strip().lower()
            if not re.fullmatch(ALLIANCE_KEY_PATTERN, key):
                raise SystemExit("请填写同盟密钥（小写字母和数字）。")
            os.environ[ALLIANCE_KEY_ENV] = key
        cfg["live"].update(restart=flag == "--new" and not multi,
                           multi=multi, room=room, search=multi and room != "join" and selection["search"],
                           backend="mcp" if selection["model"] == "MCP" else "local",
                           loop=selection["loop"], recognition_overlay=selection["overlay"], observe_record=selection["record"])
        os.environ["ARK_HARNESS_WINDOW"] = selection["window"] if selection["via"] == "win32" else ""
    cfg["live"].update(policy=selected_profile(selection).path or cfg["live"]["policy"], commander=selection["commander"] or None,
                       bond=selection["bond"] or None)
    SETTINGS.parent.mkdir(exist_ok=True)
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")
    tmp.replace(SETTINGS)
    return selection, cfg


def run(flag):
    selection, cfg = remember(flag)
    stream = EventStream(os.fdopen(os.dup(1), "w", encoding="utf-8"))
    stopped = native_output(stream)
    sys.stdout = sys.stderr = stream
    sys.argv[1:] = ["--config", str(SETTINGS), flag]

    if flag == "--attach" and selection.get("stage"):
        from harness.catalog import load
        if selection["stage"] not in attach_maps(load()):
            raise SystemExit("接管地图无效，请重新选择。")
        sys.argv.extend(["--attach-stage", selection["stage"]])

    from harness.launch import parse_launch

    if not MAC and flag != "--observe":
        hotkey = force_stop_key(stream)  # noqa: F841  keeps the hook alive
        if flag == "--probe":
            from tools.launcher import worker

            return worker()
    launch = parse_launch(live=True)
    if selection["via"] == "macos":
        require_permissions(launch.start != "probe")
    from harness import live

    if launch.start == "probe":
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            live.main(launch=launch)
        name = json.loads(output.getvalue().splitlines()[-1])["screen"]["screen"]
        print("连接成功  ·  " + ("未识别当前界面" if name == "unknown" else f"当前界面 {name}"))
        return

    agent = None
    if launch.start != "observe" and cfg["live"]["backend"] == "mcp":
        from tools.agent_bridge import Bridge, decision_client
        agent = Bridge(SETTINGS.with_name("agent-session.json"))
        launch.mcp_handler = decision_client(agent.start())

    def listen():
        sys.stdin.readline()  # A line from the app, or EOF when it is gone.
        stopped.set()
        if agent:
            agent.end()

    def session(settings):
        match = live.Live(settings)
        match.events.subscribe(feed(stream), "capabilities", "decision")
        return match

    threading.Thread(target=listen, daemon=True).start()
    try:
        if agent and not launch.mcp_handler({"waitForAgent": True}).get("started"):
            return
        if not stopped.is_set():
            live.main(session, launch=launch, stop_event=stopped)
    finally:
        if agent:
            agent.close()


def main():
    command, *rest = sys.argv[1:]
    if command == "run":
        return run(*rest)
    if command == "remember":
        remember(*rest)
        return print("null")
    result = dict(options=options, devices=devices, saved=saved, update=update, migrate=migrate)[command](*rest)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
