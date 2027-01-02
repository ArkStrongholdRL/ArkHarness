"""Prepare a source checkout: uv run tools/setup_workspace.py

uv installs the locked dependencies first. Finished steps are skipped, so it is safe to run again after an update.
Your own models and config.yaml are never replaced. Models installed by an earlier run are upgraded.
Desktop builds are separate. This script never builds or replaces the launcher.
"""

import shutil
import subprocess
import sys

import fetch_field_models
import fetch_ocr
import install_alpha_ark
import install_alpha_v040
import install_siracusa
from build_content import ROOT, write_config

CONFIG = ROOT / "config.yaml"


def static_data():
    subprocess.run(["git", "-C", ROOT, "submodule", "update", "--init", "--checkout", "assets/static"], check=True)


def recognition_models():
    fetch_ocr.main()
    fetch_field_models.main()


def alpha_ark():
    install_alpha_ark.install()
    install_alpha_v040.install()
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


def main():
    if not shutil.which("git"):
        sys.exit("请先安装 Git。")
    steps = [("目录数据、头像和识别模板", static_data), ("识别模型", recognition_models), ("AlphaArk", alpha_ark),
             ("Siracusa V23", install_siracusa.install), ("配置", config)]
    for number, (title, step) in enumerate(steps, 1):
        print(f"\n[{number}/{len(steps)}] {title}", flush=True)
        step()
    print("\n工作区准备完成。可运行 uv run --no-sync -m harness.live --help 查看命令行用法。")


if __name__ == "__main__":
    main()
