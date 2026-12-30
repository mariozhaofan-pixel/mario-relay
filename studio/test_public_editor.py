"""Offline checks for the public editor proof helpers."""
from __future__ import annotations

import unittest

from private_exact_preview import Lease, approved, begin, canonical
from studio_send import Desktop, deliver, exact_source, primitives, queued_visible, request_visible
from group_1859_once import boxes, red
from wgc_group_reactor import _text_boxes, semantic_echo_status


class FakeClipboard:
    def __init__(self, value="原有文本"):
        self.value = value
        self.number = 1
        self.pastes = 0
        self.ends = 0

    def seq(self):
        return self.number

    def snapshot(self):
        return self.number, self.value

    def current_text(self, expected):
        return self.value if expected == self.number else None

    def set_text(self, value, expected_seq=None):
        if expected_seq is not None and expected_seq != self.number:
            return None
        self.value = value
        self.number += 1
        return self.number

    def user_keys_idle(self):
        return True

    def combo(self, key):
        self.pastes += key == "V"

    def end(self):
        self.ends += 1

    def restore_owned(self, lease):
        if self.value != lease.owned:
            return False
        self.value = lease.original
        self.number += 1
        return True


class PublicEditorTests(unittest.TestCase):
    def test_primitives_is_public_and_cached(self):
        module = primitives()
        self.assertIs(module, primitives())
        self.assertTrue(callable(module.unicode_input_units))
        self.assertEqual(module.unicode_input_units("A😀"), [65, 0xD83D, 0xDE00])

    def test_delivery_protocol_uses_an_injected_editor_only(self):
        events = []

        class FakeEditor:
            final_text = "答复"

            def focus(self, idle_switch):
                events.append(("focus", idle_switch))

            def stage(self, rows, text):
                events.append(("stage", rows, text))
                return 7

            def click(self, x, y, tick):
                events.append(("click", x, y, tick))

            def confirm(self, rows, text):
                events.append(("confirm", rows, text))
                return True

            def close(self):
                events.append(("close",))

        result = deliver(FakeEditor(), (("left", "问题", 10, "甲", "1"),), "答复", False,
                        lambda: True)
        self.assertEqual(result, ("CONFIRMED", "本机回显已确认"))
        self.assertEqual([event[0] for event in events],
                         ["focus", "stage", "click", "confirm", "close"])

    def test_desktop_guard_stops_without_validity(self):
        target = type("Target", (), {"hwnd": 123})()
        desktop = Desktop(target, lambda: False, None)
        self.assertFalse(desktop.guard())

    def test_text_policy_and_line_endings(self):
        self.assertEqual(canonical("a\r\nb\r"), "a\nb\n")
        self.assertTrue(approved("Unicode 中文\nhttps://example.com/a"))
        self.assertFalse(approved("\x00"))
        self.assertFalse(approved("   "))

    def test_clipboard_lease_restores_only_its_owned_value(self):
        backend = FakeClipboard()
        lease = begin("需要精确粘贴", lambda: True, backend=backend)
        self.assertIsInstance(lease, Lease)
        self.assertEqual(backend.pastes, 1)
        self.assertTrue(lease.restore())
        self.assertEqual(backend.value, "原有文本")
        lease = begin("第二份", lambda: True, backend=backend)
        backend.value = "人工改过"
        self.assertFalse(lease.restore())
        self.assertEqual(backend.value, "人工改过")

    def test_exact_source_requires_unique_original_request(self):
        old = (("left", "旧消息", 100, "甲", "10:00"),
               ("left", "请回这条", 200, "甲", "10:01"))
        now = old + (("right", "答复", 300, None, "10:02"),)
        request = old[-1]
        self.assertTrue(queued_visible(now, request))
        # A new outgoing row means the pre-send source has changed.  The
        # queued predicate still identifies the original request, while the
        # exact source proof correctly declines to authorize a stale draft.
        self.assertFalse(exact_source(old, now, request))
        self.assertTrue(exact_source(old, old, request))
        repeated = now + (("left", "请回这条", 400, "甲", "10:03"),)
        self.assertTrue(queued_visible(repeated, request))
        self.assertFalse(request_visible(repeated, request))

    def test_geometry_helpers_do_not_find_bubbles_in_blank_frame(self):
        import numpy as np
        frame = np.full((912, 362, 3), 30, dtype=np.uint8)
        self.assertFalse(red(frame[:40, :40]))
        self.assertEqual(boxes(frame, False), [])
        self.assertEqual(boxes(frame, True), [])
        self.assertEqual(_text_boxes(frame), [])

    def test_semantic_echo_never_approves_blank_or_busy_editor(self):
        import numpy as np
        frame = np.full((912, 362, 3), 30, dtype=np.uint8)
        self.assertEqual(semantic_echo_status(frame, frame, "答复", lambda *_a, **_k: []), "EDITOR_BUSY")


if __name__ == "__main__":
    unittest.main(verbosity=2)
