"""Synthetic source-proof regressions for repaint, recheck, and queue state."""
from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import patch

import studio_send as send
import studio_text_outbox as outbox


def _rows():
    return (
        ("left", "上方旧消息", 120, "成员A", "10:00"),
        ("left", "中间旧消息", 180, "成员B", "10:01"),
        ("left", "请核对这一条", 240, "成员A", "10:02"),
        ("left", "底部保留一", 300, "成员B", "10:03"),
        ("left", "底部保留二", 360, "成员A", "10:04"),
    )


class SourceAndQueueTests(unittest.TestCase):
    def test_queued_request_survives_old_bubble_repaint_but_exact_source_holds(self):
        before = _rows()
        current = (("left", "上方重绘后的消息", 120, "成员A", "10:00"), *before[1:])
        request = before[2]

        self.assertFalse(send.exact_source(before, current, request))
        self.assertTrue(send.queued_visible(current, request))
        self.assertFalse(outbox._local_source_match(before, current, request))

    def test_request_visibility_requires_a_unique_stable_anchor(self):
        rows = _rows()
        request = rows[-1]
        self.assertTrue(send.request_visible(rows, request))
        duplicate = rows + (("left", request[1], 420, request[3], "10:05"),)
        self.assertFalse(send.request_visible(duplicate, request))
        self.assertTrue(send.queued_visible(duplicate, request))

    def test_native_tail_reanchors_after_old_repaint_with_native_field_proof(self):
        before = _rows()
        current = (("left", "上方重绘后的消息", 120, "成员A", "10:00"), *before[1:])
        request = before[2]
        ids = {row[2]: f"uia-{n}" for n, row in enumerate(before)}
        items = []
        for row in before:
            offset = 39 if row[0] == "left" else 18
            items.append({
                "id": ids[row[2]],
                "y": round(row[2] - (offset - 80) * 1.25),
                "text": row[1],
            })
        writer = SimpleNamespace(
            request_native_id=ids[request[2]],
            source_ids=ids,
            target=SimpleNamespace(kind="group", client_width=360),
        )
        with patch.object(outbox.fields, "read", return_value=items), \
             patch("studio_capture.dpi_scale", return_value=1.25):
            self.assertTrue(outbox._native_group_source(writer, before, current, request))

    def test_native_recheck_rejects_changed_request_or_native_identity(self):
        before = _rows()
        current = (("left", "上方重绘后的消息", 120, "成员A", "10:00"), *before[1:])
        request = before[2]
        ids = {row[2]: f"uia-{n}" for n, row in enumerate(before)}
        writer = SimpleNamespace(
            request_native_id=ids[request[2]],
            source_ids={**ids, request[2]: "uia-other"},
            target=SimpleNamespace(kind="group", client_width=360),
        )
        self.assertFalse(outbox._native_group_source(writer, before, current, request))
        changed = (*request[:1], "另一条问题", *request[2:])
        writer.source_ids = ids
        self.assertFalse(outbox._native_group_source(writer, before, current, changed))

    def test_exact_source_accepts_a_small_native_timestamp_shift(self):
        before = _rows()
        shifted = tuple((*row[:2], row[2] + 4, *row[3:]) for row in before)
        self.assertTrue(send.exact_source(before, shifted, before[2]))


if __name__ == "__main__":
    unittest.main()
