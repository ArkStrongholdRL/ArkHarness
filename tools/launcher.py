"""Windows desktop launcher and console-free live worker."""

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / "config/launcher.yaml"
MODELS = {"Lifted": "models/lifted/lifted.pt", "Strong": "models/strong/distill_run02_abyss_best.pt"}
BG, CARD, FIELD, LINE, INK, MUTED, JADE = (
    "#0d131a",
    "#151e27",
    "#0d151d",
    "#29343f",
    "#edf3f6",
    "#a8b7c6",
    "#62e5c5",
)


def worker():
    from harness.launch import parse_launch

    launch = parse_launch(live=True)
    stopped = threading.Event()

    def listen():
        os.read(sys.stdin.fileno(), 1)
        stopped.set()

    threading.Thread(target=listen, daemon=True).start()
    from harness.live import main

    main(launch=launch, stop_event=stopped)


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
    source = SETTINGS if saved else ROOT / "config.yaml"
    cfg = yaml.safe_load(source.read_text(encoding="utf-8-sig"))
    d = cfg["device"]
    d["mumu"] = find_mumu(d["mumu"] if saved else "") or d["mumu"]
    bundled = Path(d["mumu"]) / "nx_main/adb.exe"
    if not Path(d["adb"]).is_file() or (not saved and bundled.is_file()):
        d["adb"] = str(bundled)
    return cfg


