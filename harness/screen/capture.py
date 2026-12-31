"""Capture and index a 1280×720 sample from MuMu without sending game input."""

import argparse
import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING

from maa.controller import AdbController, Controller
from maa.define import MaaAdbInputMethodEnum, MaaAdbScreencapMethodEnum, OCRResult
from maa.pipeline import JOCR
from maa.resource import Resource
from maa.tasker import Tasker
from maa.toolkit import Toolkit
from numpy import ndarray
from PIL import Image

from ..config import settings
from ..paths import ASSETS, STATIC
from .session import SessionRecognizers

if TYPE_CHECKING:
    from .read import Reader


_device = settings("device")
ADB_PATH = _device.adb
ADB_ADDRESS = _device.address
SAMPLES = Path(__file__).resolve().parents[2] / "samples"
OCR_RESOURCE = ASSETS / "resource"
# The PC client lays out its HUD differently (sizes, positions, key hints). Win32 sessions load this bundle after
# the base one; its nodes carry only the fields that differ and MaaFramework merges them over the base nodes.
PC_RESOURCE = ASSETS / "resource_pc"
# Foreground (Seize) only: the PC HUD has hotkeys for refresh, freeze, ready and the enemy preview. The client ignores
# keys sent as window messages, so the background method keeps clicking.
PC_KEYS_RESOURCE = ASSETS / "resource_pc_keys"
# The iOS client keeps the mobile HUD and only overrides desktop drag timing and routing.
MACOS_RESOURCE = ASSETS / "resource_macos"
AVD_RESOURCE = ASSETS / "resource_avd"
MUMU_PATH = _device.mumu


def add_session_args(parser, *, catalog=None, ocr=True):
    parser.add_argument("--adb", type=Path, default=ADB_PATH)
    parser.add_argument("--address", default=ADB_ADDRESS)
    if ocr:
        parser.add_argument("--ocr-resource", type=Path, default=OCR_RESOURCE)
    if catalog is not None:
        parser.add_argument("--catalog", type=Path, default=catalog)


def configure_tasker(log_dir: Path = SAMPLES / "_logs", *, save_draw=False, save_on_error=False):
    Tasker.set_log_dir(log_dir)
    if save_draw is not None:
        Tasker.set_save_draw(save_draw)
    if save_on_error is not None:
        Tasker.set_save_on_error(save_on_error)


@dataclass
class ScreenSession:
    controller: Controller
    tasker: Tasker | None
    reader: "Reader | None"


def session(adb_path=ADB_PATH, address=ADB_ADDRESS, resource_path=OCR_RESOURCE, *,
            controller=None, input_methods=MaaAdbInputMethodEnum.AdbShell, mumu=None, read_only=True, window_input=None,
            catalog=None, slots=None, squad_records=None, log_dir=SAMPLES / "_logs", save_draw=False, save_on_error=False):
    """Build a live or offline screen session with the caller's existing device and logging options."""
    configure_tasker(log_dir, save_draw=save_draw, save_on_error=save_on_error)
    reader = None
    if catalog is not None:
        from .device.hud import load_slots
        from .read import Reader

        if slots is None:
            slots = load_slots()
        reader = Reader(catalog, slots, squad_records=squad_records)
    if controller is None and _device.controller == "macos":
        if sys.platform != "darwin":
            raise RuntimeError("macos 控制器需要 Apple Silicon Mac。")
        from .device.macos import connect_window
        controller = connect_window(read_only=read_only)
    elif controller is None and _device.controller == "win32":
        from .device.win32 import connect_window

        if _device.win32_ipc:
            from .device.ipc import connect_game
            controller = connect_game(_device.win32_input)
        else:
            controller = connect_window(window_input or _device.win32_input)
    if controller is None:
        controller = connect(adb_path, address, input_methods=input_methods, mumu=mumu)
    tasker = load_ocr(controller, resource_path) if resource_path is not None else None
    return ScreenSession(controller, tasker, reader)


def live_session(log_dir: Path, *, use_mumu: bool, read_only: bool = False) -> ScreenSession:
    """Use the same controller binding for match entry and live play."""
    return session(input_methods=MaaAdbInputMethodEnum.Maatouch, mumu=MUMU_PATH if use_mumu else None,
                   read_only=read_only, log_dir=log_dir, save_on_error=True)


