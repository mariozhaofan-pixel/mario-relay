"""Offline checks for native visual text staging and double-frame proof."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

import studio_text_outbox as outbox


class VisualStageTests(TestCase):
    def setUp(self):
        self.target = SimpleNamespace(hwnd=101, pid=202, kind="group")
        self.editor = None
        self.units = []

    def _units(self, text):
        encoded = text.encode("utf-16-le")
        return [int.from_bytes(encoded[i:i + 2], "little") for i in range(0, len(encoded), 2)]

    def _dispatch(self, hwnd, message, unit, flags):
        self.assertEqual(hwnd, self.target.hwnd)
        self.units.append(unit)
        self.editor = (self.editor or "") + chr(unit)

    def _writer(self, reads=None):
        frame = np.zeros((912, 362, 3), dtype=np.uint8)
        read_count = {"value": 0}

        def read(**kwargs):
            read_count["value"] += 1
            if reads:
                reads(read_count["value"])
            return frame.copy(), ()

        writer = SimpleNamespace(
            target=self.target,
            h=self.target.hwnd,
            peer=None,
            after_viewer=True,
            empty_writes=0,
            wechat_active=False,
            input_tick=7,
            input_pending=False,
            sent_units=0,
            click_count=0,
            preview_count=0,
            full_copies=0,
            editor_source=None,
            typed=False,
            can_wait=False,
            frame_source=object(),
            remember_text=lambda value: True,
            m=SimpleNamespace(unicode_input_units=self._units, empty=lambda _frame: True),
            read=read,
            _preview=Mock(side_effect=[True, True]),
        )
        return writer

    def _native_only_patches(self):
        return (
            patch.object(outbox, "_guard", return_value=True),
            patch.object(outbox, "_editor_click"),
            patch.object(outbox, "_check_editor"),
            patch.object(outbox, "_retained", return_value=True),
            patch.object(outbox.fields, "editor", side_effect=lambda _target: self.editor),
            patch("studio_image_clipboard.text_lease", side_effect=AssertionError("visual stage must not use clipboard")),
            patch.object(outbox, "_directed_key", side_effect=AssertionError("visual stage must not send Ctrl+V")),
            patch("studio_window_writer.dispatch", side_effect=self._dispatch),
        )

    def test_visual_stage_types_native_units_and_requires_two_full_previews(self):
        writer = self._writer()
        value = "原生输入"
        patches = self._native_only_patches()
        with patches[0], patches[1] as click, patches[2], patches[3], patches[4], patches[5] as lease, patches[6] as key, patches[7]:
            outbox._visual_stage(writer, (), value, 7, staged=False)

        click.assert_called_once()
        lease.assert_not_called()
        key.assert_not_called()
        self.assertEqual(self.editor, value)
        self.assertEqual(self.units, self._units(value))
        self.assertTrue(writer.typed)
        self.assertEqual((writer.full_copies, writer.preview_count), (2, 2))
        self.assertEqual(writer.editor_source, "visual")

    def test_visual_append_proves_the_complete_new_value_before_arming(self):
        from contextlib import ExitStack
        writer=self._writer()
        writer.collect=Mock(return_value="\n补充")
        writer._preview=Mock(side_effect=[True, True, True, True])
        with ExitStack() as stack:
            for guard in self._native_only_patches():
                stack.enter_context(guard)
            stack.enter_context(patch.object(outbox.fields, "editor", return_value=None))
            outbox._visual_stage(writer, (), "初稿", 7, staged=False)
        self.assertEqual(self.editor,"初稿\u2029补充")
        self.assertEqual(writer.owned_text,writer.final_text)
        self.assertEqual(writer.final_text,"初稿\n补充")
        self.assertEqual(writer.full_copies,2)
        self.assertEqual([c.args[1].text for c in writer._preview.call_args_list],
                         ["初稿","初稿","初稿\n补充","初稿\n补充"])

    def test_no_input_retries_only_on_two_empty_frames_and_a_fresh_source_check(self):
        writer=self._writer()
        writer.sent_units=2
        with patch.object(outbox,"_guard",return_value=True), \
             patch.object(outbox,"_retained",return_value=False), \
             patch.object(outbox,"_check_editor") as check, \
             patch.object(outbox.fields,"editor",return_value=None), \
             patch.object(outbox.time,"monotonic",side_effect=[0,.1,.25,.25]):
            with self.assertRaisesRegex(outbox.TextOutboxError,"仍为空"):
                outbox._visual_proof(writer,(),"原稿",7,fresh=True)
        self.assertTrue(writer.can_wait and writer.empty_write)
        self.assertEqual(writer.sent_units,0)
        self.assertFalse(writer.typed)
        check.assert_called_once_with(writer,(),False)

    def test_partial_ink_followed_by_empty_never_retypes_automatically(self):
        writer=self._writer()
        writer.m.empty=Mock(side_effect=[False, True, True])
        with patch.object(outbox,"_guard",return_value=True), \
             patch.object(outbox,"_retained",return_value=False), \
             patch.object(outbox.time,"monotonic",side_effect=[0,.1,.2,.4,6]):
            with self.assertRaisesRegex(outbox.TextOutboxError,"双帧全文核验未通过"):
                outbox._visual_proof(writer,(),"原稿",7,fresh=True)
        self.assertFalse(getattr(writer,"empty_write",False))
        self.assertFalse(writer.can_wait)

    def test_unsupported_surrogate_never_leaves_a_partial_reply(self):
        writer=self._writer()
        with patch("studio_window_writer.dispatch") as write:
            with self.assertRaisesRegex(outbox.TextOutboxError,"特殊字符"):
                outbox._type_suffix(writer,"首行🙂末行","",7)
        self.assertTrue(writer.waiting_native and writer.can_wait)
        self.assertEqual(writer.sent_units,0)
        write.assert_not_called()

    def test_visual_proof_keeps_human_draft_when_latest_frame_no_longer_matches(self):
        def human_edit_on_second_frame(count):
            if count == 2:
                self.editor = "人类刚改的草稿"

        writer = self._writer(human_edit_on_second_frame)
        value = "原生输入"
        patches = self._native_only_patches()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5] as lease, patches[6] as key, patches[7]:
            with self.assertRaisesRegex(outbox.TextOutboxError, "全文逐字核验失败"):
                outbox._visual_stage(writer, (), value, 7, staged=False)

        lease.assert_not_called()
        key.assert_not_called()
        self.assertEqual(self.editor, "人类刚改的草稿")
        self.assertEqual(writer.full_copies, 0)
        self.assertEqual(writer.preview_count, 2)


if __name__ == "__main__":
    import unittest

    unittest.main()
