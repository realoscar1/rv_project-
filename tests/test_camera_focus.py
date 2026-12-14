import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from camera_focus import configure_focus, capture_focused

CONTROLS = SimpleNamespace(
    AfModeEnum=SimpleNamespace(Manual=0, Auto=1, Continuous=2),
    AfRangeEnum=SimpleNamespace(Full=2),
    AfSpeedEnum=SimpleNamespace(Fast=1, Normal=0),
)


class FocusTests(unittest.TestCase):
    def camera(self, *keys):
        cam = Mock()
        cam.camera_controls = dict.fromkeys(keys)
        return cam

    def test_default_fast_continuous(self):
        cam = self.camera("AfMode", "AfSpeed", "AfRange")
        self.assertEqual(configure_focus(cam, controls=CONTROLS), "continuous")
        self.assertEqual([x.args[0] for x in cam.set_controls.call_args_list],
                         [{"AfMode": 2}, {"AfRange": 2}, {"AfSpeed": 1}])

    def test_fixed_camera(self):
        cam = self.camera()
        self.assertEqual(configure_focus(cam), "fixed")
        cam.set_controls.assert_not_called()

    def test_manual_overrides(self):
        cam = self.camera("AfMode", "LensPosition", "AfSpeed")
        self.assertEqual(configure_focus(cam, lens=2.0, controls=CONTROLS), "manual")
        cam.set_controls.assert_called_once_with({"AfMode": 0, "LensPosition": 2.0})

    def test_each_without_optional_controls(self):
        cam = self.camera("AfMode")
        self.assertEqual(configure_focus(cam, mode="each", controls=CONTROLS), "each")
        cam.set_controls.assert_called_once_with({"AfMode": 1})

    def test_normal_speed(self):
        cam = self.camera("AfMode", "AfSpeed")
        configure_focus(cam, speed="normal", controls=CONTROLS)
        self.assertEqual(cam.set_controls.call_args.args[0], {"AfSpeed": 0})

    def test_optional_control_failure(self):
        cam = self.camera("AfMode", "AfSpeed")
        cam.set_controls.side_effect = [None, RuntimeError("unsupported")]
        self.assertEqual(configure_focus(cam, controls=CONTROLS), "continuous")

    def test_capture_continuous_has_no_blocking_cycle(self):
        cam = self.camera()
        req = cam.capture_request.return_value
        req.get_metadata.return_value = {"LensPosition": 2.0}
        _, metadata = capture_focused(cam, "continuous")
        self.assertEqual(metadata["LensPosition"], 2.0)
        cam.autofocus_cycle.assert_not_called()
        req.release.assert_called_once()

    def test_each_and_release_on_error(self):
        cam = self.camera()
        req = cam.capture_request.return_value
        req.make_image.side_effect = RuntimeError("bad frame")
        with self.assertRaises(RuntimeError):
            capture_focused(cam, "each")
        cam.autofocus_cycle.assert_called_once()
        req.release.assert_called_once()


if __name__ == "__main__":
    unittest.main()
