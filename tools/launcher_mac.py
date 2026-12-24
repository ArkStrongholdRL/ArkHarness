"""macOS launcher: a small window for the solo mode that harness.screen.device.macos supports."""

import contextlib
import fcntl
import io
import json
import os
import queue
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
from time import strftime

import yaml

from tools.launcher import (
    BG, CARD, DANGER, DISABLED, FIELD, HOVER, INK, JADE, JADE_HOVER, LINE, MUTED, RAISED, ROOT, SELECT, SETTINGS,
    github_token, local_version, monitor_worker, saved_match,
)

PROBE_TIMEOUT_MS = 60_000


def worker():
    from harness.launch import parse_launch

    launch = parse_launch(live=True)
    from harness.live import main

    if launch.start == "probe":
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            main(launch=launch)
        name = json.loads(output.getvalue().splitlines()[-1])["screen"]["screen"]
        print("连接成功  ·  " + ("未识别当前界面" if name == "unknown" else f"当前界面 {name}"), flush=True)
        return
    stopped = threading.Event()

    def listen():
        os.read(sys.stdin.fileno(), 1)  # A line from the launcher, or EOF when it is gone.
        stopped.set()

    threading.Thread(target=listen, daemon=True).start()
    main(launch=launch, stop_event=stopped)


def spawn(flag):
    return subprocess.Popen(
        [sys.executable, "-B", "-X", "utf8", "-u", "-m", "tools.launcher_mac", "--worker", "--config", SETTINGS, flag],
        cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf8", errors="replace",
    )


def load_config():
    source = ROOT / "config.yaml"
    cfg = yaml.safe_load((source if source.exists() else ROOT / "config_example.yaml").read_text(encoding="utf-8-sig"))
    if SETTINGS.exists():
        saved = yaml.safe_load(SETTINGS.read_text(encoding="utf-8-sig"))["live"]
        cfg["live"].update({key: saved[key] for key in ("policy", "commander", "bond") if key in saved})
    # The only combination prepare_launch accepts.
    cfg["device"] = {"controller": "macos"}
    cfg["live"].update(mode="auto", backend="local", games=1, multi=False, room="manual", loop=False, restart=False,
                       overrides=False, use_mumu=False, recognition_overlay=False, observe_record=False)
    cfg["recording"] = {"enabled": False}
    return cfg


def save_config(cfg):
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")
    tmp.replace(SETTINGS)


