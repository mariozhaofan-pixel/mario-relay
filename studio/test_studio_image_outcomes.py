"""Conversation-local image outcomes and the Grok / OpenLux boundary."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

import studio_media as media
from studio_brain import Brain
from studio_openlux import ImageFailure, ImageService, _request, failure_message
from studio_runtime import Channel, GroupJob, ImageRequest, Receipts, Runtime


class ImageOutcomeTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.brain = Brain(root / "knowledge.sqlite3", image_service=object(), public_verify=False)
        self.addCleanup(self.brain.close)
        self.runtime = Runtime(self.brain, root / "receipts.sqlite3")
        self.addCleanup(self.runtime.close)
        target = SimpleNamespace(id="group-a", title="Example", hwnd=1)
        self.room = Channel(target, "group", baseline=True)
        self.room.rows = (("left", "前面的消息", 90, "b"), ("left", "刚才那张怎么样了", 190, "a"))

    def test_followup_keeps_rejection_with_its_speaker_and_does_not_render(self):
        room, runtime = self.room, self.runtime
        failure = dict(imageAction="edit", imageError="POLICY", imageAttempts=1, imageClicks=0,
                       imagePhase="图片服务拒绝此请求 · 400")
        prior = ImageRequest("a", "修改附图", failure, runtime.clock(), "photo")
        room.image_runs.append(prior)
        self.assertIsNone(room.previous_image("b", runtime.clock()))
        self.assertIsNone(room.previous_image("a", runtime.clock() + 901))
        self.assertIsNone(Channel(SimpleNamespace(id="group-b"), "group").previous_image("a", runtime.clock()))
        latest = room.rows[-1]
        job = GroupJob(latest, {})
        room.group_jobs[job] = job
        with patch.object(self.brain, "reply", return_value=media.ModelAction("draw", "旧要求")) as reply, \
                patch.object(self.brain, "image_relation", return_value="same") as relation, \
                patch.object(runtime.images, "submit") as submit:
            runtime.reason(room, room.seq, room.rows, runtime.clock() + 30, latest, None, job)
        status = reply.call_args.kwargs["image_task"]["status"]
        self.assertEqual(status, "这张图没过，换一张试试吧")
        self.assertEqual(relation.call_args.kwargs["previous_status"], status)
        submit.assert_not_called()
        self.assertEqual(job.turn["providerStatus"], "image_followup")
        self.assertEqual(len(room.image_runs), 1)

    def test_new_request_after_rejection_runs_once(self):
        room, runtime = self.room, self.runtime
        room.image_runs.append(ImageRequest("a", "旧要求", dict(imageError="POLICY", imageAction="edit"),
                                            runtime.clock(), "photo"))
        latest = ("left", "另外画一张森林海报", 230, "a")
        room.rows += (latest,)
        job = GroupJob(latest, {})
        room.group_jobs[job] = job
        with patch.object(self.brain, "reply", return_value=media.ModelAction("draw", "森林海报")), \
                patch.object(self.brain, "image_relation", return_value="new"), \
                patch.object(runtime.images, "submit") as submit:
            runtime.reason(room, room.seq, room.rows, runtime.clock() + 30, latest, None, job)
        submit.assert_called_once_with(runtime.render_image, room, job, "森林海报", None)
        self.assertEqual(len(room.image_runs), 2)

    def test_caption_with_attached_mention_uses_reference_and_history(self):
        details = {}
        latest = "把他们改成背靠背站着@Mario"
        image = b"synthetic-photo"
        task = dict(request="旧要求", status="这张图没过，换一张试试吧")
        with patch.object(self.brain, "_provider_call", side_effect=[
                {"delivery": "edit"}, {"prompt": "保留原图人物，改为背靠背站着"}]) as provider:
            answer = self.brain.reply("group-a", "group", latest, [], image=image, visual_kind="image",
                                      image_task=task, on_context=details.update)
        self.assertEqual(provider.call_count, 2)
        plan, brief = provider.call_args_list
        self.assertTrue(plan.args[1]["targeted_mention"])
        self.assertEqual(plan.args[1]["image_task"], task)
        self.assertEqual(plan.args[1]["latest"], "把他们改成背靠背站着")
        self.assertIs(brief.kwargs["image"], image)
        self.assertEqual((answer.action, details["visualDelivery"], details["imageTool"]),
                         ("edit", "edit", "openlux_edit_image"))
        for ordinary in ("test@Mario", "这是转述\n引用@Mario", "文字@MarioPlus"):
            self.assertFalse(media.addressed(ordinary))
            self.assertEqual(media.with_address(ordinary), ordinary)

    def test_brief_refusal_is_not_an_image_service_attempt(self):
        job = GroupJob(self.room.rows[-1], dict(assetRoute="director_edit", delivery="image",
                                               providerStatus="provider_refusal"))
        self.runtime.failed_image_plan(self.room, job)
        self.runtime.failed_image_plan(self.room, job)
        self.assertEqual(len(self.room.group_jobs), 1)
        result = self.room.last_image_failure
        self.assertEqual((result["stage"], result["action"], result["attempts"], result["http"]),
                         ("grok", "edit", 0, 0))
        self.assertEqual(self.room.ready[2], "这张图没过，换一张试试吧")

    def test_notice_evidence_survives_restart_without_resubmission(self):
        runtime, room = self.runtime, self.room
        error = ImageFailure("POLICY", 400)
        turn = dict(imageAction="edit", imageAttempts=1)
        self.assertTrue(runtime.image_failure(room, error, turn, "render-a"))
        self.assertFalse(runtime.image_failure(room, error, turn, "render-a"))
        ticket = room.staged_job.ticket
        self.assertTrue(runtime.receipts.advance(ticket, "QUEUED", "ARMED"))
        receipts = Receipts(runtime.receipts.path)
        self.assertEqual(receipts.last_image_failure("group-a")["feedback"], "unknown")
        self.assertFalse(receipts.last_image_failure("group-b"))
        self.assertFalse(runtime.image_failure(room, error, turn, "render-a"))
        image = receipts.reserve("group-a", "generated-image-next")
        self.assertTrue(receipts.advance(image, "QUEUED", "ARMED"))
        self.assertTrue(receipts.advance(image, "ARMED", "CONFIRMED"))
        self.assertFalse(receipts.last_image_failure("group-a"))

    def test_original_edit_rejection_through_both_provider_boundaries(self):
        room, runtime = self.room, self.runtime
        service = self.brain.image_service = ImageService()
        service._publish(generated=True)
        runtime.ocr = lambda: object()
        data = BytesIO()
        Image.new("RGB", (640, 360), "teal").save(data, format="JPEG")
        source = data.getvalue()
        ref = media.Reference("event-id", "image", runtime.clock(), b"preview",
                              speaker="a", original=source, original_source="原图")
        caption = ("left", "让附图中的人拿一把雨伞@Mario", 240, "a")
        room.rows += (caption,)
        job = GroupJob(caption, {}, visual_reference=ref)
        room.group_jobs[job] = job
        with patch.object(self.brain, "_provider_call", side_effect=[
                {"delivery": "edit"}, {"prompt": "保留附图人物，增加一把雨伞"}]) as grok, \
                patch.object(media, "group_visual_allowed", return_value=True), \
                patch.object(runtime.images, "submit", side_effect=lambda fn, *args: fn(*args)), \
                patch("studio_openlux._credential", return_value="fixture"), \
                patch("requests.request") as post:
            response = post.return_value.__enter__.return_value
            response.status_code = 400
            response.json.return_value = {"error": {"code": "content_policy_violation", "message": "private"}}
            runtime.reason(room, room.seq, room.rows, runtime.clock() + 30, caption, ref, job)
        self.assertEqual(grok.call_count, 2)
        self.assertEqual(grok.call_args.kwargs["image"], source)
        post.assert_called_once()
        self.assertTrue(post.call_args.args[1].endswith("/images/edits"))
        self.assertEqual(post.call_args.kwargs["data"]["n"], 1)
        attached = post.call_args.kwargs["files"]["image"][1]
        with Image.open(BytesIO(attached)) as uploaded:
            self.assertEqual(uploaded.size, (640, 360))
        self.assertEqual(service.state()["state"], "available")
        self.assertNotEqual(service.state()["label"], "已出图")
        self.assertEqual(room.last_image_failure["attempts"], 1)
        self.assertEqual(room.last_image_failure["feedback"], "pending")
        self.assertEqual(room.ready[2], "这张图没过，换一张试试吧")
        self.assertEqual(len(room.group_jobs), 1)
        self.assertFalse(room.staged_job.picture)

    def test_http_400_does_not_always_mean_bad_reference(self):
        for reason, expected in (("moderation_blocked", "POLICY"), ("bad_size", "INVALID_REQUEST")):
            with self.subTest(reason=reason), patch("requests.request") as request:
                res = request.return_value.__enter__.return_value
                res.status_code = 400
                res.json.return_value = {"error": {"code": reason, "message": "private detail"}}
                with self.assertRaises(ImageFailure) as failure:
                    _request("/images/edits", "fixture", body={"n": 1}, reference=b"fixture")
                request.assert_called_once()
                self.assertEqual(failure.exception.code, expected)
                message = failure_message(expected, "edit")
                self.assertNotIn("private detail", message)
                self.assertEqual("换一张" in message, expected == "POLICY")
        self.assertNotIn("换一张", failure_message("POLICY", "draw"))
        self.assertNotIn("换一张", failure_message("MODEL_TIMEOUT", "edit"))
        self.assertFalse(failure_message("CANCELLED", "edit"))
