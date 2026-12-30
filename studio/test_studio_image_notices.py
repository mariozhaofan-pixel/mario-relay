"""One-shot image feedback with an isolated receipt ledger and a fake writer."""
from __future__ import annotations

from contextlib import ExitStack, closing
from io import BytesIO
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

import studio_capture as capture
import studio_media as media
import studio_runtime as runtime_module
import studio_send as send
from studio_openlux import ImageFailure
from studio_runtime import Channel, GroupJob, Runtime


def fixture_image():
    buffer = BytesIO()
    Image.new("RGB", (48, 64), "navy").save(buffer, format="PNG")
    return buffer.getvalue()


REFERENCE = fixture_image()


class Target:
    id = "image-notice-group"
    title = "脱敏测试群"
    hwnd = 1
    pid = 2
    born_high = 3
    born_low = 4
    kind = "group"
    available = True
    client_width = 360
    client_height = 911


class SecondTarget(Target):
    id = "image-notice-other"
    title = "另一个脱敏测试群"


class FailingBrain:
    def __init__(self, root: Path):
        self.db_path = root / "brain.sqlite3"

    def render(self, _kind, _prompt, mode, _active, source, *, on_request, **_kwargs):
        if mode != "edit" or not source:
            raise AssertionError("expected edit with source image")
        on_request("test-model")
        raise ImageFailure("POLICY", 400)


class NullWriter:
    background = True
    id = Target.id
    click_count = 0
    preview_count = 0
    echo_count = 0
    sent_units = 0
    unchanged = True
    active_at_start = False

    def close(self):
        return None


def rows():
    return (
        ("left", "成员请求", 100, "speaker-a", None),
        ("right", "上一条回复", 200, None, None),
    )


class ImageNoticeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mario-image-notice-")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.runtime = Runtime(
            FailingBrain(root),
            root / "receipts.sqlite3",
            transport=lambda *_args: NullWriter(),
        )
        self.runtime.ocr = lambda: object()
        self.channel = Channel(Target(), "group")
        self.channel.baseline = True
        self.channel.rows = rows()
        self.channel.seq = 1
        self.runtime.channels[Target.id] = self.channel
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch.object(capture, "verify", return_value=True))
        self.patches.enter_context(patch.object(runtime_module, "window_ready", return_value=True))
        self.patches.enter_context(patch.object(runtime_module, "in_foreground", return_value=True))
        self.patches.enter_context(patch.object(send, "idle", return_value=True))
        self.addCleanup(self.runtime.images.shutdown, wait=True)
        self.addCleanup(self.runtime.close)

    def _render_failed_once(self):
        turn = {"imageAction": "edit", "imageAttempts": 0, "imageClicks": 0}
        job = GroupJob(self.channel.rows[-1], turn)
        self.channel.turn = turn
        self.channel.group_jobs[job] = job
        self.runtime.render_image(self.channel, job, "脱敏画面说明", REFERENCE)
        notices = [item for item in self.channel.group_jobs if item.feedback is not None]
        self.assertEqual(len(notices), 1)
        return notices[0]

    def _notice_receipts(self):
        with closing(sqlite3.connect(self.runtime.receipts.path)) as db:
            return db.execute(
                "SELECT ticket, phase FROM studio_receipts "
                "WHERE scope=? AND ticket LIKE 'notice-%' ORDER BY at",
                (Target.id,),
            ).fetchall()

    def _deliver_notice(self, phase):
        sent = []

        def deliver(writer, _rows, text, idle_switch, arm):
            self.assertTrue(writer.local_work)
            sent.append((text, idle_switch))
            self.assertTrue(arm())
            writer.click_count = 1
            return phase, "本机回显已确认" if phase == "CONFIRMED" else "回显未确认，不重发"

        return sent, deliver

    def test_policy_render_failure_creates_one_human_notice_and_confirmed_once(self):
        self._render_failed_once()
        self.assertEqual(self.channel.last_image_failure["code"], "POLICY")
        self.assertEqual(self.channel.last_image_failure["feedback"], "pending")
        sent, deliver = self._deliver_notice("CONFIRMED")

        with patch.object(send, "deliver", side_effect=deliver):
            self.runtime.attempt(self.channel)
            self.runtime.attempt(self.channel)

        self.assertEqual(sent, [("这张图没过，换一张试试吧", False)])
        self.assertEqual(self.channel.last_image_failure["feedback"], "confirmed")
        self.assertEqual(self.channel.stats["image_requests"], 1)
        self.assertEqual(self.runtime.receipts.last_image_failure(Target.id), self.channel.last_image_failure)
        receipts = self._notice_receipts()
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0][1], "CONFIRMED")

    def test_unknown_notice_is_terminal_and_never_retried(self):
        self._render_failed_once()
        sent, deliver = self._deliver_notice("UNKNOWN")

        with patch.object(send, "deliver", side_effect=deliver):
            self.runtime.attempt(self.channel)
            self.runtime.attempt(self.channel)

        self.assertEqual(len(sent), 1)
        receipts = self._notice_receipts()
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0][1], "UNKNOWN")

    def test_successful_render_queues_only_the_picture(self):
        turn = {"imageAction": "edit"}
        job = GroupJob(self.channel.rows[-1], turn)
        self.channel.group_jobs[job] = job
        with patch.object(self.runtime.brain, "render", return_value=media.ImageDraft(REFERENCE, "edit")):
            self.runtime.render_image(self.channel, job, "保留画面主体", REFERENCE)
        self.assertIsInstance(self.channel.ready[2], media.ImageDraft)
        self.assertFalse(self._notice_receipts())
        self.assertEqual(len(self.channel.group_jobs), 1)

    def test_failure_is_scoped_and_does_not_clear_existing_human_draft(self):
        other = Channel(SecondTarget(), "group")
        other.baseline = True
        other.rows = rows()
        other.seq = 1
        self.runtime.channels[other.target.id] = other
        human = GroupJob(self.channel.rows[-1], {"phase": "等待发送"})
        human.result = ("人工草稿", None, self.runtime.clock() + 60)
        self.channel.group_jobs[human] = human
        self.channel.staged_job = human
        self.channel.ready = (self.channel.seq, self.channel.rows, "人工草稿", self.runtime.clock() + 60)
        self.channel.waiting_editor = True
        self.channel.continuation = ("human-draft-ticket", 0, None, self.runtime.clock())
        original_ready = self.channel.ready

        accepted = self.runtime.image_failure(
            self.channel, ImageFailure("POLICY", 400),
            {"imageAction": "edit", "imageAttempts": 1},
            "generated-image-scoped",
        )

        self.assertTrue(accepted)
        self.assertIs(self.channel.ready, original_ready)
        self.assertIsNone(other.ready)
        self.assertEqual(other.last_image_failure, {})

    def test_stopped_or_read_only_channel_gets_no_feedback_ticket(self):
        self.channel.stop.set()
        self.assertFalse(
            self.runtime.image_failure(
                self.channel, ImageFailure("POLICY", 400),
                {"imageAction": "edit"}, "generated-image-stopped",
            )
        )
        self.assertEqual(self._notice_receipts(), [])
        self.channel.stop.clear()
        self.channel.read_only = True
        self.assertFalse(
            self.runtime.image_failure(
                self.channel, ImageFailure("POLICY", 400),
                {"imageAction": "edit"}, "generated-image-readonly",
            )
        )
        self.assertEqual(self._notice_receipts(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
