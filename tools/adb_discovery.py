"""Run MaaToolkit discovery in a short-lived process, away from Tk."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def discover(configured):
    from maa.toolkit import Toolkit

    devices = {}
    for device in Toolkit.find_adb_devices():
        if device.adb_path.is_file() and device.address:
            extras = device.config.get("extras") or {}
            devices[device.address] = [
                device.name,
                str(device.adb_path),
                extras.get("modavd", {}).get("path"),
                extras.get("mumu", {}).get("path"),
            ]
    windows = sys.platform == "win32"
    program = "adb.exe" if windows else "adb"
    paths = [configured, shutil.which(program)]
    for var in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        if os.environ.get(var):
            paths.append(Path(os.environ[var]) / "platform-tools" / program)
    if sys.platform == "darwin":  # An app opened from Finder has neither the shell's PATH nor its variables.
        paths += [Path.home() / "Library/Android/sdk/platform-tools/adb", "/opt/homebrew/bin/adb"]
    if windows and os.environ.get("LOCALAPPDATA"):
        paths.append(Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk/platform-tools/adb.exe")
    seen = {Path(path) for _, path, *_ in devices.values()}
    for path in map(Path, filter(None, paths)):
        if path in seen or not path.is_file() or path.name.lower() != program:
            continue
        seen.add(path)
        try:
            result = subprocess.run(
                [path, "devices"],
                capture_output=True,
                check=False,
                timeout=4,
                encoding="utf8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if windows else 0,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == "device":
                devices.setdefault(parts[0], ["ADB", str(path), None, None])
    return devices


def scan(root, configured):
    result = subprocess.run(
        [
            Path(sys.executable).with_name("python.exe"),
            "-B",
            "-X",
            "utf8",
            "-m",
            "tools.adb_discovery",
            configured,
        ],
        cwd=root,
        capture_output=True,
        timeout=15,
        check=True,
        encoding="utf8",
        errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return json.loads(result.stdout.splitlines()[-1])


if __name__ == "__main__":
    print(json.dumps(discover(sys.argv[1]), ensure_ascii=False))
