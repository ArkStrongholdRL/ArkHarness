"""Elevated development helper. Run python -m tools.win32_provider [--background | --anchored-touch]."""
import argparse
import ctypes
import json
import mmap
import os
import re
import secrets

import zmq

from harness.screen.device import win32
from harness.screen.device.ipc import mapping_name, SIZE


def session(sock, monitor, controller, token, target, method, alive):
    connected = False
    held = set()
    try:
        while alive() and not monitor.poll(0):
            if not sock.poll(100):
                continue
            req = sock.recv_json()
            op, args, seq = req["op"], req["args"], req["_req_id"]
            result, ok = {}, False
            if not connected:
                connected = ok = op == "connect" and args.get("version") == 1 and args.get("token") == token
                if ok:
                    result = dict(uuid=f"ark-win32-{target}", features="3")
            elif op == "screencap":
                frame = controller.post_screencap().wait().get()
                if frame is not None and frame.size:
                    frame = win32.normalize_frame(frame)
                    sock.send_json(dict(_ImageHeader=1, uuid=str(seq), rows=720, cols=1280,
                                        type=16, size=frame.nbytes))
                    sock.send(frame.tobytes())
                    result, ok = {"image": str(seq)}, True
            elif op in ("touch_down", "touch_move") and args["contact"] == 0:
                x, y = args["x"], args["y"]
                if 0 <= x < 1280 and 0 <= y < 720:
                    if op == "touch_down":
                        held.add("mouse")
                        ok = controller.post_touch_down(x, y).wait().succeeded
                    elif "mouse" in held:
                        ok = controller.post_touch_move(x, y).wait().succeeded
            elif op == "touch_up" and "mouse" in held:
                ok = controller.post_touch_up().wait().succeeded
                if ok:
                    held.remove("mouse")
            elif op in ("key_down", "key_up") and method == "seize":
                key = args["key"]
                if key in (8, 67, 68, 71, 83, 87):  # 8 clears a typed alliance key
                    if op == "key_down":
                        held.add(key)
                        ok = controller.post_key_down(key).wait().succeeded
                    elif key in held:
                        ok = controller.post_key_up(key).wait().succeeded
                        if ok:
                            held.remove(key)
            elif op == "input_text" and method == "seize":
                text = args["text"]
                # Alliance keys only: lowercase letters and digits, never arbitrary text on an elevated path.
                if isinstance(text, str) and re.fullmatch(r"[0-9a-z]{1,32}", text):
                    ok = controller.post_input_text(text).wait().succeeded
            elif op == "inactive":
                ok = controller.post_inactive().wait().succeeded if method == "anchored_touch" else True
            sock.send_json(dict(_ControlResponse=1, _resp_id=seq, ok=ok, result=result))
            if not connected:
                return
    finally:
        for key in held:
            (controller.post_touch_up() if key == "mouse" else controller.post_key_up(key)).wait()
        if connected and method == "anchored_touch":
            controller.post_inactive().wait()


def serve(controller, target, method, alive):
    with mmap.mmap(-1, SIZE, tagname=mapping_name(target, method)) as view:
        while alive():
            with zmq.Context.instance().socket(zmq.PAIR) as sock:
                sock.linger = 0
                sock.sndtimeo = 2000
                sock.maxmsgsize = 8192
                with sock.get_monitor_socket(events=zmq.EVENT_DISCONNECTED) as monitor:
                    port = sock.bind_to_random_port("tcp://127.0.0.1")
                    token = secrets.token_hex(32)
                    info = dict(endpoint=f"tcp://127.0.0.1:{port}", token=token)
                    view[:] = json.dumps(info).encode().ljust(SIZE, b"\0")
                    try:
                        session(sock, monitor, controller, token, target, method, alive)
                    except (zmq.ZMQError, KeyError, TypeError, ValueError) as error:
                        print("IPC 会话中断", type(error).__name__, flush=True)
                    finally:
                        view[:] = bytes(SIZE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--background", dest="method", action="store_const", const="window_pos")
    modes.add_argument("--anchored-touch", dest="method", action="store_const", const="anchored_touch")
    args = parser.parse_args()
    if not ctypes.windll.shell32.IsUserAnAdmin():
        parser.error("请从管理员终端运行")
    games = list(win32.windows().values())
    if len(games) != 1:
        parser.error("请只打开一个明日方舟 PC 游戏窗口")
    target = os.environ[win32.TARGET] = games[0]
    handle, pid = win32.selected_window()
    method = args.method or "seize"
    from maa.tasker import Tasker
    from pathlib import Path
    Tasker.set_log_dir(Path("debug/win32-provider").resolve())
    controller = win32.connect_window(method)
    print(f"Win32 IPC  ·  {target}  ·  {method}  ·  Ctrl+C 退出", flush=True)
    try:
        serve(controller, target, method, lambda: win32.window_pid(ctypes.c_void_p(handle)) == pid)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