def run_gui():
    import tkinter as tk
    from tkinter import messagebox, ttk

    from harness.adapters.profiles import installed_profiles, routes_for
    from harness.catalog import NEWSIM_CATALOG, load
    from harness.screen.commander import available_portraits

    app = tk.Tk()
    app.title("ArkHarness  ·  卫戍协议")
    app.configure(bg=BG)
    app.geometry("760x560")
    app.minsize(680, 480)
    SETTINGS.parent.mkdir(exist_ok=True)
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    lock = (SETTINGS.parent / "launcher.lock").open("a+b")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        app.withdraw()
        messagebox.showinfo("ArkHarness", "此目录的启动器已经打开。")
        return
    cfg = load_config()
    profiles = installed_profiles(ROOT)
    if not profiles:
        app.withdraw()
        messagebox.showerror("ArkHarness", "没有找到模型，请重新解压完整的安装包。")
        return 1
    gd = load(NEWSIM_CATALOG)
    portraits = available_portraits(gd.band(key)["name"] for key in gd.band_ids())

    def font(size, weight="normal"):
        return ("PingFang SC", -size, weight)

    style = ttk.Style(app)
    style.theme_use("clam")
    style.configure("TCombobox", padding=6, fieldbackground=FIELD, background=RAISED, foreground=INK, arrowcolor=MUTED,
                    bordercolor=LINE, lightcolor=FIELD, darkcolor=FIELD, selectbackground=FIELD, selectforeground=INK)
    style.map("TCombobox", foreground=[("disabled", DISABLED)], selectforeground=[("disabled", DISABLED)],
              fieldbackground=[("", FIELD)], background=[("", RAISED)])
    for option, value in (("background", FIELD), ("foreground", INK), ("selectBackground", SELECT),
                          ("selectForeground", INK), ("font", font(13))):
        app.option_add(f"*TCombobox*Listbox.{option}", value)

    def button(parent, title, command, primary=False):
        """Native macOS buttons ignore colours, so a label acts as the button."""
        base, color = (JADE, BG) if primary else (RAISED, INK)
        b = tk.Label(parent, text=title, font=font(14, "bold"), bg=base, fg=color, disabledforeground=DISABLED,
                     padx=14, pady=9)
        b.bind("<Enter>", lambda _: b["state"] == "normal" and b.configure(bg=JADE_HOVER if primary else HOVER))
        b.bind("<Leave>", lambda _: b.configure(bg=base))
        b.bind("<ButtonRelease-1>", lambda _: b["state"] == "normal" and command())
        return b

    form = tk.Frame(app, bg=CARD, padx=20, pady=16)
    form.pack(fill="x")
    boxes = []
    for column, title in enumerate(("模型", "指挥官", "主盟约")):
        form.columnconfigure(column, weight=1, uniform="field")
        tk.Label(form, text=title, font=font(13), bg=CARD, fg=MUTED).grid(row=0, column=column, sticky="w", padx=4)
        box = ttk.Combobox(form, state="readonly", font=font(13), width=1)
        box.grid(row=1, column=column, sticky="ew", padx=4, pady=(4, 12))
        boxes.append(box)
    model, commander, bond = boxes
    commanders, bonds, targets = {}, {}, {}

    def fill(box, values, saved=None):
        box.configure(values=tuple(values))
        box.set(next((name for name, key in values.items() if saved and saved in (name, key)), next(iter(values))))

    def update_bonds(_=None, saved=None):
        bonds.clear()
        bonds["自动"] = None
        bonds.update((gd.bond(key)["name"], key) for key in routes_for(targets, commanders[commander.get()]))
        fill(bond, bonds, saved)

    def update_opening(_=None, saved=None):
        targets.clear()
        targets.update({key: routes for key, routes in profiles[model.get()].openings(gd).items()
                        if gd.band(key)["name"] in portraits})
        commanders.clear()
        commanders["自动"] = None
        commanders.update((gd.band(key)["name"], key) for key in targets)
        fill(commander, commanders, saved and saved.get("commander"))
        update_bonds(saved=saved and saved.get("bond"))

    policy = Path(cfg["live"]["policy"] or "").name
    fill(model, {name: Path(p.path).name for name, p in profiles.items()}, policy)
    update_opening(saved=cfg["live"])
    model.bind("<<ComboboxSelected>>", update_opening)
    commander.bind("<<ComboboxSelected>>", update_bonds)

    actions = tk.Frame(form, bg=CARD)
    actions.grid(row=2, column=0, columnspan=3, sticky="ew", padx=4)
    head = tk.Frame(app, bg=BG)
    head.pack(fill="x", padx=24, pady=(14, 6))
    status = tk.Label(head, text="就绪", font=font(14, "bold"), bg=BG, fg=JADE)
    status.pack(side="left")

    def link(title, command):
        b = tk.Label(head, text=title, font=font(13), bg=BG, fg=MUTED)
        b.bind("<ButtonRelease-1>", lambda _: command())
        b.pack(side="right", padx=(16, 0))

    console = tk.Text(app, bg=BG, fg=INK, relief="flat", bd=0, highlightthickness=0, font=font(13), wrap="char",
                      width=1, height=1, spacing1=4, spacing3=4, state="disabled", selectbackground=SELECT)
    console.pack(fill="both", expand=True, padx=24, pady=(0, 16))
    console.tag_configure("time", foreground=MUTED)
    console.tag_configure("accent", foreground=JADE)
    console.tag_configure("error", foreground=DANGER)

    def log(line, tag=""):
        if line.startswith(("STOP:", "Traceback", "harness startup:")):
            tag = "error"
        console.configure(state="normal")
        console.insert("end", strftime("%H:%M:%S  "), "time", line.rstrip() + "\n", tag)
        if int(console.index("end").split(".")[0]) > 450:
            console.delete("1.0", "80.0")
        console.see("end")
        console.configure(state="disabled")

    proc = timer = None
    probing = stopping = closing = False
    messages = queue.Queue()

    def arrange():
        running = proc is not None
        for box in boxes:
            box.configure(state="disabled" if running else "readonly")
        for b in (probe, launch, resume):
            b.configure(state="disabled" if running else "normal")
        stop_button.configure(state="normal" if running else "disabled",
                              text="取消检查" if probing else "强制停止" if stopping else "停止")

    def start(flag):
        nonlocal proc, timer, probing, stopping, messages
        if proc:
            return
        profile = profiles[model.get()]
        if flag == "--new" and saved_match(profile, False) and not messagebox.askyesno(
            "开始新局", "当前模型有未结束的对局存档。确定要开始新局吗？"
        ):
            return
        fresh = load_config()
        fresh["live"].update(policy=profile.path, commander=commanders[commander.get()], bond=bonds[bond.get()])
        try:
            save_config(fresh)
            proc = spawn(flag)
        except OSError as error:
            log(f"启动失败：{error}", "error")
            return
        probing, stopping = flag == "--probe", False
        title = {"--probe": "正在检查连接", "--new": "正在开始新局", "--resume": "正在继续对局"}[flag]
        status.configure(text=title, fg=JADE)
        log(f"{title}  ·  {model.get()}", "accent")
        messages = queue.Queue()
        threading.Thread(target=monitor_worker, args=(proc, messages, False, probing), daemon=True).start()
        if probing:
            timer = app.after(PROBE_TIMEOUT_MS, stop)
        arrange()

    def stop():
        nonlocal stopping
        if proc is None or proc.poll() is not None:
            return
        if probing:
            proc.terminate()
        elif stopping:
            proc.kill()
        else:
            with contextlib.suppress(OSError):
                proc.stdin.write("stop\n")
                proc.stdin.flush()
            log("等待当前操作结束，请勿操作游戏。再点一次会强制停止。")
        stopping = True
        status.configure(text="正在停止")
        arrange()

    def finish(code):
        nonlocal proc, timer
        with contextlib.suppress(OSError):
            proc.stdin.close()
        if timer:
            app.after_cancel(timer)
            timer = None
        proc = None
        if probing:
            text = "检查通过" if code == 0 else "检查已停止" if stopping else "连接失败"
        else:
            text = "已停止" if stopping else "已结束" if code == 0 else "运行失败"
        failed = code != 0 and not stopping
        status.configure(text=text, fg=DANGER if failed else JADE)
        log(f"{text}（{code}）", "error" if failed else "accent")
        arrange()

    def pump():
        for _ in range(100):
            try:
                item = messages.get_nowait()
            except queue.Empty:
                break
            if isinstance(item, str):
                log("当前模型没有可继续的存档。" if "No saved match found" in item else item)
            elif isinstance(item, tuple):
                finish(item[0])
                if closing:
                    app.destroy()
                    return
        app.after(100, pump)

    def close():
        nonlocal closing
        if proc is None:
            app.destroy()
            return
        closing = True
        if not stopping:
            stop()

    def check_update(manual=True):
        found = queue.Queue()

        def fetch():
            from tools.updater import latest

            try:
                found.put(latest(local_version(), github_token()))
            except Exception as error:
                found.put(error)

        def poll():
            try:
                release = found.get_nowait()
            except queue.Empty:
                app.after(200, poll)
                return
            if isinstance(release, Exception):
                if manual:
                    log(f"检查更新失败：{release}", "error")
            elif release:
                log(f"发现新版本 {release['tag_name']}（当前 {local_version()}）：{release['html_url']}", "accent")
                if manual:
                    webbrowser.open(release["html_url"])
            elif manual:
                log(f"已是最新版本 {local_version()}。", "accent")

        threading.Thread(target=fetch, daemon=True).start()
        poll()

    link("打开日志", lambda: subprocess.run(["open", logs], check=False))
    link("检查更新", check_update)
    probe = button(actions, "检查连接", lambda: start("--probe"))
    launch = button(actions, "开始新局", lambda: start("--new"), True)
    resume = button(actions, "继续对局", lambda: start("--resume"))
    stop_button = button(actions, "停止", stop)
    for column, b in enumerate((probe, launch, resume, stop_button)):
        actions.columnconfigure(column, weight=1, uniform="action")
        b.grid(row=0, column=column, sticky="ew", padx=(8 if column else 0, 0))
    arrange()
    log("打开《明日方舟》，停在「卫戍协议 → 个人模拟」入口，先点「检查连接」。", "accent")
    log("游戏窗口保持 16:9，运行时不要最小化、切换桌面或调整大小。")
    app.protocol("WM_DELETE_WINDOW", close)
    app.createcommand("::tk::mac::Quit", close)
    pump()
    if "--smoke" in sys.argv:
        app.update()
        app.destroy()
        return
    app.after(3000, check_update, False)
    app.mainloop()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        del sys.argv[1]
        worker()
    else:
        sys.exit(run_gui() or 0)
