"""Python side of the desktop app in ui/. Every command is its own short-lived process.

  options       print the choices and the saved selection as one JSON object
  saved MODEL   print whether MODEL has an unfinished match
  update        read {"token": str | null} from stdin, print the newer release or null
  run FLAG      read the selection from stdin, then play; stdout carries one JSON event per line and another
                line on stdin asks the match to stop after its current action

Event kinds are listed in ui/src/bridge.js.
"""

import contextlib
import io
import json
import os
import sys
import threading
from pathlib import Path
from time import strftime

import yaml

from tools.launcher import ANSI_COLOR, ROOT, SETTINGS, TOKEN_FILE, github_token, local_version, saved_match

CAPTURE_FAILED = "ControllerAgent::handle_screencap] controller screencap failed"
ERRORS = ("STOP:", "Traceback", "harness startup:", "运行停止")


def load_config():
    source = ROOT / "config.yaml"
    cfg = yaml.safe_load((source if source.exists() else ROOT / "config_example.yaml").read_text(encoding="utf-8-sig"))
    if SETTINGS.exists():
        saved = yaml.safe_load(SETTINGS.read_text(encoding="utf-8-sig"))["live"]
        cfg["live"].update({key: saved[key] for key in ("policy", "commander", "bond") if key in saved})
    # The only combination harness.screen.device.macos.prepare_launch accepts.
    cfg["device"] = {"controller": "macos"}
    cfg["live"].update(mode="auto", backend="local", games=1, multi=False, room="manual", loop=False, restart=False,
                       overrides=False, use_mumu=False, recognition_overlay=False, observe_record=False)
    cfg["recording"] = {"enabled": False}
    return cfg


def profiles():
    from harness.adapters.profiles import installed_profiles

    found = installed_profiles(ROOT)
    if not found:
        raise SystemExit("没有找到模型，请重新解压完整的安装包。")
    return found


def options():
    from harness.adapters.profiles import routes_for
    from harness.catalog import load
    from harness.screen.commander import available_portraits

    gd, installed = load(), profiles()
    portraits = available_portraits(gd.band(key)["name"] for key in gd.band_ids())
    rows = []
    for name, profile in installed.items():
        targets = {key: routes for key, routes in profile.openings(gd).items() if gd.band(key)["name"] in portraits}
        rows.append(dict(name=name, commanders=[
            dict(key=key or "", name=gd.band(key)["name"] if key else "自动",
                 bonds=[dict(key=b, name=gd.bond(b)["name"]) for b in routes_for(targets, key)])
            for key in (None, *targets)
        ]))
    live = load_config()["live"]
    policy = Path(live["policy"] or "").name
    chosen = next((p for p in rows if Path(installed[p["name"]].path).name == policy), rows[0])
    commander = next((c for c in chosen["commanders"] if live.get("commander") in (c["key"], c["name"])),
                     chosen["commanders"][0])
    bond = next((b["key"] for b in commander["bonds"] if live.get("bond") in (b["key"], b["name"])), "")
    token = TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.is_file() else ""
    return dict(version=local_version(), system="macos" if sys.platform == "darwin" else "windows", token=token,
                profiles=rows, selected=dict(model=chosen["name"], commander=commander["key"], bond=bond))


def update():
    from tools.updater import latest

    token = json.load(sys.stdin)["token"]
    if token is not None:
        TOKEN_FILE.parent.mkdir(exist_ok=True)
        TOKEN_FILE.write_text(token.strip(), encoding="utf-8")
    release = latest(local_version(), github_token())
    return release and dict(latest=release["tag_name"], url=release["html_url"])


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
                        stream.send("line", time=strftime("%H:%M:%S"), tag="error",
                                    text="运行停止  ·  截图失败，正在安全停止。请检查游戏窗口。")
                        stopped.set()
                    stream.line(line.rstrip("\n"))

    stopped = threading.Event()
    threading.Thread(target=read, daemon=True).start()
    return stopped


def run(flag):
    selection = json.loads(sys.stdin.readline())
    cfg = load_config()
    cfg["live"].update(policy=profiles()[selection["model"]].path, commander=selection["commander"] or None,
                       bond=selection["bond"] or None)
    SETTINGS.parent.mkdir(exist_ok=True)
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")
    tmp.replace(SETTINGS)

    stream = EventStream(os.fdopen(os.dup(1), "w", encoding="utf-8"))
    stopped = native_output(stream)
    sys.stdout = sys.stderr = stream
    sys.argv[1:] = ["--config", str(SETTINGS), flag]

    from harness.launch import parse_launch

    launch = parse_launch(live=True)
    if sys.platform == "darwin":
        require_permissions(launch.start != "probe")
    from harness import live

    if launch.start == "probe":
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            live.main(launch=launch)
        name = json.loads(output.getvalue().splitlines()[-1])["screen"]["screen"]
        print("连接成功  ·  " + ("未识别当前界面" if name == "unknown" else f"当前界面 {name}"))
        return

    def listen():
        sys.stdin.readline()  # A line from the app, or EOF when it is gone.
        stopped.set()

    def session(settings):
        match = live.Live(settings)
        match.events.subscribe(feed(stream), "capabilities", "decision")
        return match

    threading.Thread(target=listen, daemon=True).start()
    live.main(session, launch=launch, stop_event=stopped)


def main():
    command, *rest = sys.argv[1:]
    if command == "run":
        return run(*rest)
    result = dict(options=options, saved=lambda model: saved_match(profiles()[model], False), update=update)[command](*rest)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
