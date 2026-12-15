"""Run a trusted ArkHarness module in this process with MaaTrace enabled."""
import argparse
import gc
import os
from pathlib import Path
import runpy
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[4]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plugin", type=Path, default=ROOT / ".local/MaaTrace-0.2.1/plugins/MaaTrace.dll")
    parser.add_argument("--images", choices=("none", "failed", "all"), default="none")
    parser.add_argument("module", help="Python module, e.g. test.execution_routes")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    plugin = args.plugin.resolve()
    if not plugin.is_file():
        parser.error(f"Missing MaaTrace plugin: {plugin}")
    base = ROOT / "logs/maa-traces"
    base.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="agent-", dir=base))
    print(f"MAA_TRACE_DIR={output}", flush=True)
    os.environ.update(MAA_TRACE_ENABLED="1", MAA_TRACE_DIR=str(output), MAA_TRACE_IMAGES=args.images)
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from maa.tasker import Tasker

    if not Tasker.load_plugin(plugin):
        raise RuntimeError(f"Cannot load {plugin}")
    try:
        if not Tasker.set_capture_config(True):
            print("Runtime config snapshots unavailable", file=sys.stderr)
        if args.images != "none" and not Tasker.set_reco_image_raw(True):
            raise RuntimeError("Cannot enable recognition image cache")
        sys.argv = [args.module, *args.args]
        runpy.run_module(args.module, run_name="__main__", alter_sys=True)
    finally:
        # Destroy cyclic references to native objects before MaaGlobalShutdownPlugins.
        gc.collect()
        flushed = Tasker.flush_plugins()
        closed = Tasker.shutdown_plugins()
        if not (flushed and closed):
            print(f"MaaTrace flush={flushed} shutdown={closed}. Check completeness.", file=sys.stderr)
        for path in output.glob("session-*"):
            print(f"Session: {path}", flush=True)


if __name__ == "__main__":
    main()
