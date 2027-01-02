"""Offline regressions for background text appends.

The editor is represented by an in-memory string and the native WM_CHAR
queue. No Weixin window, clipboard, provider, transcript, or network is used.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import studio_text_outbox as outbox


class BackgroundAppendRecoveryTests(TestCase):
    def setUp(self):
        self.target = SimpleNamespace(hwnd=101, pid=202)
        self.editor = "已有原稿"
        self.prefix = self.editor
        self.units = []
        self.writer = SimpleNamespace(
            target=self.target,
            h=self.target.hwnd,
            active_at_start=False,
            after_viewer=True,
            peer=None,
            wechat_active=False,
            input_pending=False,
            sent_units=0,
            can_wait=False,
            editor_source="",
            verify=Mock(return_value=True),
            m=SimpleNamespace(unicode_input_units=self._units),
        )

    def _units(self, text):
        encoded = text.encode("utf-16-le")
        return [int.from_bytes(encoded[i:i + 2], "little") for i in range(0, len(encoded), 2)]

    def _dispatch(self, hwnd, message, unit, flags):
        self.assertEqual(hwnd, self.target.hwnd)
        self.units.append(unit)
        encoded = b"".join(value.to_bytes(2, "little") for value in self.units)
        # The Qt test double returns a paragraph separator as a line feed.
        # This is the native editor behavior we need to preserve in the proof.
        decoded = encoded.decode("utf-16-le", "surrogatepass").replace("\u2029", "\n")
        self.editor = self.prefix + decoded

    def _run_append(self, original, suffix):
        expected = original + suffix
        self.editor = original
        self.prefix = original
        with patch.object(outbox, "_guard", return_value=True), \
             patch.object(outbox.fields, "editor", side_effect=lambda _target: self.editor), \
             patch("studio_image_clipboard.text_lease", side_effect=AssertionError("append must not use clipboard")), \
             patch.object(outbox, "_directed_key", side_effect=AssertionError("append must not send Ctrl+V")), \
             patch("studio_window_writer.dispatch", side_effect=self._dispatch), \
             patch.object(outbox.time, "sleep"):
            outbox._background_write(self.writer, original, expected, 7)
        self.assertEqual(self.editor, expected)
        self.assertEqual(self.units, self._units(suffix.replace("\n", "\u2029")))

    def test_background_append_uses_native_unicode_units_for_plain_text(self):
        self._run_append("已有原稿", "追加内容")

    def test_background_append_uses_paragraph_separator_for_newline(self):
        self._run_append("已有原稿", "第一行\n第二行")

    def test_background_append_preserves_verified_prefix_and_does_not_overwrite_it(self):
        original = "已核验的长原稿"
        self._run_append(original, "·补充")
        self.assertTrue(self.editor.startswith(original))

    def test_background_append_preserves_a_legitimate_single_letter_v(self):
        self._run_append("已有原稿", "V")

    def test_background_append_rejects_a_human_editor_change_before_input(self):
        self.editor = "人类刚改的草稿"
        with patch.object(outbox, "_guard", return_value=True), \
             patch.object(outbox.fields, "editor", side_effect=lambda _target: self.editor), \
             patch("studio_image_clipboard.text_lease", side_effect=AssertionError("no clipboard")), \
             patch.object(outbox, "_directed_key", side_effect=AssertionError("no Ctrl+V")), \
             patch("studio_window_writer.dispatch", side_effect=self._dispatch):
            with self.assertRaisesRegex(outbox.TextOutboxError, "输入前草稿已变化"):
                outbox._background_write(self.writer, "已有原稿", "已有原稿·追加", 7)
        self.assertEqual(self.editor, "人类刚改的草稿")
        self.assertEqual(self.units, [])

    def test_background_append_stops_when_input_tick_changes(self):
        self.editor = "已有原稿"
        tick = {"value": 7}

        def guard(*_args):
            return tick["value"] == 7

        def dispatch_then_change(hwnd, message, unit, flags):
            self._dispatch(hwnd, message, unit, flags)
            tick["value"] = 8

        with patch.object(outbox, "_guard", side_effect=guard), \
             patch.object(outbox.fields, "editor", side_effect=lambda _target: self.editor), \
             patch("studio_image_clipboard.text_lease", side_effect=AssertionError("no clipboard")), \
             patch.object(outbox, "_directed_key", side_effect=AssertionError("no Ctrl+V")), \
             patch("studio_window_writer.dispatch", side_effect=dispatch_then_change), \
             patch.object(outbox.time, "sleep"):
            with self.assertRaises(outbox.TextOutboxError):
                outbox._background_write(self.writer, "已有原稿", "已有原稿·追加", 7)
        self.assertTrue(self.editor.startswith("已有原稿"))
        self.assertNotIn("V", self.editor)


if __name__ == "__main__":
    import unittest

    unittest.main()
