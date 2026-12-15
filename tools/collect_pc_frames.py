"""Save distinct frames of the PC client while someone plays, for recalibrating resource_pc.

Screenshots only, never clicks. Run it next to a manual match:

    .venv/Scripts/python.exe -X utf8 -m tools.collect_pc_frames

Frames go to samples/pc/<date>/ as 1280 x 720 PNGs. A frame is kept when it differs enough from the
last kept one, so a static screen is stored once. Stop with Ctrl+C.
"""

import argparse
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from maa.controller import Win32Controller
from maa.define import MaaWin32InputMethodEnum as Input, MaaWin32ScreencapMethodEnum as Screencap
from PIL import Image

from harness.screen.device.win32 import normalize_frame, user, windows

ROOT = Path(__file__).resolve().parents[1]


def pick_window(token):
    found = windows()
    if token:
        return int(token, 16)
    if len(found) != 1:
        raise SystemExit("需要恰好一个明日方舟窗口，可用 --window <句柄> 指定：\n  " + ("\n  ".join(found) or "（无）"))
    return int(next(iter(found.values())).partition(":")[0])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--window", help="窗口句柄（十六进制）")
    parser.add_argument("--interval", type=float, default=1.0, help="截图间隔（秒）")
    parser.add_argument("--threshold", type=float, default=6.0, help="与上一张保留帧的平均像素差，超过才保存")
    args = parser.parse_args()
    user.SetProcessDPIAware()
    controller = Win32Controller(pick_window(args.window), Screencap.FramePool, Input.Null, Input.Null)
    if not controller.set_screenshot_target_long_side(1280) or not controller.post_connection().wait().succeeded:
        raise SystemExit("连接游戏窗口失败。")
    out = ROOT / "samples/pc" / datetime.now().strftime("%Y%m%d")
    out.mkdir(parents=True, exist_ok=True)
    last, kept = None, 0
    print(f"保存到 {out}，按 Ctrl+C 结束。", flush=True)
    try:
        while True:
            job = controller.post_screencap().wait()
            if job.succeeded:
                frame = normalize_frame(job.get())
                # Compare on a small grey thumbnail so cursor and particle noise do not count as a new screen.
                thumb = np.asarray(Image.fromarray(frame).convert("L").resize((160, 90)), dtype=np.int16)
                if last is None or np.abs(thumb - last).mean() > args.threshold:
                    name = datetime.now().strftime("%H%M%S-%f")[:-3] + ".png"
                    Image.fromarray(frame[:, :, ::-1]).save(out / name)  # MaaFramework frames are BGR
                    last, kept = thumb, kept + 1
                    print(f"{kept:4d}  {name}", flush=True)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print(f"共保存 {kept} 张。")


if __name__ == "__main__":
    main()
