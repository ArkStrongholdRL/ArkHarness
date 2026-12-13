"""CLI precedence and import-time settings, without a device or live match."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import yaml

ROOT = Path(__file__).resolve().parents[1]


def run(module, *args, env):
    return subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", module, *args],
                          cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf8")


def main():
    env = dict(os.environ)
    env.pop("ARK_HARNESS_CONFIG", None)
    with TemporaryDirectory(dir=ROOT) as folder:
        path = Path(folder) / "配置 1.yaml"
        data = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8-sig"))
        data["live"]["games"] = 0  # Stop at settings validation, before device construction.
        path.write_text(yaml.safe_dump(data), encoding="utf8")
        bad = Path(folder) / "missing.yaml"
        env["ARK_HARNESS_CONFIG"] = str(bad)
        for entry in ("harness.live", "harness.live_overrides", "tools.collect_shop_portraits"):
            result = run(entry, "--resume", "--config", str(path.relative_to(ROOT)), env=env)
            if not result.returncode or str(path) not in result.stderr or "games must be positive" not in result.stderr:
                raise ValueError((entry, result.stderr))
        env["ARK_HARNESS_CONFIG"] = str(path)
        for entry in ("harness.sim", "harness.catalog", "harness.live"):
            result = run(entry, f"--config={bad}", env=env)
            if not result.returncode or str(bad) not in result.stderr:
                raise ValueError((entry, result.stderr))
        result = run("harness.live", "--new", env=env)
        if str(path) not in result.stderr or "games must be positive" not in result.stderr:
            raise ValueError(result.stderr)
    print("CLI configuration paths, precedence and early validation passed")


if __name__ == "__main__":
    main()
