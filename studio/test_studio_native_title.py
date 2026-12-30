"""Full-title verification for native 96 DPI groups, with synthetic pixels."""
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

import studio_capture as capture


class NativeGroupHeaderTests(TestCase):
    @staticmethod
    def target():
        return capture.Target("sample-group", "示例项目讨论组", 100, 200, 3, 4, "group", True, 360, 1130)

    def test_native_header_keeps_strokes_and_avoids_toolbar(self):
        t = self.target()
        client = np.full((1130, 360, 3), 30, np.uint8)
        client[42:64, 18:145:2] = 225
        client[45:62, 236:264] = 250
        wgc = np.pad(client, ((0, 1), (1, 1), (0, 0)), mode="edge")
        native = capture.canonical(t, client)
        with patch.object(capture, "verify", return_value=True), \
             patch("relay_view.read_line", side_effect=[t.title+"(42)", t.title+"（42）"]):
            frame, _ = capture.inspect_frame(t, wgc, None, client=False, with_rows=False)
        self.assertTrue(np.array_equal(native[35:80, 1:-1], client[35:80]))
        self.assertTrue(np.array_equal(native[35:80], frame[35:80]))
        for roi in capture._header_rois(t, frame):
            self.assertEqual(roi.max(), 225)

    def test_wrong_suffix_or_one_different_letter_fails(self):
        t = self.target()
        frame = np.zeros((912, 362, 3), np.uint8)
        for wrong in (t.title+"(42)分群", "另外一个讨论组(42)", t.title[:-1]+"(42)"):
            with self.subTest(wrong=wrong), patch.object(capture, "verify", return_value=True), \
                 patch("relay_view.read_line", side_effect=[t.title+"(42)", wrong]):
                self.assertFalse(capture.check_header(t, frame, Mock()))
