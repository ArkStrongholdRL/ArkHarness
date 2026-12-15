"""Find which Win32 input method the PC client accepts, without playing a match.

Stand on the 卫戍协议 entrance (个人模拟 or 联合模拟 tab) and run:

    .venv/Scripts/python.exe -X utf8 -m tools.win32_input_check

Each method clicks the other mode tab, reads the tab again and switches back.
Seize takes over the real mouse for a moment; keep your hands off it.
"""

import argparse
import ctypes
import json
import sys
import time
from ctypes import wintypes
from pathlib import Path

from maa.controller import Win32Controller
from maa.define import MaaWin32InputMethodEnum as Input, MaaWin32ScreencapMethodEnum as Screencap
from maa.pipeline import JOCR

from harness.screen.capture import OCR_RESOURCE, load_ocr, recognize
from harness.screen.device.win32 import near_widescreen, normalize_frame, user, windows

ROOT = Path(__file__).resolve().parents[1]
# Background-capable methods first; Seize last because it moves the real cursor.
# WindowPos moves the window during a click, so it captures with PrintWindow instead of FramePool.
METHODS = {
    "window_pos": (Input.PostMessageWithWindowPos, Screencap.PrintWindow),
    "seize": (Input.Seize, Screencap.FramePool),
}
EXTRA = {
    "post_cursor": (Input.PostMessageWithCursorPos, Screencap.FramePool),
    "post_message": (Input.PostMessage, Screencap.FramePool),
    "anchored_touch": (Input.AnchoredTouch, Screencap.FramePool),
}
TABS = {"solo": (990, 565), "multi": (1140, 565)}
SETTLE = 1.5


def pick_window(token):
    found = windows()
    if token:
        return int(token, 16)
    if len(found) != 1:
        names = "\n  ".join(found) or "（无）"
        raise SystemExit(f"需要恰好一个明日方舟窗口，找到：\n  {names}\n可用 --window <句柄> 指定。")
    return int(next(iter(found.values())).partition(":")[0])


def frame(controller):
    job = controller.post_screencap().wait()
    if not job.succeeded:
        raise RuntimeError("截图失败")
    return normalize_frame(job.get())


def tab(tasker, controller):
    rows = recognize(tasker, frame(controller), JOCR(roi=[970, 590, 300, 115]))
    text = "".join(row.text for row in rows)
    if "搜寻队友" in text:
        return "multi"
    if "独立模拟" in text or "当前回合" in text:
        return "solo"
    return None


def check(hwnd, name, method, screencap):
    controller = Win32Controller(hwnd, screencap, method, Input.Null)
    if not controller.set_screenshot_target_long_side(1280) or not controller.post_connection().wait().succeeded:
        return {"method": name, "result": "connect-failed"}
    tasker = load_ocr(controller, OCR_RESOURCE)
    before = tab(tasker, controller)
    if before is None:
        return {"method": name, "result": "not-at-entrance"}
    other = "multi" if before == "solo" else "solo"
    controller.post_click(*TABS[other]).wait()
    time.sleep(SETTLE)
    after = tab(tasker, controller)
    row = {"method": name, "before": before, "after": after, "result": "ok" if after == other else "ignored"}
    if after == other:
        controller.post_click(*TABS[before]).wait()
        time.sleep(SETTLE)
        row["restored"] = tab(tasker, controller) == before
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--window", help="窗口句柄（十六进制，启动器列表中 · 后面的值）")
    parser.add_argument("--all", action="store_true", help="同时测试各种消息投递方式，作对照")
    args = parser.parse_args()
    user.SetProcessDPIAware()
    hwnd = pick_window(args.window)
    rect = wintypes.RECT()
    user.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(rect))
    if not near_widescreen(rect.right, rect.bottom):
        raise SystemExit(f"游戏客户区为 {rect.right} × {rect.bottom}，请设为 16:9 窗口模式。")
    methods = {**METHODS, **(EXTRA if args.all else {})}
    rows = []
    for name, (method, screencap) in methods.items():
        try:
            row = check(hwnd, name, method, screencap)
        except Exception as error:  # report every method, even when one crashes
            row = {"method": name, "result": "error", "error": str(error)}
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        if row["result"] == "not-at-entrance":
            print("请停在「卫戍协议」入口（个人模拟或联合模拟页）后重试。", file=sys.stderr)
            break
        if row["result"] == "ok" and not row.get("restored", True):
            print("切回原页签失败，后续结果可能不准，已停止。", file=sys.stderr)
            break
    report = {"client": f"{rect.right}x{rect.bottom}", "results": rows}
    out = ROOT / "logs" / "win32_input_check.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    working = [row["method"] for row in rows if row["result"] == "ok"]
    print(f"可用：{', '.join(working) or '无'}  ·  结果已保存到 {out}")


if __name__ == "__main__":
    main()
