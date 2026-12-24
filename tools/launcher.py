"""Windows desktop launcher and console-free live worker."""

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import yaml

from harness.paths import assets

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / "config/launcher.yaml"
PROBE_TIMEOUT_MS = 60_000
ANSI_COLOR = re.compile(r"\x1b\[[0-9;]*m")
BG, CARD, FIELD, LINE, INK, MUTED, JADE = (
    "#0d131a",
    "#131d26",
    "#0b131b",
    "#29343f",
    "#edf3f6",
    "#a8b7c6",
    "#62e5c5",
)
RAISED, HOVER, PRESSED = "#28333e", "#334451", "#3d5160"
JADE_HOVER, JADE_BG, SELECT = "#9df5e2", "#16342f", "#295049"
DANGER, DANGER_BG, DISABLED = "#ffab92", "#482d2e", "#788894"
OUTLINE, FAINT = "#388d7d", "#56636f"


def is_admin():
    import ctypes

    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def relaunch_elevated():
    """Start this launcher again with administrator rights; False if the user declined UAC."""
    import ctypes

    args = subprocess.list2cmdline(["-B", "-X", "utf8", "-m", "tools.launcher", *sys.argv[1:]])
    # ShellExecuteW returns a value above 32 on success.
    return ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, args, str(ROOT), 1) > 32


TOKEN_FILE = ROOT / "config/github_token"


def saved_match(profile, multi):
    """Whether --resume would find an unfinished match, mirroring Live's checkpoint lookup."""
    from harness.adapters.profiles import LOG_DIRS
    from harness.core.checkpoint import latest_session, match_ended

    logs = ROOT / "logs/live"
    if profile is None:
        path, _ = latest_session([logs / "mcp", *(logs / name for name in LOG_DIRS)], multi=multi)
    else:
        # A launcher model is an explicit policy: Live reads the newest game in its own folder.
        folder = logs / profile.log_dir
        games = [d for d in folder.glob("game*") if d.name[4:].isdigit() and (d / "state.json").is_file()]
        path = max(games, key=lambda d: int(d.name[4:]), default=None)
        path = path and path / "state.json"
    return path is not None and not match_ended(path.parent)


def local_version():
    import tomllib

    return "v" + tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def github_token():
    try:
        saved = TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        saved = ""
    return saved or os.environ.get("GITHUB_TOKEN", "")


def worker(agent_url=None):
    from harness.launch import parse_launch

    launch = parse_launch(live=True)
    if agent_url:
        from tools.agent_bridge import decision_client

        launch.mcp_handler = decision_client(agent_url)
        if not launch.mcp_handler({"waitForAgent": True}).get("started"):
            return
    if launch.start == "probe":
        from harness.adb import require_online
        from harness.config import settings

        device = settings("device")
        require_online(device)
        print("正在检查设备和游戏画面，可随时取消。", flush=True)
        from maa.define import MaaAdbInputMethodEnum

        from harness.screen.capture import session
        from harness.screen.flow import observe_snapshot

        try:
            screen = session(
                input_methods=MaaAdbInputMethodEnum.Maatouch,
                mumu=device.mumu if settings("live").use_mumu else None,
                log_dir=ROOT / "logs/probe",
            )
            name = observe_snapshot(screen.tasker)["screen"]
            print("连接成功  ·  " + ("未识别当前界面" if name == "unknown" else f"当前界面 {name}"))
        except (RuntimeError, OSError, ValueError) as exc:
            raise SystemExit(f"连接失败  ·  {exc}") from exc
        return
    stopped = threading.Event()

    def listen():
        os.read(sys.stdin.fileno(), 1)
        stopped.set()

    threading.Thread(target=listen, daemon=True).start()
    from harness.live import main

    main(launch=launch, stop_event=stopped)


def warm_worker():
    # Import only the runtime here. Game code and settings must reflect the
    # working tree at the moment Start is clicked.
    import onnxruntime

    print(f"ONNX Runtime {onnxruntime.__version__} 已就绪。", flush=True)

    # Keep stdin unbuffered so an immediately following stop signal is not lost.
    request = bytearray()
    while (byte := os.read(sys.stdin.fileno(), 1)) != b"\n":
        if not byte:
            return
        request.extend(byte)
    flag, window, *options = json.loads(request)
    secrets = options.pop() if options and isinstance(options[-1], dict) else {}
    if flag not in ("--new", "--attach", "--resume", "--observe"):
        raise ValueError("Invalid launcher request")
    if window:
        from harness.screen.device.win32 import TARGET

        os.environ[TARGET] = window
    if secrets.get("alliance_key"):
        from harness.config import ALLIANCE_KEY_ENV

        os.environ[ALLIANCE_KEY_ENV] = secrets["alliance_key"]
    sys.argv[1:] = ["--config", str(SETTINGS), flag]
    if flag == "--attach" and len(options) > 1:
        sys.argv.extend(["--attach-stage", options[1]])
    worker(options[0] if options else None)


def monitor_worker(child, output, dev, probe):
    """A descendant may inherit stdout and keep the pipe open after the worker exits."""
    failed = threading.Event()

    def read_lines():
        from tools.launcher_log import display_line, status_update

        with child.stdout:
            for line in child.stdout:
                line = ANSI_COLOR.sub("", line)
                if (not probe and not failed.is_set() and "[ERR]" in line
                        and "ControllerAgent::handle_screencap] controller screencap failed" in line):
                    failed.set()
                    output.put("运行停止  ·  设备截图失败，正在安全停止。请检查模拟器和设备连接。")
                    try:
                        child.stdin.write("stop\n")
                        child.stdin.flush()
                    except (OSError, ValueError):
                        pass
                # Status first, so the round header lands above that round's first entry.
                update = status_update(line)
                if update:
                    output.put(update)
                message = display_line(line, dev=dev, prefix=False)
                if message is not None:
                    output.put(message)

    reader = threading.Thread(target=read_lines, daemon=True)
    reader.start()
    code = child.wait()
    reader.join(timeout=0.5)
    output.put((code, failed.is_set()))


def spawn_worker(args, env):
    return subprocess.Popen(
        [
            Path(sys.executable).with_name("python.exe"),
            "-B",
            "-X",
            "utf8",
            "-u",
            "-m",
            "tools.launcher",
            *args,
        ],
        cwd=ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf8",
        errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def mumu_roots():
    import winreg

    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, uninstall, 0, winreg.KEY_READ | view) as key:
                    for name in ("InstallLocation", "DisplayIcon", "UninstallString"):
                        try:
                            raw, kind = winreg.QueryValueEx(key, name)
                        except OSError:
                            continue
                        if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                            continue
                        value = os.path.expandvars(raw.strip())
                        # Only extract the path. Never run the uninstall command.
                        if value.startswith('"'):
                            value = value[1:].partition('"')[0]
                        elif name == "DisplayIcon":
                            value = value.split(",")[0]
                        path = Path(value)
                        if not path.is_absolute():
                            continue
                        folder = path if name == "InstallLocation" else path.parent
                        yield folder.parent if folder.name.lower() == "nx_main" else folder
            except OSError:
                continue


def find_mumu(current):
    if current and (Path(current) / "nx_main/adb.exe").is_file():
        return current
    for folder in mumu_roots():
        if (folder / "nx_main/adb.exe").is_file():
            return str(folder)
    return current


def load_config():
    saved = SETTINGS.exists()
    source = ROOT / "config.yaml"
    if not source.exists():
        source = ROOT / "config_example.yaml"
    cfg = yaml.safe_load(source.read_text(encoding="utf-8-sig"))
    if saved:
        previous = yaml.safe_load(SETTINGS.read_text(encoding="utf-8-sig"))
        if source.name == "config_example.yaml" and "doctor" in previous:
            cfg["doctor"] = previous["doctor"]
        for section, keys in (
            ("device", ("mumu", "modavd", "adb", "address", "controller", "win32_input", "win32_ipc")),
            (
                "live",
                ("policy", "commander", "bond", "multi", "room", "loop", "backend", "use_mumu", "save_battle_layout", "recognition_overlay", "observe_record"),
            ),
        ):
            for key in keys:
                if key in previous[section]:
                    cfg[section][key] = previous[section][key]
    d = cfg["device"]
    if d.get("controller", "adb") != "adb" or not cfg["live"]["use_mumu"]:
        return cfg
    d["mumu"] = find_mumu(d["mumu"] if saved else "") or d["mumu"]
    bundled = Path(d["mumu"]) / "nx_main/adb.exe"
    if not Path(d["adb"]).is_file() or (not saved and bundled.is_file()):
        d["adb"] = str(bundled)
    return cfg