def mumu_instance(address: str) -> int | None:
    """The index of the MuMu instance serving address, or None. EmulatorExtras captures that instance."""
    for device in Toolkit.find_adb_devices():
        mumu = (device.config.get("extras") or {}).get("mumu") or {}
        if device.address == address and "index" in mumu:
            return mumu["index"]
    # MuMu 12 gives instance n the port 16384 + 32 n.
    port = address.rpartition(":")[2]
    index, rest = divmod(int(port) - 16384, 32) if port.isdigit() else (0, 1)
    return index if index >= 0 and not rest else None


def connect(adb_path: Path, address: str, *,
            input_methods: int = MaaAdbInputMethodEnum.AdbShell,
            mumu: Path | None = None) -> AdbController:
    """Select the screenshot and input transports for this Android device."""
    kwargs = {}
    if _device.controller == "avd":
        # The stock emulator shares its framebuffer locally. Input still goes through ADB.
        input_methods = MaaAdbInputMethodEnum.Maatouch
        kwargs = {"screencap_methods": MaaAdbScreencapMethodEnum.EmulatorExtras,
                  "config": {"extras": {"avd": {"enable": True}}}}
    elif _device.controller == "modavd":
        if not _device.modavd:
            raise ValueError("请填写 ModAVD 安装目录。")
        input_methods = MaaAdbInputMethodEnum.EmulatorExtras
        kwargs = {"screencap_methods": MaaAdbScreencapMethodEnum.EmulatorExtras,
                  "config": {"extras": {"modavd": {"enable": True, "path": str(_device.modavd),
                                                  "address": address}}}}
    elif mumu is not None and (index := mumu_instance(address)) is None:
        # A guessed instance would show another game. Standard ADB captures the device that receives the input.
        print(f"未找到 {address} 对应的 MuMu 实例，改用普通 ADB 截图，速度可能较慢。", file=sys.stderr, flush=True)
    elif mumu is not None:
        kwargs = {"screencap_methods": MaaAdbScreencapMethodEnum.EmulatorExtras,
                  "config": {"extras": {"mumu": {"enable": True, "index": index, "path": str(mumu)}}}}
    controller = AdbController(adb_path, address, input_methods=input_methods, **kwargs)
    # The pipeline and touch targets share a 1280 x 720 coordinate system.
    if not controller.set_screenshot_target_long_side(1280):
        raise RuntimeError("无法设置 1280 × 720 识别坐标。")
    if not controller.post_connection().wait().succeeded:
        raise RuntimeError(f"Could not connect to {address}")
    capture(controller)
    return controller


def capture(controller: Controller) -> ndarray:
    job = controller.post_screencap().wait()
    if not job.succeeded:
        raise RuntimeError("MaaFramework screenshot failed")
    image = job.get()
    if _device.controller == "win32":
        from .device.win32 import normalize_frame
        return normalize_frame(image)
    if image.shape != (720, 1280, 3):
        raise RuntimeError(f"截图缩放后为 {image.shape[1]} × {image.shape[0]}，请将模拟器设为 16:9 横屏。")
    return image


def load_static_bundle(resource: Resource, bundle: Path) -> None:
    path = STATIC / bundle.name
    if bundle == OCR_RESOURCE and not (path / "model/classify/shop_faces.onnx").is_file():
        raise RuntimeError(f"缺少商店头像模型，请更新 assets/static 子模块或重新解压发行包（{path}）。")
    if not (path / "image").is_dir() or not resource.post_bundle(path).wait().succeeded:
        raise RuntimeError(f"无法加载识别资源 {path}，请检查 assets/static 子模块或重新解压发行包。")


def load_ocr(controller: Controller, resource_path: Path) -> Tasker:
    model_dir = resource_path / "model" / "ocr"
    for name in ("det.onnx", "rec.onnx", "keys.txt"):
        if not (model_dir / name).is_file():
            raise RuntimeError(f"OCR file missing: {model_dir / name}")
    if resource_path.resolve() == OCR_RESOURCE.resolve():
        for name in ("rec.onnx", "keys.txt"):
            if not (model_dir / "digits" / name).is_file():
                raise RuntimeError(f"Digit OCR file missing: {model_dir / 'digits' / name}")
    resource = Resource()
    # Almost every recognition is a small ROI: the auto/DirectML provider costs ~60 ms per call regardless of size, CPU ~15 ms
    # Full-screen OCR is faster with DirectML. device.ocr_provider: default lets MaaFramework choose.
    if _device.ocr_provider == "cpu" and not resource.use_cpu():
        raise RuntimeError("Could not select the CPU inference provider")
    if resource_path.resolve() == OCR_RESOURCE.resolve():
        from .commander import build_card_templates
        build_card_templates()
    if not resource.post_bundle(resource_path).wait().succeeded:
        raise RuntimeError(f"MaaFramework 资源包加载失败（{resource_path}），请查看 maafw.log 中的首条 ERR，"
                           "或运行 python tools/check_pipeline.py 检查节点引用")
    if resource_path.resolve() == OCR_RESOURCE.resolve():
        load_static_bundle(resource, OCR_RESOURCE)
        overlays = ()
        if _device.controller == "win32":
            overlays = (PC_RESOURCE, PC_KEYS_RESOURCE) if _device.win32_input == "seize" else (PC_RESOURCE,)
        elif _device.controller == "macos":
            overlays = (MACOS_RESOURCE,)
        elif _device.controller == "avd":
            overlays = (AVD_RESOURCE,)
        for overlay in overlays:
            if not resource.post_bundle(overlay).wait().succeeded:
                raise RuntimeError(f"Could not load {_device.controller} overrides from {overlay}")
            if overlay == PC_RESOURCE:
                load_static_bundle(resource, overlay)
    tasker = Tasker()
    if not tasker.bind(resource, controller):
        raise RuntimeError("Could not bind MaaFramework resources and controller")
    normalize = None
    if _device.controller == "win32":
        from .device.win32 import normalize_frame
        normalize = normalize_frame
    tasker.screen_recognizers = SessionRecognizers(resource, normalize)
    return tasker


