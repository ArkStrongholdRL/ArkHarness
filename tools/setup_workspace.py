"""Prepare a source checkout: uv run tools/setup_workspace.py

uv installs the locked dependencies first. Finished steps are skipped, so it is safe to run again after an update.
Your own models and config.yaml are never replaced. Models installed by an earlier run are upgraded.
"""

import shutil
import subprocess
import sys

import fetch_field_models
import fetch_ocr
import install_alpha_ark
import install_siracusa
from build_content import ROOT, write_config

CONFIG = ROOT / "config.yaml"


def static_data():
    subprocess.run(["git", "-C", ROOT, "submodule", "update", "--init", "assets/static"], check=True)


def recognition_models():
    fetch_ocr.main()
    fetch_field_models.main()


def alpha_ark():
    install_alpha_ark.install()
    if (ROOT / "engines/alpha-ark").is_dir():
        print("注意：engines/alpha-ark 会优先于 assets/static/alpha-ark。如果是旧版本，请移走它。")


def config():
    if CONFIG.exists():
        print("ok       config.yaml")
        return
    write_config(ROOT, f"models/alpha-ark/{install_alpha_ark.ALPHA_WEIGHT}")
    if sys.platform == "darwin":
        from package_macos import configure
        configure(ROOT)
    print("created  config.yaml")


def desktop_app():
    if sys.platform == "win32":
        from package_windows import build_launcher
        return build_launcher(ROOT)
    subprocess.run(["npm", "ci"], cwd=ROOT / "ui", check=True)
    subprocess.run(["npx", "tauri", "build", "--no-bundle"], cwd=ROOT / "ui", check=True)


def main():
    mac = sys.platform == "darwin"
    missing = [name for name in ("git", "npm", "cargo") if not shutil.which(name)]
    if missing:
        sys.exit(f"请先安装：{', '.join(missing)}")
    steps = [("目录数据和头像", static_data), ("识别模型", recognition_models), ("AlphaArk", alpha_ark),
             ("Siracusa V23", install_siracusa.install), ("配置", config)]
    steps.append(("桌面程序", desktop_app))
    for number, (title, step) in enumerate(steps, 1):
        print(f"\n[{number}/{len(steps)}] {title}", flush=True)
        step()
    start = "ui/src-tauri/target/release/arkharness" if mac else "ArkHarness.exe"
    print(f"\n准备完成。启动：{start}")


if __name__ == "__main__":
    main()