def run_gui(*, prewarm=True):
    import ctypes
    import msvcrt
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    from PIL import Image, ImageTk

    from harness.adapters.profiles import MCP_PROFILE, installed_profiles, routes_for
    from harness.catalog import NEWSIM_CATALOG, load
    from harness.screen.commander import available_portraits
    from harness.screen.device.win32 import TARGET, windows

    ctypes.windll.user32.SetProcessDPIAware()
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ArkStrongholdRL.ArkHarness")
    app = tk.Tk()
    app.withdraw()
    with Image.open(assets(ROOT) / "public/arkharness.ico") as artwork:
        icons = [ImageTk.PhotoImage(artwork.ico.getimage(size)) for size in sorted(artwork.ico.sizes())]
    app.iconphoto(True, *icons)
    app.iconphoto(False, *icons)
    dev = os.environ.get("ARK_HARNESS_DEV") == "1" or Path(sys.prefix) == ROOT / ".venv"
    app.title("ArkHarness  ·  卫戍协议" + ("  ·  开发版" if dev else ""))
    SETTINGS.parent.mkdir(exist_ok=True)
    lock = (SETTINGS.parent / "launcher.lock").open("a+b")
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        messagebox.showinfo("ArkHarness", "此目录的启动器已经打开。")
        return
    cfg = load_config()
    live, device = cfg["live"], cfg["device"]
    scale = min(
        1.65, app.winfo_fpixels("1i") / 96, app.winfo_screenheight() / 700, app.winfo_screenwidth() / 980
    )

    def px(n):
        return round(n * scale)

    def font(size, weight="normal"):
        return ("Microsoft YaHei UI", -px(size), weight)

    def label(parent, title, color=MUTED, size=13, weight="normal", **kw):
        return tk.Label(
            parent, text=title, font=font(size, weight), fg=color, bg=parent["bg"], anchor="w", **kw
        )

    style = ttk.Style(app)
    style.theme_use("clam")
    style.configure("TCombobox", padding=(px(10), px(6), px(6), px(6)), arrowsize=px(11))
    for prop, color in (
        ("fieldbackground", FIELD),
        ("background", FIELD),
        ("foreground", INK),
        ("selectbackground", FIELD),
        ("selectforeground", INK),
        ("lightcolor", FIELD),
        ("darkcolor", FIELD),
    ):
        disabled = DISABLED if prop in ("foreground", "selectforeground") else color
        style.map("TCombobox", **{prop: [("disabled", disabled), ("", color)]})
    # A quiet chevron and a 1px outline that lights up on hover/focus, like the option tiles.
    style.map("TCombobox", bordercolor=[("disabled", LINE), ("focus", OUTLINE), ("hover", OUTLINE), ("", LINE)],
              arrowcolor=[("disabled", DISABLED), ("hover", JADE), ("focus", JADE), ("", MUTED)])
    app.option_add("*TCombobox*Listbox.background", FIELD)
    app.option_add("*TCombobox*Listbox.foreground", INK)
    app.option_add("*TCombobox*Listbox.selectBackground", SELECT)
    app.option_add("*TCombobox*Listbox.font", font(13))
    app.option_add("*TCombobox*Listbox.selectForeground", INK)
    app.option_add("*TCombobox*Listbox.borderWidth", 0)
    app.option_add("*TCombobox*Listbox.selectBorderWidth", 0)
    # The highlight ring, painted in the field color, doubles as inner padding for the popup list.
    app.option_add("*TCombobox*Listbox.highlightThickness", px(6))
    app.option_add("*TCombobox*Listbox.highlightBackground", FIELD)
    app.option_add("*TCombobox*Listbox.highlightColor", FIELD)
    app.option_add("*TCombobox*Listbox.activeStyle", "none")
    app.option_add("*TCombobox*Listbox.relief", "flat")
    style.configure(
        "Vertical.TScrollbar",
        background=LINE,
        troughcolor=BG,
        bordercolor=BG,
        arrowcolor=MUTED,
        lightcolor=LINE,
        darkcolor=LINE,
        arrowsize=px(10),
    )

    def icon(name, color, size=18):
        from PIL import ImageDraw

        image = Image.new("RGBA", (96, 96))
        draw = ImageDraw.Draw(image)

        def line(*points):
            draw.line([(x * 4, y * 4) for x, y in points], fill=color, width=7, joint="curve")

        if name == "play":
            draw.polygon([(26, 12), (82, 48), (26, 84)], fill=color)
        elif name == "stop":
            draw.rectangle((20, 20, 76, 76), fill=color)
        elif name == "folder":
            line((2, 19), (2, 5), (9, 5), (12, 8), (22, 8), (22, 19), (2, 19))
        elif name == "resume":
            line((3, 4), (3, 10), (9, 10))
            draw.arc((14, 14, 83, 83), 197, 515, fill=color, width=7)
            line((12, 7), (12, 12), (16, 14))
        elif name == "link":
            line((3, 8), (3, 4), (21, 4), (21, 17), (3, 17), (3, 8))
            line((12, 17), (12, 21))
            line((7, 21), (17, 21))
        elif name == "log":
            line((3, 5), (10, 12), (3, 19))
            line((12, 19), (21, 19))
        elif name == "settings":
            for y, x in ((5, 8), (12, 16), (19, 10)):
                line((2, y), (22, y))
                draw.ellipse((4 * x - 10, 4 * y - 10, 4 * x + 10, 4 * y + 10), fill=color)
        elif name == "check":
            line((4, 12), (10, 18), (21, 6))
        elif name == "refresh":
            draw.arc((13, 13, 83, 83), 5, 318, fill=color, width=8)
            line((19, 1), (19, 7), (13, 7))
        elif name == "Lifted":
            line((3, 13), (12, 4), (21, 13))
            line((3, 20), (12, 11), (21, 20))
        elif name == "Strong":
            line((2, 8), (12, 3), (22, 8), (12, 13), (2, 8))
            for y in (12, 16):
                line((2, y), (12, y + 5), (22, y))
        elif name == "MCP":
            line((12, 5), (5, 18), (19, 18), (12, 5))
            for x, y in ((12, 5), (5, 18), (19, 18)):
                draw.ellipse((4 * x - 11, 4 * y - 11, 4 * x + 11, 4 * y + 11), fill=color)
        elif name == "eye":
            draw.ellipse((6, 24, 90, 72), outline=color, width=7)
            draw.ellipse((35, 35, 61, 61), fill=color)
        elif name == "signal":
            for i in range(4):
                line((4 + i * 5, 20), (4 + i * 5, 16 - i * 4))
        elif name in ("box", "boxcheck"):
            draw.rounded_rectangle((10, 10, 86, 86), radius=14, outline=color, width=7)
            if name == "boxcheck":
                line((7, 12), (11, 16), (18, 8))
        elif name == "external":
            line((14, 4), (20, 4), (20, 10))
            line((20, 4), (11, 13))
            line((17, 14), (17, 20), (4, 20), (4, 7), (10, 7))
        return ImageTk.PhotoImage(image.resize((px(size), px(size)), Image.Resampling.LANCZOS))

    def combo_field(outline, fill, size=32, radius=7):
        """Rounded field with a 1px outline, drawn at 4x and stretched as a nine-slice."""
        from PIL import ImageDraw

        image = Image.new("RGB", (px(size) * 4, px(size) * 4), CARD)
        ImageDraw.Draw(image).rounded_rectangle(
            (0, 0, px(size) * 4 - 1, px(size) * 4 - 1), radius=px(radius) * 4, fill=fill, outline=outline,
            width=max(4, px(1) * 4),
        )
        return ImageTk.PhotoImage(image.resize((px(size), px(size)), Image.Resampling.LANCZOS))

    def chevron(color, fill):
        from PIL import ImageDraw

        image = Image.new("RGB", (96, 96), fill)
        ImageDraw.Draw(image).line([(26, 38), (48, 60), (70, 38)], fill=color, width=8, joint="curve")
        return ImageTk.PhotoImage(image.resize((px(22), px(22)), Image.Resampling.LANCZOS))

    # Replace clam's square field and boxed arrow with a rounded field and an inline chevron.
    app.combo_images = (
        combo_field(LINE, FIELD), combo_field(OUTLINE, FIELD), combo_field(LINE, CARD),
        chevron(MUTED, FIELD), chevron(JADE, FIELD), chevron(DISABLED, CARD),
    )
    plain, lit, off, arrow, arrow_lit, arrow_off = app.combo_images
    style.element_create(
        "Round.field", "image", plain, ("disabled", off), ("focus", lit), ("hover", lit),
        ("pressed", lit), border=px(8), sticky="nswe",
    )
    style.element_create(
        "Round.chevron", "image", arrow, ("disabled", arrow_off), ("focus", arrow_lit), ("hover", arrow_lit),
        ("pressed", arrow_lit), sticky="",
    )
    style.layout("TCombobox", [("Round.field", {"sticky": "nswe", "children": [
        ("Round.chevron", {"side": "right", "sticky": ""}),
        ("Combobox.padding", {"sticky": "nswe", "children": [("Combobox.textarea", {"sticky": "nswe"})]}),
    ]})])
    style.configure("TCombobox", padding=(px(11), px(7), px(6), px(7)))
    style.configure("ComboboxPopdownFrame", relief="solid", borderwidth=1, bordercolor=OUTLINE,
                    lightcolor=OUTLINE, darkcolor=OUTLINE, background=FIELD)

    def decorate(widget, name, color):
        widget.symbol = icon(name, color)
        widget.configure(image=widget.symbol, compound="left")

    def button(parent, title, command, primary=False, *, symbol=None, quiet=False):
        base = JADE if primary else parent["bg"] if quiet else RAISED
        color = BG if primary else MUTED if quiet else INK
        if symbol == "stop":
            base, color = DANGER_BG, DANGER
        elif symbol == "signal":
            color = JADE
        b = tk.Button(
            parent,
            text=title,
            command=command,
            font=font(13 if quiet else 15, "normal" if quiet else "bold"),
            relief="flat",
            bd=0,
            bg=base,
            fg=color,
            disabledforeground=DISABLED,
            activebackground=JADE_HOVER if primary else PRESSED,
            activeforeground=BG if primary else INK,
            cursor="hand2",
            padx=px(8),
            pady=px(3 if quiet else 10),
            takefocus=True,
        )
        b.base, b.hover, b.symbol_name = base, JADE_HOVER if primary else HOVER, symbol
        if symbol:
            decorate(b, symbol, color)
        b.bind("<Enter>", lambda _: b.configure(bg=b.hover) if b["state"] == "normal" else None)
        b.bind("<Leave>", lambda _: b.configure(bg=b.base))
        return b

    def text_link(parent, title, command, *, symbol=None):
        """Inline text action: jade text that brightens on hover, no fill."""
        b = button(parent, title, command, quiet=True)
        b.configure(fg=JADE, activeforeground=JADE_HOVER, activebackground=parent["bg"], font=font(13),
                    pady=0, padx=px(2))
        b.hover = b.base
        if symbol:
            b.symbol_name = symbol
            decorate(b, symbol, JADE)
            b.configure(compound="left")
        b.bind("<Enter>", lambda _: b.configure(fg=JADE_HOVER) if b["state"] == "normal" else None, add="+")
        b.bind("<Leave>", lambda _: b.configure(fg=JADE), add="+")
        return b

    def outline(parent, title, command, *, symbol=None, **pack):
        """Secondary full-width action: a 1px frame on the card instead of a filled slab.

        tk.Button ignores highlight colours on Windows, so a LINE-coloured frame draws the border.
        """
        border = tk.Frame(parent, bg=LINE)
        border.pack(fill="x", **pack)
        b = button(border, title, command, symbol=symbol)
        b.base, b.hover = parent["bg"], FIELD
        b.configure(bg=b.base, font=font(14), pady=px(8), activebackground=FIELD)
        b.pack(fill="x", padx=1, pady=1)
        b.bind("<Enter>", lambda _: border.configure(bg=OUTLINE) if b["state"] == "normal" else None, add="+")
        b.bind("<Leave>", lambda _: border.configure(bg=LINE), add="+")
        return b

    def heading(parent, title, note=""):
        """Section title with an optional muted note on the right."""
        row = tk.Frame(parent, bg=parent["bg"])
        row.pack(fill="x")
        label(row, title, INK, 15, "bold").pack(side="left")
        if note:
            label(row, note, FAINT, 12).pack(side="right")
        return row

    def emphasize(b, primary):
        """Restyle a filled footer button as the primary or secondary action."""
        b.base, b.hover = (JADE, JADE_HOVER) if primary else (RAISED, HOVER)
        color = BG if primary else INK
        b.configure(bg=b.base, fg=color, activebackground=JADE_HOVER if primary else PRESSED,
                    activeforeground=color)
        decorate(b, b.symbol_name, color)

    app.configure(bg=BG)
    app.geometry(f"{px(1010)}x{px(640)}")
    right = tk.Frame(app, bg=CARD, padx=px(26), pady=px(24), width=px(426))
    right.pack(side="right", fill="y")
    right.pack_propagate(False)
    tk.Frame(app, bg=LINE, width=1).pack(side="right", fill="y")
    left = tk.Frame(app, bg=BG)
    left.pack(side="left", expand=True, fill="both")
    with Image.open(assets(ROOT) / "public/hero.png") as im:
        art = im.copy()
    with Image.open(assets(ROOT) / "public/hero-compact.png") as im:
        compact_art = im.copy()
    banner = tk.Label(left, bg=BG, bd=0, highlightthickness=0)
    banner.pack(fill="x")
    banner.compact = False

    def fit_banner(*_):
        w, h = left.winfo_width(), left.winfo_height()
        if w < 2 or h < 2:
            return
        source = compact_art if banner.compact else art
        height = max(1, round(w * source.height / source.width))
        if not banner.compact:
            height = min(height, round(h * 0.4))
        size = (w, height, banner.compact)
        if size == getattr(banner, "art_size", None):
            return
        banner.art_size = size
        if not banner.compact:
            band = height * art.width / w
            top = min(max(art.height * 0.49 - band / 2, 0), art.height - band)
            source = art.crop((0, round(top), art.width, round(top + band)))
        banner.image = ImageTk.PhotoImage(source.resize((w, height), Image.Resampling.LANCZOS))
        banner.configure(image=banner.image)

    def compact_banner(compact):
        banner.compact = compact
        fit_banner()

    left.bind("<Configure>", fit_banner)

    def section(parent, title, symbol):
        row = tk.Frame(parent, bg=parent["bg"])
        row.pack(fill="x")
        mark = label(row, "")
        decorate(mark, symbol, JADE)
        mark.pack(side="left", padx=(0, px(8)))
        label(row, title, INK, 17, "bold").pack(side="left")
        return row

    body = tk.Frame(left, bg=BG)
    body.pack(fill="both", expand=True, padx=px(26), pady=px(22))
    head = section(body, "运行日志", "log")
    status = label(head, "就绪", JADE, 12)
    status.configure(bg=JADE_BG, padx=px(8), pady=px(2))
    status.pack(side="left", padx=px(12))
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    board = tk.Frame(body, bg=CARD, padx=px(14), pady=px(10))
    board.pack(fill="x", pady=(px(14), 0))
    facts = {}
    for i, (key, title) in enumerate(
        (("round", "回合"), ("funds", "资金"), ("band", "指挥官"), ("bond", "主盟约"))
    ):
        board.columnconfigure(i, weight=1, uniform="fact")
        label(board, title, MUTED, 12).grid(row=0, column=i, sticky="w", padx=(0, px(18)))
        facts[key] = label(board, "—", FAINT, 15, "bold")
        facts[key].grid(row=1, column=i, sticky="w", padx=(0, px(18)))
    enemy_row = tk.Frame(board, bg=CARD)
    enemy_row.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(px(8), 0))
    label(enemy_row, "敌情", MUTED, 12).pack(side="left", anchor="n", padx=(0, px(10)))
    facts["enemies"] = label(enemy_row, "—", FAINT, 13, justify="left")
    facts["enemies"].pack(side="left", fill="x", expand=True)
    enemy_row.bind("<Configure>", lambda e: facts["enemies"].configure(wraplength=max(e.width - px(48), 1)))
    shown_round = None

    def show_status(update):
        nonlocal shown_round
        for key, value in update.items():
            facts[key].configure(text="—" if value is None else str(value), fg=FAINT if value is None else INK)
        if update.get("round") is not None and update["round"] != shown_round:
            shown_round = update["round"]
            log(f"第 {shown_round} 回合", "round", "")
        elif "round" in update and update["round"] is None:
            shown_round = None

    def reset_status():
        show_status(dict.fromkeys(facts))

    tk.Frame(body, bg=LINE, height=1).pack(fill="x", pady=px(14))
    console = tk.Text(
        body,
        bg=BG,
        fg=INK,
        relief="flat",
        bd=0,
        width=1,
        height=1,
        font=font(13),
        wrap="char",
        spacing1=px(5),
        spacing3=px(5),
        state="disabled",
        selectbackground=SELECT,
        inactiveselectbackground=FIELD,
    )
    bar = ttk.Scrollbar(body, command=console.yview)

    def scroll(first, last):
        bar.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            bar.pack_forget()
        elif not bar.winfo_manager():
            bar.pack(side="right", fill="y", before=console)

    console.configure(yscrollcommand=scroll)
    console.pack(side="left", fill="both", expand=True)
    console.tag_configure("time", foreground="#8798a6", font=("Consolas", -px(13)))
    console.configure(tabs=(px(84),))
    console.tag_configure("hint", foreground=MUTED)
    console.tag_configure("accent", foreground=JADE)
    console.tag_configure("error", foreground=DANGER)
    console.tag_configure("round", foreground=JADE, font=font(13, "bold"), spacing1=px(14))

    def log(line, tag=None, caption=None):
        from time import strftime

        console.configure(state="normal")
        if tag == "round":
            console.insert("end", f"── {line} ──\n", "round")
            line = None
        else:
            console.insert("end", (caption or strftime("%H:%M:%S")) + "\t", "hint" if caption else "time")
        if not tag and line.startswith(("STOP:", "Traceback", "harness startup:")):
            tag = "error"
        if line is not None:
            console.insert("end", line.rstrip() + "\n", tag or "")
        if int(console.index("end").split(".")[0]) > 450:
            console.delete("1.0", "80.0")
        console.see("end")
        console.configure(state="disabled")

    controls = []

    nav = tk.Frame(right, bg=CARD)
    nav.pack(fill="x")
    pages = tk.Frame(right, bg=CARD)
    pages.pack(fill="both", expand=True, pady=(px(24), 0))
    devices, service, prefs = (tk.Frame(pages, bg=CARD) for _ in range(3))
    # The match page grows with the room options. Scroll it instead of clipping the lower controls.
    game_view = tk.Frame(pages, bg=CARD)
    game_canvas = tk.Canvas(game_view, bg=CARD, highlightthickness=0, bd=0)
    game_bar = ttk.Scrollbar(game_view, orient="vertical", command=game_canvas.yview)
    game = tk.Frame(game_canvas, bg=CARD)
    game_window = game_canvas.create_window((0, 0), window=game, anchor="nw")
    game_canvas.configure(yscrollcommand=game_bar.set)
    game_canvas.pack(side="left", fill="both", expand=True)

    def fit_game(_=None):
        width, height = game_canvas.winfo_width(), game.winfo_reqheight()
        game_canvas.itemconfigure(game_window, width=width)
        game_canvas.configure(scrollregion=(0, 0, width, height))
        if height > game_canvas.winfo_height() > 1:
            game_bar.pack(side="right", fill="y", padx=(px(6), 0))
        elif game_bar.winfo_manager():
            game_bar.pack_forget()
            game_canvas.yview_moveto(0)

    def wheel_game(event):
        if game_bar.winfo_manager() and str(event.widget).startswith(str(game_view)):
            game_canvas.yview_scroll(-int(event.delta / 120) * 2, "units")

    game.bind("<Configure>", fit_game)
    game_canvas.bind("<Configure>", fit_game)
    app.bind_all("<MouseWheel>", wheel_game, add="+")
    tabs = {}

    def show(page):
        for panel, (tab, underline) in tabs.items():
            selected = panel is page
            tab.configure(fg=JADE if selected else MUTED)
            decorate(tab, tab.symbol_name, JADE if selected else MUTED)
            underline.configure(bg=JADE if selected else LINE)
            (game_view if panel is game else panel).pack_forget()
        (game_view if page is game else page).pack(fill="both", expand=True)

    for i, (page, title, symbol) in enumerate(
        (
            (game, "对局", "play"),
            (devices, "设备", "link"),
            (service, "MCP", "MCP"),
            (prefs, "设置", "settings"),
        )
    ):
        nav.columnconfigure(i, weight=1, uniform="tab")
        tab = button(nav, title, lambda panel=page: show(panel), quiet=True)
        tab.configure(font=font(15, "bold"), pady=px(9))
        tab.symbol_name = symbol
        tab.grid(row=0, column=i, sticky="ew")
        underline = tk.Frame(nav, height=px(2))
        underline.grid(row=1, column=i, sticky="ew")
        tabs[page] = tab, underline
    show(game)

    def options(parent, title, value, choices, *, rows=1, tiles=False, wrap=False):
        columns = (len(choices) + rows - 1) // rows
        label(parent, title, INK, 15, "bold").pack(fill="x")
        group = tk.Frame(parent, bg=CARD, height=px(74 if tiles else 46 * rows))
        group.pack(fill="x", pady=(px(7), px(12 if parent is game else 17)))
        group.grid_propagate(False)
        for index in range(rows):
            group.rowconfigure(index, weight=1, uniform="row")
        var = tk.StringVar(value=value)
        items = []
        for i, name in enumerate(choices):
            group.columnconfigure(i % columns, weight=1, uniform="choice")
            b = tk.Radiobutton(
                group,
                text=name.replace(" ", "\n") if wrap and len(name) > 8 else name,
                variable=var,
                value=name,
                indicatoron=False,
                font=font(13),
                justify="center",
                fg=MUTED,
                bg=FIELD,
                selectcolor="#1a403e",
                activebackground=HOVER,
                activeforeground=INK,
                relief="flat",
                offrelief="flat",
                bd=0,
                pady=0,
                padx=px(4),
                disabledforeground=DISABLED,
                cursor="hand2",
                takefocus=True,
            )
            b.grid(
                row=i // columns,
                column=i % columns,
                sticky="nsew",
                padx=(px(7) if i % columns else 0, 0),
                pady=(px(6) if i >= columns else 0, 0),
            )
            items.append(b)
            controls.append(b)
        tick = icon("check", JADE)

        def update(*_):
            for b in items:
                selected = b["value"] == var.get()
                color = JADE if selected else MUTED
                symbol = b["value"] if b["value"] in ("Lifted", "Strong", "MCP") else "Strong"
                b.symbol = icon(symbol, color, 25) if tiles else tick if selected else ""
                b.configure(
                    fg=color,
                    image=b.symbol,
                    compound="top" if tiles else "left",
                    font=font(13 if tiles and len(items) > 4 else 14, "bold" if selected else "normal"),
                    highlightthickness=1,
                    highlightbackground="#388d7d" if selected else LINE,
                    highlightcolor=JADE,
                )

        var.trace_add("write", update)
        update()
        var.buttons = items
        return var

    def field(parent, title, value, browse=None, link=None, secret=False):
        if link:
            head_row = tk.Frame(parent, bg=parent["bg"])
            head_row.pack(fill="x", pady=(px(6), px(4)))
            text_link(head_row, link[0], link[1], symbol="external").pack(side="right")
            label(head_row, title).pack(side="left")
        else:
            label(parent, title).pack(fill="x", pady=(px(6), px(4)))
        row = tk.Frame(parent, bg=FIELD, highlightthickness=1, highlightbackground=LINE)
        row.pack(fill="x")
        var = tk.StringVar(value=value)
        if browse:
            b = text_link(row, "浏览", browse)
            b.pack(side="right", padx=(0, px(6)))
            controls.append(b)
        entry = tk.Entry(
            row,
            textvariable=var,
            bg=FIELD,
            fg=INK,
            insertbackground=INK,
            bd=0,
            show="•" if secret else "",
            font=("Segoe UI", -px(13)),
            disabledbackground=FIELD,
            disabledforeground=MUTED,
        )
        entry.pack(fill="x", expand=True, padx=px(10), pady=px(7))
        entry.xview_moveto(0)
        entry.bind("<FocusIn>", lambda _: row.configure(highlightbackground=OUTLINE))
        entry.bind("<FocusOut>", lambda _: row.configure(highlightbackground=LINE))
        controls.append(entry)
        return var

    def pick_root():
        folder = filedialog.askdirectory(parent=app, title="选择 MuMu 安装目录")
        if folder:
            mumu.set(folder)
            adb.set(str(Path(folder) / "nx_main/adb.exe"))

    def pick_adb():
        file = filedialog.askopenfilename(parent=app, title="选择 adb.exe", filetypes=[("ADB", "*.exe")])
        if file:
            adb.set(file)

    profiles = installed_profiles(ROOT)
    local_model = next((key for key, p in profiles.items() if Path(p.path).name == Path(live["policy"] or "").name),
                       next(iter(profiles), "MCP"))
    model = options(
        game, "决策方式（推荐 AlphaArk）" if "AlphaArk" in profiles else "决策方式",
        "MCP" if live.get("backend") == "mcp" else local_model, (*profiles, "MCP"),
        rows=2 if len(profiles) >= 5 else 1, tiles=len(profiles) < 5, wrap=True
    )

    def update_service_tab(*_):
        enabled = model.get() == "MCP"
        nav.columnconfigure(2, weight=int(enabled), uniform="tab" if enabled else "")
        for widget in tabs[service]:
            if enabled:
                widget.grid()
            else:
                widget.grid_remove()
        if not enabled and service.winfo_manager():
            show(game)

    model.trace_add("write", update_service_tab)
    update_service_tab()
    mode = options(game, "模拟模式", "联合模拟" if live["multi"] else "个人模拟", ("个人模拟", "联合模拟"))
    rooms = {"手动进房": "manual", "创建同盟": "create", "加入同盟": "join"}
    room_slot = tk.Frame(game, bg=CARD)
    room_slot.pack(fill="x")
    room_box = tk.Frame(room_slot, bg=CARD)
    room = options(room_box, "进入房间", next(k for k, v in rooms.items() if v == live.get("room", "manual")), tuple(rooms))
    key_row = tk.Frame(room_box, bg=CARD)
    alliance_key = field(key_row, "同盟密钥（每次启动输入，不会保存）", "", secret=True)
    opening_row = tk.Frame(game, bg=CARD)
    opening_row.pack(fill="x")
    opening = tk.Frame(opening_row, bg=CARD)
    opening.columnconfigure((0, 1), weight=1, uniform="opening")
    label(opening, "指挥官", INK, 15, "bold").grid(row=0, column=0, sticky="w")
    bond_title = label(opening, "主盟约", INK, 15, "bold")
    bond_title.grid(row=0, column=1, sticky="w", padx=px(4))
    commander = ttk.Combobox(opening, name="commander", state="readonly", font=font(13), width=1)
    bond = ttk.Combobox(opening, name="bond", state="readonly", font=font(13), width=1)
    commander.grid(row=1, column=0, sticky="ew", padx=(0, px(4)), pady=(px(6), 0))
    bond.grid(row=1, column=1, sticky="ew", padx=(px(4), 0), pady=(px(6), 0))
    controls.extend((commander, bond))
    loop = options(game, "运行次数", "连续开局" if live["loop"] else "仅一局", ("仅一局", "连续开局"))

    gd = load(NEWSIM_CATALOG)
    portraits = available_portraits(gd.band(key)["name"] for key in gd.band_ids())
    targets = {}
    commanders, bonds = {}, {}

    def fill(box, values, saved):
        box.configure(values=tuple(values))
        box.set(next((name for name, key in values.items() if saved in (name, key)), next(iter(values))))

    def update_bonds(event=None, saved=None):
        key = commanders.get(commander.get())
        routes = routes_for(targets, key)
        bonds.clear()
        bonds["自动"] = None
        bonds.update((gd.bond(b)["name"], b) for b in routes)
        fill(bond, bonds, saved)

    def update_opening(*_, restore=False):
        profile = profiles.get(model.get(), MCP_PROFILE)
        targets.clear()
        if mode.get() == "个人模拟":
            targets.update({k: v for k, v in profile.openings(gd).items() if gd.band(k)["name"] in portraits})
        commanders.clear()
        commanders["自动"] = None
        commanders.update((gd.band(k)["name"], k) for k in targets)
        fill(commander, commanders, live.get("commander") if restore else None)
        update_bonds(saved=live.get("bond") if restore else None)
        if targets:
            bond_title.configure(text="主盟约" if profile.primary else "保留盟约")
            opening.pack(fill="x", pady=(0, px(12)))
        else:
            opening.pack_forget()

    commander.bind("<<ComboboxSelected>>", update_bonds)
    for var in (model, mode):
        var.trace_add("write", update_opening)
    update_opening(restore=True)

    switches = tk.Frame(prefs, bg=prefs["bg"])
    switches.pack(fill="x")
    switches.columnconfigure((0, 1), weight=1, uniform="switch")
    halves = [tk.Frame(switches, bg=prefs["bg"]) for _ in range(2)]
    halves[0].grid(row=0, column=0, sticky="ew", padx=(0, px(6)))
    halves[1].grid(row=0, column=1, sticky="ew", padx=(px(6), 0))
    overlay = options(
        halves[0], "识别叠层", "开启" if live.get("recognition_overlay", False) else "关闭", ("关闭", "开启")
    )
    record = options(
        halves[1], "观战采集", "开启" if live.get("observe_record", False) else "关闭", ("关闭", "开启")
    )
    try:
        version = f"当前 {local_version()}"
    except (OSError, KeyError, ValueError):
        version = ""
    heading(prefs, "更新", version)
    try:
        saved_token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        saved_token = ""
    github_token_var = field(
        prefs,
        "GitHub Token（可选，CNB 不可用时避免限流）",
        saved_token,
        link=("生成 Token", lambda: webbrowser.open("https://github.com/settings/personal-access-tokens/new")),
    )
    update_button = outline(prefs, "检查更新", lambda: check_update(True), symbol="refresh", pady=(px(10), px(20)))
    controls.append(update_button)
    heading(prefs, "日志", "logs/")
    outline(prefs, "打开日志目录", lambda: os.startfile(logs), symbol="folder", pady=(px(8), 0))

    bridge = None

    def agent_bridge():
        nonlocal bridge
        if bridge is None:
            from tools.agent_bridge import Bridge

            bridge = Bridge(SETTINGS.with_name("agent-session.json"))
        return bridge

    def copy_prompt():
        try:
            text = agent_bridge().prompt()
            app.clipboard_clear()
            app.clipboard_append(text)
        except OSError as exc:
            log(f"无法启动本机 Agent 服务 · {exc}", "error")
            return
        except tk.TclError:
            log("剪贴板不可用，请稍后再试。", "error")
            return
        log("已复制 Prompt，请发给 Agent。", "accent")

    label(service, "让 Agent 接管对局", INK, 17, "bold").pack(fill="x", pady=(px(6), px(10)))
    for step in ("1   点击「继续对局」或「开始新局」。", "2   复制 Prompt 发给 Agent，接管当前对局。"):
        label(service, step, INK, 14).pack(fill="x", pady=px(4))
    button(service, "复制 Prompt", copy_prompt, True).pack(fill="x", pady=px(16))
    agent_status = label(service, "可先启动对局，再连接 Agent", JADE)
    agent_status.pack(fill="x", pady=(0, px(6)))
    desktop = "Win32（实验）"
    mod = "ModAVD Extras"
    selected = {"win32": desktop, "modavd": mod}.get(
        device.get("controller"), "MuMu" if live["use_mumu"] else "ADB"
    )
    transport = options(devices, "连接方式", selected, ("MuMu", "ADB", mod, desktop), rows=2)

    def update_room(*_):
        # Room navigation is Win32-only for now; other transports keep the manual flow.
        if mode.get() == "联合模拟" and transport.get() == desktop:
            room_box.pack(fill="x")
            key_row.pack(fill="x") if room.get() == "加入同盟" else key_row.pack_forget()
        else:
            room_box.pack_forget()

    for var in (mode, room, transport):
        var.trace_add("write", update_room)
    update_room()
    panel = tk.Frame(devices, bg=CARD)
    panel.pack(fill="x")
    android = tk.Frame(panel, bg=CARD)
    auto_row = tk.Frame(android, bg=CARD)
    manual = tk.Frame(android, bg=CARD)
    roots = tk.Frame(manual, bg=CARD)
    roots.pack(fill="x")
    mumu_row = tk.Frame(roots, bg=CARD)
    mod_row = tk.Frame(roots, bg=CARD)

    def pick_mod():
        folder = filedialog.askdirectory(parent=app, title="选择 ModAVD 安装目录")
        if folder:
            modavd.set(folder)

    mumu = field(mumu_row, "MuMu 安装目录", device["mumu"], pick_root)
    modavd = field(mod_row, "ModAVD 安装目录（包含 extras 文件夹）", device.get("modavd") or "", pick_mod)
    adb = field(manual, "ADB 程序", device["adb"], pick_adb)
    address = field(manual, "实例地址或 ADB 序列号", device["address"])
    found = ttk.Combobox(auto_row, state="readonly", font=font(13), width=1)
    discovered = {}
    scans = queue.Queue()
    scan_id = 0

    def show_manual(expanded):
        manual.pack_forget()
        manual_button.pack_forget()
        if discovered and transport.get() != desktop:
            manual_button.configure(text="收起配置" if expanded else "手动配置")
            manual_button.pack(anchor="e", pady=(px(4), 0))
        if expanded:
            manual.pack(fill="x")

    manual_button = text_link(android, "手动配置", lambda: show_manual(not manual.winfo_manager()))
    controls.append(manual_button)

    def pick_device(*_):
        choice = discovered.get(found.get())
        if choice:
            address.set(choice[0])
            adb.set(choice[1])
            if transport.get() == mod and choice[2]:
                modavd.set(choice[2])
            if transport.get() == "MuMu":
                mumu.set(choice[3])
            show_manual(False)

    def search_adb():
        from tools.adb_discovery import scan

        nonlocal scan_id
        if "--smoke" in sys.argv:
            return  # The smoke test closes at once, and a scan process would keep its folder open.
        scan_id += 1
        current = scan_id
        previous = (adb.get(), address.get(), modavd.get(), mumu.get())
        found.configure(values=())
        found.set("正在搜索设备…")
        discovered.clear()
        show_manual(False)
        search_button.configure(state="disabled")

        def run_scan():
            try:
                results = scan(ROOT, previous[0])
            except (OSError, ValueError, IndexError, subprocess.SubprocessError):
                results = None
            scans.put((current, previous, results))

        threading.Thread(target=run_scan, daemon=True).start()

    def scan_results():
        while not scans.empty():
            current, previous, results = scans.get_nowait()
            if current != scan_id or transport.get() == desktop:
                continue
            if proc:
                found.set("运行期间暂停搜索")
                continue
            search_button.configure(state="normal")
            if not results:
                found.set("搜索失败，可手动填写" if results is None else "未发现设备，可手动填写")
                show_manual(True)
                continue
            for serial, (name, path, root, mumu_root) in results.items():
                if transport.get() == mod and not root or transport.get() == "MuMu" and not mumu_root:
                    continue
                discovered[f"{serial}  ·  {name}"] = (serial, path, root, mumu_root)
            if not discovered:
                found.set("未发现设备，可手动填写")
                show_manual(True)
                continue
            found.configure(values=list(discovered))
            found.set("请选择设备")
            if previous != (adb.get(), address.get(), modavd.get(), mumu.get()):
                show_manual(True)
                continue
            show_manual(False)
            for title, (serial, *_) in discovered.items():
                if len(discovered) == 1 or serial == previous[1]:
                    found.set(title)
                    pick_device()
                    break

    def capsule(fill, outline):
        from PIL import ImageDraw

        size = px(34)
        image = Image.new("RGB", (size * 4, size * 4), CARD)
        ImageDraw.Draw(image).rounded_rectangle(
            (2, 2, size * 4 - 3, size * 4 - 3), radius=size * 2, fill=fill, outline=outline, width=4
        )
        return ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS))

    surfaces = (
        capsule("#193c3a", "#428f80"),
        capsule("#23564e", JADE),
        capsule("#102c2a", JADE),
        capsule("#202d36", "#364852"),
    )
    style.element_create(
        "Search.pill",
        "image",
        surfaces[0],
        ("disabled", surfaces[3]),
        ("pressed", surfaces[2]),
        ("active", surfaces[1]),
        ("focus", surfaces[1]),
        border=(px(34) // 2 - 1, 0),
        sticky="ew",
    )
    style.layout("Search.TButton", [("Search.pill", {"children": [("Button.label", {"sticky": ""})]})])
    style.configure("Search.TButton", font=font(13, "bold"), foreground=JADE, background=CARD)
    style.map("Search.TButton", background=[("", CARD)], foreground=[("disabled", MUTED), ("active", INK)])
    search_button = ttk.Button(
        auto_row,
        text="重新搜索",
        command=search_adb,
        style="Search.TButton",
        cursor="hand2",
        width=-1,
    )
    search_button.surfaces = surfaces
    search_button.icons = (icon("refresh", JADE), icon("refresh", MUTED))
    search_button.configure(
        image=(search_button.icons[0], "disabled", search_button.icons[1]), compound="left"
    )
    search_button.pack(side="right", padx=(px(9), 0))
    found.pack(side="left", fill="x", expand=True, ipady=px(5))
    found.bind("<<ComboboxSelected>>", pick_device)
    controls.extend((found, search_button))
    pc = tk.Frame(panel, bg=CARD)
    label(pc, "游戏窗口", INK).pack(fill="x", pady=(px(10), px(5)))
    row = tk.Frame(pc, bg=CARD)
    row.pack(fill="x")
    choices = {}
    target = ttk.Combobox(row, state="readonly", font=font(13), width=1)
    show_all = False

    def refresh():
        previous = choices.get(target.get())
        choices.clear()
        choices.update(windows(show_all))
        target.configure(values=list(choices))
        default = "请选择游戏窗口" if choices else "未找到游戏窗口"
        if not show_all and len(choices) == 1:
            default = next(iter(choices))
        target.set(next((name for name, token in choices.items() if token == previous), default))
        target.event_generate("<<ComboboxSelected>>")

    def toggle_windows():
        nonlocal show_all
        show_all = not show_all
        all_button.configure(text="仅游戏窗口" if show_all else "显示全部窗口")
        refresh()

    reload_button = text_link(row, "刷新", refresh, symbol="refresh")
    reload_button.pack(side="right", padx=(px(10), 0))
    target.pack(side="left", fill="x", expand=True, ipady=px(3))
    pc_tools = tk.Frame(pc, bg=CARD)
    pc_tools.pack(fill="x", pady=(px(6), px(10)))
    ipc = tk.BooleanVar(value=device.get("win32_ipc", False))
    ipc_button = tk.Checkbutton(
        pc_tools, text="IPC（开发）", padx=px(2), variable=ipc, indicatoron=False, font=font(13), bd=0, relief="flat",
        offrelief="flat", overrelief="flat", bg=CARD, fg=MUTED, selectcolor=CARD, activebackground=CARD,
        activeforeground=INK, disabledforeground=DISABLED, cursor="hand2", compound="left",
    )
    ipc_button.icons = (icon("box", MUTED, 16), icon("boxcheck", JADE, 16))
    ipc_button.configure(image=ipc_button.icons[0], selectimage=ipc_button.icons[1])
    ipc_button.pack(side="left")
    all_button = text_link(pc_tools, "显示全部窗口", toggle_windows)
    all_button.pack(side="right")
    controls.extend((reload_button, target, all_button, ipc_button))
    inputs = {"seize": "前台（推荐）", "anchored_touch": "后台触控", "window_pos": "后台（实验）"}
    win_input = options(pc, "输入方式", inputs[device.get("win32_input", "seize")], tuple(inputs.values()))
    input_hint = label(pc, "", JADE)
    input_hint.pack(fill="x")

    def update_input_hint(*_):
        input_hint.configure(text={
            inputs["seize"]: "前台会接管鼠标，运行时请勿移动，按 F12 可强制停止。",
            inputs["anchored_touch"]: "AnchoredTouch 不移动鼠标和窗口，遮挡时可能短暂置顶。",
            inputs["window_pos"]: "后台不占用鼠标，点击时游戏窗口会短暂移动。",
        }[win_input.get()])

    win_input.trace_add("write", update_input_hint)
    update_input_hint()
    label(pc, "使用 16:9 窗口模式，请勿最小化或调整大小。").pack(fill="x")

    device_profiles = {}
    active = None

    def switch(*_):
        nonlocal active
        if active:
            device_profiles[active] = adb.get(), address.get()
        active = transport.get()
        program, serial = device_profiles.get(active, (device["adb"], device["address"]))
        adb.set(program)
        address.set(serial)
        android.pack_forget()
        pc.pack_forget()
        mumu_row.pack_forget()
        mod_row.pack_forget()
        auto_row.pack_forget()
        discovered.clear()
        show_manual(False)
        if transport.get() == desktop:
            pc.pack(fill="x")
            refresh()
        else:
            auto_row.pack(fill="x")
            if transport.get() == "MuMu":
                mumu_row.pack(fill="x")
            elif transport.get() == mod:
                mod_row.pack(fill="x")
            search_adb()
            android.pack(fill="x")

    transport.trace_add("write", switch)
    switch()

    def elevated_for_win32():
        """The PC client runs elevated; Windows (UIPI) drops input and PrintWindow from a normal process."""
        if transport.get() != desktop or ipc.get() or is_admin():
            return True
        if messagebox.askyesno(
            "需要管理员权限",
            "明日方舟 PC 客户端以管理员权限运行，普通权限的启动器无法截图和点击。\n\n是否以管理员身份重新启动启动器？",
        ):
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            if relaunch_elevated():
                app.after(0, close)
                return False
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        log("Win32 需要以管理员身份运行启动器，未开始。", "error")
        return False

    def save(flag):
        # Re-read non-UI options (engine paths, HUD, recording) before every run.
        fresh = load_config()
        device, live = fresh["device"], fresh["live"]
        device.update(
            adb=adb.get().strip() or device["adb"],
            mumu=mumu.get().strip() or device["mumu"],
            address=address.get().strip(),
        )
        device["controller"] = {desktop: "win32", mod: "modavd"}.get(transport.get(), "adb")
        device["win32_input"] = next(key for key, label in inputs.items() if label == win_input.get())
        device["win32_ipc"] = ipc.get()
        device["modavd"] = modavd.get().strip() or None
        live.update(
            policy=profiles[model.get()].path if model.get() in profiles else live["policy"],
            commander=commanders.get(commander.get()),
            bond=bonds.get(bond.get()),
            multi=mode.get() == "联合模拟",
            room=rooms[room.get()] if mode.get() == "联合模拟" and transport.get() == desktop else "manual",
            loop=loop.get() == "连续开局",
            recognition_overlay=overlay.get() == "开启",
            observe_record=record.get() == "开启",
            games=1,
            restart=flag == "--new" and mode.get() == "个人模拟",
            mode="auto",
            backend="mcp" if model.get() == "MCP" else "local",
            use_mumu=transport.get() == "MuMu",
            mcp_command=None,
            mcp_url=None,
            mcp_tool="decide_action",
        )
        tmp = SETTINGS.with_suffix(".tmp")
        tmp.write_text(yaml.safe_dump(fresh, sort_keys=False, allow_unicode=True), encoding="utf8")
        tmp.replace(SETTINGS)
        return device, live

    proc = None
    idle = None
    probe_timer = None
    closing = False
    agent_error = None
    messages = queue.Queue()
    # F12 is a global hotkey: in foreground (Seize) mode the game holds focus and the mouse.
    hotkey = None
    hotkey_events = queue.Queue()
    forced = False
    watching = False

    def arm_hotkey():
        nonlocal hotkey
        from tools.hotkey import VK_F12, GlobalHotkey

        hotkey = GlobalHotkey(VK_F12, lambda: hotkey_events.put(True))
        if hotkey.start():
            log("运行中可按 F12 强制停止。")
        else:
            hotkey = None
            log("F12 监听启动失败，请用「停止」按钮结束运行。", "error")

    def disarm_hotkey():
        nonlocal hotkey
        if hotkey:
            hotkey.stop()
            hotkey = None

    def force_stop():
        nonlocal forced
        if proc is None:
            return
        if probe_timer is not None:
            cancel_probe()
            return
        forced = True
        if bridge and bridge.worker_path:
            bridge.end()
        # Kill the whole tree at once: the worker may be mid-drag and never reach a task boundary.
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)  # release a button held by a drag
        status.configure(text="正在停止")
        stop_button.configure(state="disabled", text="正在停止")
        log("已强制停止（F12），当前操作可能中断，继续对局前请检查游戏画面。", "error")
        app.deiconify()
        app.lift()
        app.focus_force()

    checking = False
    announced = None

    def check_update(manual=False):
        nonlocal checking
        if checking:
            return
        checking = True
        found = queue.Queue()
        if manual:
            TOKEN_FILE.parent.mkdir(exist_ok=True)
            TOKEN_FILE.write_text(github_token_var.get().strip(), encoding="utf-8")
        token = github_token()

        def fetch():
            try:
                from tools.updater import check

                found.put(check(local_version(), token))
            except Exception as exc:
                found.put(exc)

        def poll():
            nonlocal checking, announced
            try:
                result = found.get_nowait()
            except queue.Empty:
                app.after(200, poll)
                return
            checking = False
            if isinstance(result, Exception):
                if manual:
                    log(f"检查更新失败：{result}", "error")
                return
            release, patch = result
            if not release:
                if manual:
                    log(f"已是最新版本 {local_version()}。", "accent")
                return
            tag = release["tag_name"]
            if patch:
                restart_button.pack(side="right")
                if manual or announced != tag:
                    log(f"已下载更新 {tag}（当前 {local_version()}），点击「更新并重启」或下次启动时生效。", "accent")
            elif manual:
                log(f"发现新版本 {tag}（当前 {local_version()}），需下载完整包，下载页已在浏览器打开。", "accent")
                webbrowser.open(release["html_url"])
            elif announced != tag:
                log(f"发现新版本 {tag}（当前 {local_version()}）：{release['html_url']}", "accent")
            announced = tag

        threading.Thread(target=fetch, daemon=True).start()
        poll()

    restarting = False

    def restart_for_update():
        nonlocal restarting
        if proc:
            log("请先停止当前任务，再更新并重启。", "error")
            return
        restarting = True
        close()

    restart_button = text_link(head, "更新并重启", restart_for_update, symbol="refresh")

    def warm():
        nonlocal idle
        if not prewarm or closing or idle is not None or proc is not None:
            return
        env = os.environ.copy()
        env.pop(TARGET, None)
        try:
            idle = spawn_worker(["--warm"], env)
        except OSError as exc:
            log(f"后台预热失败，开局时将正常加载。{exc}", "error")

    def discard_idle():
        nonlocal idle
        if idle is not None:
            idle.stdin.close()
            idle.stdout.close()
            idle = None

    run_started, run_secrets = 0.0, ()

    def report_problem():
        """Bundle a match that stopped and show the user where to send it."""
        from tools import problem_report as report

        try:
            if not report.played(ROOT, run_started):
                return
            path = report.build(ROOT, version=local_version(), settings=load_config(),
                                console=console.get("1.0", "end"), since=run_started, secrets=run_secrets)
        except (OSError, ValueError, KeyError) as exc:
            log(f"问题包生成失败：{exc}", "error")
            return
        log(f"已生成问题包 {path.relative_to(ROOT)}", "accent")
        dialog = tk.Toplevel(app, bg=CARD, padx=px(22), pady=px(18))
        dialog.title("对局停机")
        dialog.transient(app)
        dialog.resizable(False, False)
        label(dialog, "问题包已生成", INK, 16, "bold").pack(fill="x")
        label(dialog, f"请把它发到 QQ 群 {report.GROUP} 或附在 GitHub Issue 里。").pack(fill="x", pady=(px(8), 0))
        label(dialog, path.name, JADE).pack(fill="x", pady=(px(4), 0))
        label(dialog, "文件只保存在本机。里面的日志和截图可能带游戏昵称、UID，发送前请检查。", DANGER).pack(
            fill="x", pady=(px(8), px(12)))

        def copy_group():
            app.clipboard_clear()
            app.clipboard_append(report.GROUP)
            log("群号已复制。")

        for title, command in (
            ("打开问题包位置", lambda: subprocess.Popen(f'explorer /select,"{path}"')),
            ("复制群号", copy_group),
            ("加入 QQ 群", lambda: webbrowser.open(report.GROUP_URL)),
            ("打开 Issues", lambda: webbrowser.open(report.ISSUES_URL)),
        ):
            button(dialog, title, command).pack(fill="x", pady=(px(6), 0))

    def finish(text, failed=False):
        nonlocal proc, probe_timer
        if bridge and bridge.worker_path:
            bridge.end((agent_error or "运行失败，请查看启动器日志。") if failed else None)
        if probe_timer is not None:
            app.after_cancel(probe_timer)
            probe_timer = None
        disarm_hotkey()
        try:
            proc.stdin.close()
        except OSError:
            pass  # the pipe is already broken after a forced kill
        proc = None
        if forced:
            text, failed = "已强制停止", True
        if closing:
            app.destroy()
            return
        for widget in controls:
            widget.configure(state="readonly" if isinstance(widget, ttk.Combobox) else "normal")
        stop_button.grid_remove()
        arrange_actions()
        compact_banner(False)
        status.configure(text=text, fg=DANGER if failed else JADE, bg=DANGER_BG if failed else JADE_BG)
        if failed and not forced:
            report_problem()
        app.after_idle(warm)
        app.after(1500, check_update)

    def cancel_probe(timeout=False):
        nonlocal messages
        # Only the read-only probe can be interrupted during native connection calls.
        # Its old pipe may still be held by a child process. Never wait for EOF here.
        if proc is None or probe_timer is None:
            return
        if proc.poll() is None:
            proc.terminate()
        messages = queue.Queue()
        if timeout:
            log("检查连接超时，请确认设备在线、游戏画面可见后重试。", "error")
        else:
            log("已取消连接检查。")
        finish("检查超时" if timeout else "已取消", timeout)

    def pump():
        nonlocal agent_error
        scan_results()
        while not hotkey_events.empty():
            hotkey_events.get_nowait()
            force_stop()
        if bridge:
            if bridge.ended:
                hint = "对局已结束，再次复制 Prompt 可重新连接"
            elif bridge.connected:
                hint = "Agent 已连接"
            else:
                hint = "等待 Agent 连接"
            if agent_status["text"] != hint:
                agent_status.configure(text=hint)
        for _ in range(100):
            try:
                item = messages.get_nowait()
            except queue.Empty:
                break
            if isinstance(item, dict):
                show_status(item)
                continue
            if isinstance(item, str):
                if "No saved match found" in item:
                    item = "当前模型没有可继续的存档，请检查模型选择或开始新局。"
                if bridge and bridge.worker_path and item.startswith((
                    "STOP:", "harness startup:", "ADB ", "无法启动 ADB", "设备 ", "实例地址", "请填写 ADB",
                    "当前模型没有可继续的存档", "运行停止",
                )):
                    agent_error = item[:500]
                log(item)
                continue
            item, capture_failed = item
            if capture_failed:
                log(f"进程已退出（{item}）")
                finish("设备截图失败", True)
            elif probe_timer is not None:
                finish("检查通过" if item == 0 else "连接失败", item != 0)
            else:
                log(f"进程已退出（{item}）")
                finish("已结束" if item == 0 else "运行失败", item != 0)
            if closing:
                return
        app.after(100, pump)

    def start(flag):
        nonlocal proc, probe_timer, idle, agent_error, messages, forced, watching, run_started, run_secrets
        if proc:
            return
        forced = False
        run_started, run_secrets = time.time(), ()
        watching = flag == "--observe"
        if not elevated_for_win32():
            return
        agent_error = None
        try:
            env = os.environ.copy()
            env.pop(TARGET, None)
            if transport.get() == desktop:
                if target.get() not in choices:
                    show(devices)
                    raise ValueError("请选择游戏窗口。若未找到，请先打开游戏，再点击刷新。")
                env[TARGET] = choices[target.get()]
            else:
                if discovered and found.get() not in discovered and not manual.winfo_manager():
                    show(devices)
                    raise ValueError("请选择设备或展开手动配置。")
                if not Path(adb.get().strip()).is_file():
                    show(devices)
                    show_manual(True)
                    raise ValueError("请选择有效的 adb.exe。")
                if not address.get().strip():
                    show(devices)
                    show_manual(True)
                    raise ValueError("请填写实例地址或 ADB 序列号。")
                if transport.get() == "MuMu" and not (
                    mumu.get().strip() and Path(mumu.get().strip()).is_dir()
                ):
                    show(devices)
                    show_manual(True)
                    raise ValueError("请填写 MuMu 安装目录。")
                if (
                    transport.get() == mod
                    and not (Path(modavd.get().strip()) / "extras/modavd_extras.dll").is_file()
                ):
                    show(devices)
                    show_manual(True)
                    raise ValueError("请指定含 extras/modavd_extras.dll 的 ModAVD 安装目录。")
            playing = flag in ("--new", "--attach", "--resume")  # Observing reads the screen only: no model or Agent.
            use_agent = playing and model.get() == "MCP"
            device, live = save(flag)
            alliance = alliance_key.get().strip().lower() if playing and live["room"] == "join" else ""
            if live["room"] == "join" and playing and not re.fullmatch(r"[0-9a-z]{6,32}", alliance):
                show(game)
                raise ValueError("请填写同盟密钥（小写字母和数字）。")
            if playing and live["backend"] == "local" and not (ROOT / live["policy"]).is_file():
                raise ValueError("没有找到所选模型，请检查压缩包是否已完整解压。")
            run_secrets = (alliance,)
            agent_url = agent_bridge().start() if use_agent else None
            stage = [attach_stage.get()] if flag == "--attach" and attach_stage.current() > 0 else []
            if flag != "--probe" and idle is not None:
                if idle.poll() is None:
                    try:
                        idle.stdin.write(json.dumps([flag, env.get(TARGET), agent_url, *stage,
                                                     *([{"alliance_key": alliance}] if alliance else [])]) + "\n")
                        idle.stdin.flush()
                        proc, idle = idle, None
                    except OSError:
                        discard_idle()
                else:
                    discard_idle()
            if proc is None:
                if agent_url:
                    env["ARK_HARNESS_AGENT_WORKER"] = agent_url
                extra = ["--attach-stage", *stage] if stage else []
                from harness.config import ALLIANCE_KEY_ENV

                if alliance:
                    env[ALLIANCE_KEY_ENV] = alliance
                else:
                    env.pop(ALLIANCE_KEY_ENV, None)  # a key from an earlier run must not leak into this one
                proc = spawn_worker(["--worker", "--config", SETTINGS, flag, *extra], env)
        except (ValueError, OSError) as exc:
            if bridge and bridge.worker_path:
                bridge.end()
            log(str(exc), "error")
            return str(exc)
        for widget in controls:
            widget.configure(state="disabled")
        launch.grid_remove()
        resume.grid_remove()
        attach.grid_remove()
        attach_stage.grid_remove()
        attach_stage.current(0)
        stop_button.grid()
        if flag == "--probe":
            probe_timer = app.after(PROBE_TIMEOUT_MS, cancel_probe, True)
        else:
            reset_status()
            compact_banner(True)
        stop_button.configure(state="normal", text="取消检查" if flag == "--probe" else "停止")
        status.configure(text={"--probe": "检查连接中", "--observe": "观战中"}.get(flag, "运行中"), fg=JADE, bg=JADE_BG)
        destination = "Win32" if TARGET in env else device["address"]
        if flag == "--probe":
            log(f"正在检查连接  ·  {destination}")
        elif flag == "--observe":
            log(f"正在观战  ·  {destination}  ·  只截图识别，不会操作游戏", "accent")
        else:
            action = {"--new": "正在开始新局", "--attach": "正在接管当前局"}.get(flag, "正在继续对局")
            log(f"{action}  ·  {model.get()}  ·  {mode.get()}  ·  {destination}", "accent")
            if use_agent and not bridge.connected:
                show(service)
                log("等待 Agent 接管。请复制 MCP 页的 Prompt 发给 Agent。", "accent")
        messages = queue.Queue()
        if flag != "--probe":
            arm_hotkey()
        threading.Thread(target=monitor_worker, args=(proc, messages, dev, flag == "--probe"), daemon=True).start()

    def stop():
        if probe_timer is not None:
            cancel_probe()
            return
        if proc and proc.poll() is None:
            if bridge and bridge.worker_path:
                bridge.end()
            try:
                proc.stdin.write("stop\n")
                proc.stdin.flush()
            except OSError:
                pass
            status.configure(text="正在停止")
            stop_button.configure(state="disabled", text="正在停止")
            log("正在停止观战。" if watching else "等待当前任务结束，请勿手动移动干员。")

    def close():
        nonlocal closing
        discard_idle()
        if proc:
            closing = True
            stop()
        else:
            app.destroy()

    actions = tk.Frame(right, bg=CARD)
    actions.pack(side="bottom", fill="x")
    actions.columnconfigure(0, weight=2, uniform="actions")
    actions.columnconfigure(1, weight=3, uniform="actions")
    launch = button(actions, "开始新局", lambda: start("--new"), symbol="play")
    resume = button(actions, "继续对局", lambda: start("--resume"), symbol="resume")
    attach = button(actions, "接管当前局", lambda: start("--attach"))
    maps = sorted(key.split("_")[-1].upper() for key in gd.raw["stages"] if key.startswith("act3autochess_m"))
    attach_stage = ttk.Combobox(actions, state="readonly", font=font(13), width=1, values=["自动识图", *maps])
    attach_stage.current(0)
    controls.extend((resume, launch, attach, attach_stage))
    stop_button = button(actions, "停止", stop, symbol="stop")
    stop_button.grid(row=0, column=0, columnspan=2, sticky="ew")
    stop_button.grid_remove()

    def arrange_actions(*_):
        # With an unfinished match, resuming is the safe default: a new solo run abandons it.
        if proc:
            return
        try:
            saved = saved_match(profiles.get(model.get()), mode.get() == "联合模拟")
        except (OSError, ValueError, KeyError):
            saved = True
        attach_stage.grid(row=1, column=0, sticky="ew", padx=(0, px(9)), pady=(px(6), 0))
        attach.grid(row=1, column=1, sticky="ew", pady=(px(6), 0))
        emphasize(launch, not saved)
        emphasize(resume, saved)
        if saved:
            launch.grid(row=0, column=0, columnspan=1, sticky="ew", padx=(0, px(9)))
            resume.grid(row=0, column=1, sticky="ew")
        else:
            launch.grid(row=0, column=0, columnspan=2, sticky="ew", padx=0)
            resume.grid_remove()

    for var in (model, mode):
        var.trace_add("write", arrange_actions)
    arrange_actions()
    connection = tk.Frame(right, bg=CARD)
    # Reserve the footer before letting the current page use the remaining space.
    actions.pack_configure(before=pages)
    connection.pack(side="bottom", fill="x", before=pages, pady=(0, px(18)))
    tk.Frame(connection, bg=LINE, height=1).pack(fill="x", pady=(0, px(14)))
    probe = text_link(connection, "检查连接", lambda: start("--probe"), symbol="signal")
    probe.pack(side="right")
    watch = text_link(connection, "观战", lambda: start("--observe"), symbol="eye")
    watch.pack(side="right", padx=(0, px(12)))
    controls.extend((probe, watch))
    summary = label(connection, "", INK, 14, "bold")
    summary.pack(fill="x")
    destination = label(connection, "", MUTED, 13)
    destination.pack(fill="x")

    def summarize(*_):
        summary.configure(text=f"{model.get()}  /  {transport.get()}")
        destination.configure(
            text=target.get() if transport.get() == desktop else address.get() or "请在设备页填写实例地址"
        )

    for var in (transport, model, address):
        var.trace_add("write", summarize)
    target.bind("<<ComboboxSelected>>", summarize)
    summarize()
    log("启动器已就绪。首次使用请在设备页配置连接。", "accent")
    log("模拟器请使用 16:9 横屏，画面会自动缩放至 1280 × 720。", "hint", "设备")
    app.attributes("-alpha", 0)
    app.deiconify()
    app.update()
    # Use a dark title bar where Windows supports it.
    title_dark = ctypes.c_int(1)
    hwnd = ctypes.windll.user32.GetParent(app.winfo_id())
    ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(title_dark), ctypes.sizeof(title_dark))
    app.minsize(px(1010), px(650))
    app.protocol("WM_DELETE_WINDOW", close)
    pump()
    if "--smoke" in sys.argv:
        app.update()
        assert model.get() in (*profiles, "MCP") and actions.winfo_height() >= actions.winfo_reqheight()
        app.destroy()
    else:
        app.attributes("-alpha", 1)
        app.after_idle(warm)
        app.after(3000, check_update)
        try:
            app.mainloop()
        finally:
            discard_idle()
            if bridge:
                bridge.close()
            lock.close()
    if restarting:
        from tools.bootstrap import RESTART

        return RESTART


if __name__ == "__main__":
    if sys.argv[1:2] == ["--warm"]:
        warm_worker()
    elif sys.argv[1:2] == ["--worker"]:
        del sys.argv[1]
        worker(os.environ.pop("ARK_HARNESS_AGENT_WORKER", None))
    else:
        sys.exit(run_gui() or 0)