def recognize(tasker: Tasker, image: ndarray, params: JOCR) -> list[OCRResult]:
    job = tasker.post_recognition("OCR", params, image).wait()
    detail = job.get()
    if detail is None or not detail.nodes or detail.nodes[0].recognition is None:
        raise RuntimeError("MaaFramework did not return OCR results")
    return detail.nodes[0].recognition.filtered_results


def save_board_sample(frame, stage_id: str | None) -> None:
    """Persist the original observation once, without requesting another frame."""
    if not stage_id or Path(stage_id).name != stage_id:
        return
    path = SAMPLES / "empty-board" / f"{stage_id}.png"
    try:
        if path.exists() or not frame.hit("Sample.EmptyBoard") or frame.stage_id() != stage_id:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        output = path.open("xb")
        try:
            with output:
                Image.fromarray(frame.image[:, :, ::-1]).save(output, format="PNG")
        except (OSError, ValueError):
            path.unlink(missing_ok=True)
            raise
    except FileExistsError:
        pass
    except (OSError, RuntimeError, ValueError):
        logging.getLogger(__name__).warning("Could not save %s", path, exc_info=True)


def save_sample(root: Path, screen: str, round_number: int | None, note: str, image: ndarray) -> dict:
    folder = root / screen
    folder.mkdir(parents=True, exist_ok=True)
    existing = [int(path.stem) for path in folder.glob("*.png") if path.stem.isdecimal()]
    number = max(existing, default=0) + 1
    while True:
        path = folder / f"{number:02d}.png"
        try:
            output = path.open("xb")
        except FileExistsError:
            number += 1
            continue
        break
    try:
        with output:
            Image.fromarray(image[:, :, ::-1]).save(output, format="PNG")
        record = {
            "file": path.relative_to(root).as_posix(),
            "screen": screen,
            "round": round_number,
            "note": note,
        }
        with (root / "index.jsonl").open("a", encoding="utf-8") as index:
            index.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screen", required=True, help="Sample directory name")
    parser.add_argument("--round", type=int, help="Current round, if visible")
    parser.add_argument("--note", default="", help="Sample annotation")
    add_session_args(parser)
    parser.add_argument("--ocr", action="store_true", help="Print OCR results and runtime")
    args = parser.parse_args()
    if not args.screen or args.screen.endswith((".", " ")) or any(
        char in '<>:"/\\|?*' or ord(char) < 32 for char in args.screen
    ):
        parser.error("--screen must be a single directory name")
    log_dir = SAMPLES / "_logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        controller = session(args.adb, args.address, None, log_dir=log_dir,
                             save_draw=None, save_on_error=None).controller
        start = perf_counter()
        image = capture(controller)
        capture_ms = (perf_counter() - start) * 1000
        record = save_sample(SAMPLES, args.screen, args.round, args.note, image)
        print(json.dumps({**record, "captureMs": round(capture_ms, 1)}, ensure_ascii=False))
        if args.ocr:
            tasker = load_ocr(controller, args.ocr_resource)
            start = perf_counter()
            results = recognize(tasker, image, JOCR())
            ocr_ms = (perf_counter() - start) * 1000
            print(json.dumps({
                "ocrMs": round(ocr_ms, 1),
                "text": [{"box": row.box, "score": row.score, "text": row.text} for row in results],
            }, ensure_ascii=False))
    except (OSError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
