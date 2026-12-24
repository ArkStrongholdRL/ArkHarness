"""Prepare a source checkout: uv run tools/setup_workspace.py

uv installs the locked dependencies first. Finished steps are skipped, so it is safe to run again after an update.
Existing models, engines and config.yaml are never replaced.
"""

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

import yaml

import fetch_field_models
import fetch_ocr
import install_alpha_ark
from build_content import ENGINE, ROOT, write_config
from restore_release_inputs import restore

# The engine has no repository of its own yet, so it comes out of a published package.
PACKAGE = "https://github.com/ArkStrongholdRL/ArkHarness/releases/download/v0.5.0/ArkHarness-v0.5.0-windows-x64-portable.zip"
PACKAGE_SHA256 = "ae84a5c00757bbeccb271462963bb54b6e4d4443621a072daca5486344ef5a80"
CONFIG = ROOT / "config.yaml"


def static_data():
    subprocess.run(["git", "-C", ROOT, "submodule", "update", "--init", "assets/static"], check=True)


def recognition_models():
    fetch_ocr.main()
    fetch_field_models.main()


def alpha_ark():
    install_alpha_ark.install()
    if (ROOT / "engines/alpha-ark").is_dir():
        print("注意：engines/alpha-ark 会优先于刚安装的 .local/alpha-ark。如果是旧版本，请移走它。")


def download(url, path):
    digest, done, shown = hashlib.sha256(), 0, -1
    with urlopen(url, timeout=60) as response, path.open("wb") as out:
        total = int(response.headers["Content-Length"])
        while block := response.read(1 << 20):
            out.write(block)
            digest.update(block)
            done += len(block)
            if done * 10 // total > shown:
                shown = done * 10 // total
                print(f"  {shown * 10}%  {done >> 20} / {total >> 20} MB", flush=True)
    return digest.hexdigest()


def engine():
    configured = ROOT / ENGINE
    if CONFIG.is_file():
        paths = (yaml.safe_load(CONFIG.read_text(encoding="utf-8-sig")) or {}).get("paths") or {}
        configured = ROOT / (paths.get("newsim_engine") or ENGINE)
    if (configured / "package.json").is_file():
        print(f"ok       {configured}")
        return
    if not (ROOT / ENGINE / "package.json").is_file():
        if (ROOT / ENGINE).exists():
            sys.exit(f"{ROOT / ENGINE} 不完整。请移走它再运行一次。")
        (ROOT / ENGINE).parent.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=ROOT / ENGINE.parent) as temp:
            archive = Path(temp) / "package.zip"
            print("下载 v0.5.0 便携包，只取其中的引擎")
            if download(PACKAGE, archive) != PACKAGE_SHA256:
                sys.exit(f"Checksum mismatch: {PACKAGE}")
            restore(archive, PACKAGE_SHA256, Path(temp))
            (Path(temp) / ENGINE).rename(ROOT / ENGINE)
    if configured != ROOT / ENGINE:
        print(f"注意：config.yaml 的 paths.newsim_engine 指向 {configured}，那里没有引擎。请改成 {ENGINE.as_posix()}。")


def config():
    if CONFIG.exists():
        print("ok       config.yaml")
        return
    write_config(ROOT, f"models/alpha-ark/{install_alpha_ark.ALPHA_WEIGHT}")
    if sys.platform == "darwin":
        from package_macos import configure
        configure(ROOT)
    print("created  config.yaml")


def launcher_page():
    # npm is a .cmd file on Windows, which only which() resolves.
    npm = shutil.which("npm")
    subprocess.run([npm, "ci"], cwd=ROOT / "ui", check=True)
    subprocess.run([npm, "run", "build", "--", "--logLevel", "error"], cwd=ROOT / "ui", check=True)


def main():
    missing = [name for name in ("git", "node", "npm") if not shutil.which(name)]
    if missing:
        sys.exit(f"请先安装：{', '.join(missing)}")
    steps = [("目录数据和头像", static_data), ("识别模型", recognition_models), ("AlphaArk", alpha_ark),
             ("模拟引擎", engine), ("配置", config)]
    if sys.platform == "darwin":  # The Windows launcher does not use the page.
        steps.append(("启动器界面", launcher_page))
    for number, (title, step) in enumerate(steps, 1):
        print(f"\n[{number}/{len(steps)}] {title}", flush=True)
        step()
    module = "tools.launcher_app" if sys.platform == "darwin" else "tools.launcher"
    print(f"\n准备完成。启动：uv run python -m {module}")


if __name__ == "__main__":
    main()
