"""Bounded Android startup checks shared by the launcher and the CLI."""

from contextlib import contextmanager
import os
import re
import socket
import subprocess
import tempfile


@contextmanager
def claim_device(device, directory):
    """Share one input owner across CLI and launcher, including ADB aliases of a local AVD."""
    if device.controller not in ("adb", "avd", "modavd"):
        yield
        return
    address = device.address.strip().lower()
    emulator = re.fullmatch(r"emulator-(\d+)", address)
    if emulator:
        address = f"127.0.0.1:{int(emulator[1]) + 1}"
    address = address.replace("localhost:", "127.0.0.1:")
    key = re.sub(r"[^a-z0-9.-]", "_", address)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f"adb-{key}.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise SystemExit(f"无法独占设备 {address}，请检查是否已有 ArkHarness 进程在操作该设备。") from exc
        yield


def check_endpoint(address):
    host, sep, port = address.rpartition(":")
    if not sep:
        return
    if not host or not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise SystemExit("实例地址格式错误，请填写主机和端口，例如 127.0.0.1:16384。")
    try:
        with socket.create_connection((host.strip("[]"), int(port)), timeout=1):
            pass
    except OSError as exc:
        raise SystemExit(f"ADB 设备 {address} 未上线，请启动对应实例或在设备页重新搜索。") from exc


def require_online(device):
    if device.controller in ("win32", "macos"):
        return
    address = device.address.strip()
    if not address:
        raise SystemExit("请填写 ADB 地址或序列号。")
    print(f"正在检查 ADB 设备 {address}…", flush=True)

    def adb(*args):
        try:
            result = subprocess.run(
                [os.path.abspath(device.adb) if os.path.dirname(device.adb) else device.adb, *args],
                cwd=tempfile.gettempdir(),  # See tools/adb_discovery.py.
                capture_output=True,
                encoding="utf8",
                errors="replace",
                timeout=3,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise SystemExit(f"ADB 响应超时，请检查模拟器和 ADB 程序。设备 {address}") from exc
        except OSError as exc:
            raise SystemExit(f"无法启动 ADB 程序，请检查路径 {device.adb}") from exc
        if result.returncode:
            reason = result.stderr.strip() or result.stdout.strip()
            raise SystemExit(f"ADB 无法访问 {address}，请检查设备连接。{reason}")
        return result.stdout.strip()

    states = {}
    for line in adb("devices").splitlines():
        fields = line.split()
        if len(fields) >= 2:
            states[fields[0]] = fields[1]
    status = states.get(address)
    if status == "unauthorized":
        raise SystemExit(f"ADB 设备 {address} 未授权，请在设备上允许 USB 调试。")
    if status is None and ":" in address:
        # A running TCP instance may not yet be registered with this ADB server.
        check_endpoint(address)
        adb("connect", address)
        status = adb("-s", address, "get-state")
    if status != "device":
        raise SystemExit(f"ADB 设备 {address} 未上线（{status or '未找到'}），请启动实例或重新搜索。")
    if adb("-s", address, "shell", "getprop", "sys.boot_completed") != "1":
        raise SystemExit(f"设备 {address} 的 Android 系统尚未启动完成，请稍后再试。")