def run_gui():
    import ctypes
    import msvcrt
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    from PIL import Image, ImageTk

    from harness.screen.win32 import TARGET, windows

    ctypes.windll.user32.SetProcessDPIAware()
    app = tk.Tk()
    app.withdraw()
    app.title("ArkHarness  ·  卫戍协议")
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
    style.configure("TCombobox", padding=px(5), arrowcolor=JADE, arrowsize=px(14))
    for prop, color in (
        ("fieldbackground", FIELD),
        ("background", FIELD),
        ("foreground", INK),
        ("selectbackground", FIELD),
        ("selectforeground", INK),
        ("bordercolor", LINE),
        ("lightcolor", FIELD),
        ("darkcolor", FIELD),
    ):
        style.map("TCombobox", **{prop: [("readonly", color)]})
    app.option_add("*TCombobox*Listbox.background", FIELD)
    app.option_add("*TCombobox*Listbox.foreground", INK)
    app.option_add("*TCombobox*Listbox.selectBackground", "#22584f")
    app.option_add("*TCombobox*Listbox.font", font(13))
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

    def icon(name, color):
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
        elif name == "signal":
            for i in range(4):
                line((4 + i * 5, 20), (4 + i * 5, 16 - i * 4))
        return ImageTk.PhotoImage(image.resize((px(18), px(18)), Image.Resampling.LANCZOS))

    def decorate(widget, name, color):
        widget.symbol = icon(name, color)
        widget.configure(image=widget.symbol, compound="left")

    def button(parent, title, command, primary=False, *, symbol=None, quiet=False):
        base = JADE if primary else parent["bg"] if quiet else "#28333e"
        color = BG if primary else MUTED if quiet else INK
        if symbol == "stop":
            base, color = "#482d2e", "#ffad96"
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
            disabledforeground="#677580",
            activebackground="#9df5e2",
            activeforeground=BG,
            cursor="hand2",
            padx=px(8),
            pady=px(3 if quiet else 10),
            takefocus=True,
        )
        if symbol:
            decorate(b, symbol, color)
        b.bind(
            "<Enter>",
            lambda _: b.configure(bg="#9df5e2" if primary else "#334451") if b["state"] == "normal" else None,
        )
        b.bind("<Leave>", lambda _: b.configure(bg=base))
        return b

    app.configure(bg=BG)
    app.geometry(f"{px(1010)}x{px(640)}")
    right = tk.Frame(app, bg=CARD, padx=px(26), pady=px(24), width=px(414))
    right.pack(side="right", fill="y")
    right.pack_propagate(False)
    tk.Frame(app, bg=LINE, width=1).pack(side="right", fill="y")
    left = tk.Frame(app, bg=BG)
    left.pack(side="left", expand=True, fill="both")
    with Image.open(ROOT / "public/hero.png") as im:
        art = im.copy()
    banner = tk.Label(left, bg=BG, bd=0, highlightthickness=0)
    banner.pack(fill="x")

    def fit_banner(event):
        w = min(event.width, int(event.height * 1.26))
        if w < 2 or w == getattr(banner, "art_width", 0):
            return
        banner.art_width = w
        banner.image = ImageTk.PhotoImage(
            art.resize((w, round(w * art.height / art.width)), Image.Resampling.LANCZOS)
        )
        banner.configure(image=banner.image)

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
    status.configure(bg="#16342f", padx=px(8), pady=px(2))
    status.pack(side="left", padx=px(12))
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    button(head, "打开目录", lambda: os.startfile(logs), symbol="folder", quiet=True).pack(side="right")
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
        selectbackground="#295049",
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
    console.tag_configure("error", foreground="#ffab92")

    def log(line, tag=None, caption=None):
        from time import strftime

        console.configure(state="normal")
        console.insert("end", (caption or strftime("%H:%M:%S")) + "\t", "hint" if caption else "time")
        if not tag and line.startswith(("STOP:", "Traceback", "harness startup:")):
            tag = "error"
        console.insert("end", line.rstrip() + "\n", tag or "")
        if int(console.index("end").split(".")[0]) > 450:
            console.delete("1.0", "80.0")
        console.see("end")
        console.configure(state="disabled")

    controls = []

    def options(title, value, choices):
        row = tk.Frame(right, bg=CARD, height=px(38))
        row.pack(fill="x", pady=(px(12), 0))
        row.pack_propagate(False)
        label(row, title, INK, 14).pack(side="left")
        group = tk.Frame(row, bg=FIELD, width=px(264), padx=px(3), pady=px(3))
        group.pack(side="right", fill="y")
        group.grid_propagate(False)
        group.rowconfigure(0, weight=1)
        var = tk.StringVar(value=value)
        items = []
        for i, name in enumerate(choices):
            group.columnconfigure(i, weight=1, uniform="choice")
            b = tk.Radiobutton(
                group,
                text=name,
                variable=var,
                value=name,
                indicatoron=False,
                font=font(13),
                fg=MUTED,
                bg=FIELD,
                selectcolor="#1a403e",
                activebackground="#243740",
                activeforeground=INK,
                relief="flat",
                offrelief="flat",
                bd=0,
                pady=0,
                padx=px(4),
                disabledforeground="#788894",
                cursor="hand2",
                takefocus=True,
            )
            b.grid(row=0, column=i, sticky="nsew")
            items.append(b)
            controls.append(b)
        tick = icon("check", JADE)

        def update(*_):
            for b in items:
                selected = b["value"] == var.get()
                b.configure(
                    fg=JADE if selected else MUTED,
                    image=tick if selected else "",
                    compound="left",
                    font=font(13, "bold" if selected else "normal"),
                )

        var.trace_add("write", update)
        update()
        return var

    def field(title, value, browse=None):
        label(android, title).pack(fill="x", pady=(px(6), px(3)))
        row = tk.Frame(android, bg=FIELD)
        row.pack(fill="x")
        var = tk.StringVar(value=value)
        if browse:
            b = button(row, "浏览", browse, quiet=True)
            b.configure(pady=px(3))
            b.pack(side="right")
            controls.append(b)
        entry = tk.Entry(
            row,
            textvariable=var,
            bg=FIELD,
            fg=INK,
            insertbackground=INK,
            bd=0,
            font=("Segoe UI", -px(13)),
            disabledbackground=FIELD,
            disabledforeground=MUTED,
        )
        entry.pack(fill="x", expand=True, padx=px(9), pady=px(6))
        entry.xview_moveto(0)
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

    section(right, "对局设置", "settings")
    model = options(
        "决策模型",
        "Strong" if Path(live["policy"] or "").name == Path(MODELS["Strong"]).name else "Lifted",
        MODELS,
    )
    mode = options("模拟模式", "联合模拟" if live["multi"] else "个人模拟", ("个人模拟", "联合模拟"))
    loop = options("运行次数", "连续开局" if live["loop"] else "仅一局", ("仅一局", "连续开局"))
    tk.Frame(right, bg=LINE, height=1).pack(fill="x", pady=(px(20), px(15)))
    connection = section(right, "设备连接", "link")
    probe = button(connection, "检查连接", lambda: start("--probe"), symbol="signal", quiet=True)
    probe.pack(side="right")
    controls.append(probe)
    desktop = "Win32（实验）"
    transport = options(
        "连接方式", desktop if device.get("controller") == "win32" else "MuMu", ("MuMu", desktop)
    )
    panel = tk.Frame(right, bg=CARD)
    panel.pack(fill="x")
    android = tk.Frame(panel, bg=CARD)
    mumu = field("MuMu 安装目录", device["mumu"], pick_root)
    adb = field("ADB 程序", device["adb"], pick_adb)
    address = field("实例地址", device["address"])
    pc = tk.Frame(panel, bg=CARD)
    label(pc, "游戏窗口", INK).pack(fill="x", pady=(px(10), px(5)))
    row = tk.Frame(pc, bg=CARD)
    row.pack(fill="x")
    choices = {}
    target = ttk.Combobox(row, state="readonly", font=font(13), width=1)

    def refresh():
        previous = choices.get(target.get())
        choices.clear()
        choices.update(windows())
        target.configure(values=list(choices))
        target.set(next((name for name, token in choices.items() if token == previous), "请选择游戏窗口"))

    reload_button = button(row, "刷新", refresh, quiet=True)
    reload_button.pack(side="right", padx=(px(6), 0))
    target.pack(side="left", fill="x", expand=True, ipady=px(5))
    controls.extend((reload_button, target))
    label(pc, "使用 16:9 窗口模式，建议 1280 × 720。").pack(fill="x", pady=(px(12), 0))
    label(pc, "运行期间请勿最小化或调整窗口大小。").pack(fill="x")
    label(pc, "后台点击和拖拽兼容性待验证。", JADE).pack(fill="x")

    def switch(*_):
        android.pack_forget()
        pc.pack_forget()
        if transport.get() == desktop:
            pc.pack(fill="x")
            refresh()
        else:
            android.pack(fill="x")

    transport.trace_add("write", switch)
    switch()

    def save():
        device.update(adb=adb.get().strip(), mumu=mumu.get().strip(), address=address.get().strip())
        device["controller"] = "win32" if transport.get() == desktop else "adb"
        live.update(
            policy=MODELS[model.get()],
            multi=mode.get() == "联合模拟",
            loop=loop.get() == "连续开局",
            games=1,
            restart=False,
            mode="auto",
            backend="local",
        )
        tmp = SETTINGS.with_suffix(".tmp")
        tmp.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf8")
        tmp.replace(SETTINGS)

    proc = None
    closing = False
    messages = queue.Queue()

    def stream(child):
        with child.stdout:
            for line in child.stdout:
                messages.put(line)
        messages.put(child.wait())

    def pump():
        nonlocal proc
        for _ in range(100):
            try:
                item = messages.get_nowait()
            except queue.Empty:
                break
            if isinstance(item, str):
                if item.startswith("{"):
                    try:
                        row = json.loads(item)
                        if isinstance(row, dict) and "shopPortraitTemplates" in row and "adapter" in row:
                            item = f"连接成功  ·  当前界面 {row['screen']['screen']}  ·  干员模板 {row['shopPortraitTemplates']} 个"
                    except (ValueError, TypeError, KeyError):
                        pass
                if "No saved match found" in item:
                    item = "当前模型没有可继续的存档，请检查模型选择或开始新局。"
                log(item)
                continue
            proc.stdin.close()
            proc = None
            if closing:
                app.destroy()
                return
            for widget in controls:
                widget.configure(state="readonly" if widget is target else "normal")
            stop_button.grid_remove()
            launch.grid()
            status.configure(
                text="已结束" if item == 0 else "运行失败",
                fg=JADE if item == 0 else "#ffaf89",
                bg="#16342f" if item == 0 else "#482d2e",
            )
            log(f"进程已退出（{item}）")
        app.after(100, pump)

    def start(flag):
        nonlocal proc
        if proc:
            return
        try:
            env = os.environ.copy()
            env.pop(TARGET, None)
            if transport.get() == desktop:
                if target.get() not in choices:
                    raise ValueError("请选择游戏窗口。若未找到，请先打开游戏，再点击刷新。")
                env[TARGET] = choices[target.get()]
            else:
                if not Path(adb.get().strip()).is_file():
                    raise ValueError("请选择 MuMu 自带的 nx_main/adb.exe 或本机 ADB 程序。")
                if not Path(mumu.get().strip()).is_dir() or not address.get().strip():
                    raise ValueError("请填写 MuMu 安装目录和实例地址。")
            save()
            if not (ROOT / live["policy"]).is_file():
                raise ValueError("没有找到所选模型，请检查压缩包是否已完整解压。")
            python = Path(sys.executable).with_name("python.exe")
            args = [
                python,
                "-B",
                "-X",
                "utf8",
                "-u",
                "-m",
                "tools.launcher",
                "--worker",
                "--config",
                SETTINGS,
                flag,
            ]
            proc = subprocess.Popen(
                args,
                cwd=ROOT,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (ValueError, OSError) as exc:
            log(str(exc), "error")
            return
        for widget in controls:
            widget.configure(state="disabled")
        launch.grid_remove()
        stop_button.grid()
        stop_button.configure(state="normal", text="停止")
        status.configure(text="检查连接中" if flag == "--probe" else "运行中", fg=JADE, bg="#16342f")
        destination = "Win32" if TARGET in env else device["address"]
        log(f"{model.get()}  ·  {mode.get()}  ·  {destination}")
        threading.Thread(target=stream, args=(proc,), daemon=True).start()

    def stop():
        if proc and proc.poll() is None:
            try:
                proc.stdin.write("stop\n")
                proc.stdin.flush()
            except OSError:
                pass
            status.configure(text="正在停止")
            stop_button.configure(state="disabled", text="正在停止")
            log("等待当前任务结束，请勿手动移动干员。")

    def close():
        nonlocal closing
        if proc:
            closing = True
            stop()
        else:
            app.destroy()

    actions = tk.Frame(right, bg=CARD)
    actions.pack(side="bottom", fill="x")
    actions.columnconfigure(0, weight=2, uniform="actions")
    actions.columnconfigure(1, weight=3, uniform="actions")
    resume = button(actions, "继续存档", lambda: start("--resume"), symbol="resume")
    resume.grid(row=0, column=0, sticky="ew", padx=(0, px(9)))
    launch = button(actions, "开始新局", lambda: start("--new"), True, symbol="play")
    launch.grid(row=0, column=1, sticky="ew")
    controls.extend((resume, launch))
    stop_button = button(actions, "停止", stop, symbol="stop")
    stop_button.grid(row=0, column=1, sticky="ew")
    stop_button.grid_remove()
    log("首次使用，请先检查连接。", "accent")
    log("MuMu 请设为 1280 × 720，PC 客户端请选择 Win32。", "hint", "设备")
    log("个人模拟从活动入口启动，联合模拟请先进入私人房。", "hint", "开局")
    app.attributes("-alpha", 0)
    app.deiconify()
    app.update()
    # Use a dark title bar where Windows supports it.
    title_dark = ctypes.c_int(1)
    hwnd = ctypes.windll.user32.GetParent(app.winfo_id())
    ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(title_dark), ctypes.sizeof(title_dark))
    required = max(
        px(640),
        actions.winfo_reqheight()
        + panel.winfo_y()
        + max(android.winfo_reqheight(), pc.winfo_reqheight())
        + px(68),
    )
    app.minsize(px(1010), required)
    app.protocol("WM_DELETE_WINDOW", close)
    pump()
    if "--smoke" in sys.argv:
        app.update()
        assert address.get() and model.get() in MODELS and actions.winfo_height() >= actions.winfo_reqheight()
        app.destroy()
    else:
        app.attributes("-alpha", 1)
        app.mainloop()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        del sys.argv[1]
        worker()
    else:
        run_gui()
