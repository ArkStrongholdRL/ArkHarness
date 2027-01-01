"""Client calibration, window capture, recording and safe task cancellation."""

import sys


def prepare_device(device, launch, options, *, recording):
    """Apply native controller startup requirements before creating a session."""
    if device.controller == "macos":
        if sys.platform != "darwin":
            raise SystemExit("macos 控制器需要 Apple Silicon Mac。")
        from .macos import prepare_launch
        prepare_launch(launch, options, recording=recording)
