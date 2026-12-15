"""Inspect one frame from the ArkHarness Win32 provider without sending input."""

import argparse
from datetime import datetime
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--method", choices=("seize", "anchored_touch", "window_pos"), default="seize")
    parser.add_argument("--save", action="store_true", help="Save a PNG under debug/win32-ipc")
    args = parser.parse_args()

    from maa.tasker import Tasker
    from harness.screen.device.ipc import connect_game

    output = ROOT / "debug" / "win32-ipc"
    output.mkdir(parents=True, exist_ok=True)
    Tasker.set_log_dir(output)
    try:
        controller = connect_game(args.method)
        job = controller.post_screencap().wait()
        frame = job.get() if job.succeeded else None
        if frame is None or not frame.size:
            raise RuntimeError("IPC 截图失败")
        if frame.shape != (720, 1280, 3):
            raise RuntimeError(f"IPC 截图尺寸异常 {frame.shape}")
        if args.save:
            from PIL import Image

            path = output / f"probe-{datetime.now():%Y%m%d-%H%M%S-%f}.png"
            Image.fromarray(frame[:, :, ::-1].copy()).save(path)
            print(path)
        if frame.max() < 5:
            raise RuntimeError("IPC 截图接近全黑，请恢复游戏窗口")
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"OK  {args.method}  1280 × 720  BGR")


if __name__ == "__main__":
    main()
