"""Exercise the overlay display loop without opening a window."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from harness.plugins.recognition_overlay import RecognitionOverlay


def event(kind, **data):
    return SimpleNamespace(kind=kind, data=lambda: data)


class OverlayDisplay(TestCase):
    def test_win32_accepts_capture_dimensions_only_for_selected_game(self):
        from harness.plugins.overlay_target import Client, GameWindow

        with patch("harness.plugins.overlay_target.selected_window", return_value=(1, 2)), \
                patch("harness.plugins.overlay_target.foreground") as foreground:
            target = GameWindow()
            for height in (1079, 1080, 1081):
                client = Client((1, 2), 0, 0, 1920, height)
                foreground.return_value = client
                self.assertEqual(target.locate(None), client)
            for identity, height in [((1, 3), 1081), ((1, 2), 1200)]:
                foreground.return_value = Client(identity, 0, 0, 1920, height)
                self.assertIsNone(target.locate(None))

    def test_visible_changes(self):
        overlay = RecognitionOverlay.__new__(RecognitionOverlay)
        overlay.latest = ()
        window = SimpleNamespace(x=1, y=2, width=1280, height=720)
        overlay.target = SimpleNamespace(margins=(0, 0, 0, 0), locate=Mock(return_value=window))
        user = Mock()
        user.PeekMessageW.return_value = False
        card = dict(point=[100, 100], name="A", price=2)
        other = dict(card, point=[200, 100], name="B")

        def frames():
            overlay.on_event(event("recognition", source="shop", cells=[card, other]))
            yield False
            overlay.on_event(event("recognition", source="shop", cells=[other, dict(card, source="ocr")]))
            yield False
            overlay.on_event(event("receipt"))
            overlay.on_event(event("phase", phase="preparation"))
            yield False
            window.x += 10
            yield False
            overlay.target.locate.return_value = None
            yield False
            overlay.target.locate.return_value = window
            yield False
            overlay.on_event(event("recognition", source="shop", cells=[dict(card, sold=True), other]))
            yield False
            window.width, window.height = 1920, 1080
            yield False
            overlay.on_event(event("phase", phase="battle"))
            yield False
            yield True

        overlay.stop = Mock()
        overlay.stop.wait.side_effect = frames()
        with patch("harness.plugins.recognition_overlay.render") as draw, \
                patch("harness.plugins.recognition_overlay.present") as upload:
            overlay._display(user, 1)
        self.assertEqual(draw.call_count, 3)
        self.assertEqual(upload.call_count, 3)
        user.SetWindowPos.assert_called_once_with(1, None, 11, 2, 0, 0, 0x15)
        self.assertEqual(user.ShowWindow.call_args_list, [call(1, 0), call(1, 4), call(1, 0)])

    def test_display_precision_and_warning(self):
        overlay = RecognitionOverlay.__new__(RecognitionOverlay)
        def read(confidence):
            cell = dict(point=[100, 200], operator="A", dir="LEFT", confidence=confidence, dir_confidence=1)
            overlay.on_event(event("recognition", source="field", cells=[cell],
                                   thresholds=dict(identity=.9, direction=.9)))
            return overlay.latest

        self.assertEqual(read(.901), read(.902))
        self.assertNotEqual(read(.901), read(.899))
        overlay.on_event(event("match_result"))
        self.assertFalse(overlay.latest)
