"""Synthetic regressions for group cadence, batching, and attention routing.

The fixtures model ordinary window rows only.  They never discover a window,
read a screen, call a provider over the network, or send a message.
"""
from __future__ import annotations

from pathlib import Path
import json
import tempfile
import threading
import time
import unittest

import studio_capture as capture
from studio_brain import Brain, group_batch_text
from studio_runtime import Channel, Runtime
from unittest.mock import patch


def _target(scope: str, kind: str):
    return capture.Target(scope, "演示窗口", 100, 2, 3, 4, kind, True, 360, 911)


def _row(text: str, y: int, speaker: str | None, *, side: str = "left"):
    return (side, text, y, speaker, f"synthetic-{y}")


class _Clock:
    def __init__(self):
        self.value = 100.0

    def __call__(self):
        return self.value

    def advance(self, seconds: float):
        self.value += seconds


class _Brain:
    def __init__(self, root: str):
        self.db_path = Path(root) / "brain.sqlite3"
        self.context = None
        self.public_verify = False
        self.calls: list[tuple[tuple, dict]] = []
        self.called = threading.Event()

    def reply(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        self.called.set()
        return "合并后的合成答复"


class _Provider:
    def __init__(self):
        self.payloads = []
        self.inputs = []

    def __call__(self, system, payload, schema, active, **inputs):
        self.payloads.append(payload)
        self.inputs.append(inputs)
        return {"action": "reply", "reply": "一次合并答复"}


class GroupCadenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="studio-public-group-")
        self.clock = _Clock()
        self.brain = _Brain(self.temp.name)
        self.runtime = Runtime(
            self.brain,
            Path(self.temp.name) / "receipts.sqlite3",
            transport=lambda *_: None,
            clock=self.clock,
        )
        self.runtime.set_group_cooldown(True)
        self.addCleanup(self.runtime.close)
        self.addCleanup(self.temp.cleanup)

    def _channel(self, scope="synthetic-group", kind="group"):
        channel = Channel(_target(scope, kind), kind)
        channel.baseline = True
        channel.rows = (
            _row("基线消息", 180, "成员A"),
            _row("之前答复", 240, None, side="right"),
        )
        channel.native_ids = {row[2]: f"native-{row[2]}" for row in channel.rows}
        self.runtime.channels[channel.target.id] = channel
        return channel

    def _append(self, channel, *rows):
        after = channel.rows + rows
        ids = {row[2]: f"native-{row[2]}" for row in after}
        self.runtime.observe(channel, after, native_ids=ids)

    def _wait_for_calls(self, count=1):
        deadline = time.monotonic() + 2
        while len(self.brain.calls) < count and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertGreaterEqual(len(self.brain.calls), count)

    def test_group_burst_waits_for_cooldown_and_replies_once_with_ordered_batch(self):
        channel = self._channel()
        channel.group_reply_after = self.clock() + 10

        self._append(channel, _row("第一条问题", 300, "成员A"))
        self._append(channel, _row("补充第二条", 400, "成员B"))
        time.sleep(0.08)
        self.assertEqual(self.brain.calls, [])
        self.assertTrue(any(job.deferred is not None for job in channel.group_jobs))

        self.clock.advance(10)
        self.runtime.promote_group_job(channel)
        self._wait_for_calls()
        self.assertEqual(len(self.brain.calls), 1)
        batch = self.brain.calls[0][1].get("group_batch")
        self.assertEqual([text for _, text in batch], ["第一条问题", "补充第二条"])
        self.assertEqual(len({label for label, _ in batch}), 2)

    def test_cooldown_is_scoped_to_each_window(self):
        cooling = self._channel("synthetic-cooling")
        cooling.group_reply_after = self.clock() + 10
        other = self._channel("synthetic-other")
        private = self._channel("synthetic-private", "dm")
        private.group_reply_after = self.clock() + 10

        self._append(cooling, _row("群一暂缓", 300, "成员A"))
        self._append(other, _row("群二问题", 300, "成员B"))
        self._append(private, _row("私聊问题", 300, None))
        self._wait_for_calls(2)
        self.assertEqual({call[0][2] for call in self.brain.calls}, {"群二问题", "私聊问题"})
        self.assertTrue(any(job.deferred is not None for job in cooling.group_jobs))

    def test_reset_drops_a_collected_burst(self):
        channel = self._channel()
        channel.group_reply_after = self.clock() + 10
        self._append(channel, _row("尚未到时间", 300, "成员A"))
        self.assertEqual(self.brain.calls, [])

        self.runtime.reset(channel, "重新建立合成基线")
        self.clock.advance(20)
        self.runtime.promote_group_job(channel)
        time.sleep(0.08)
        self.assertEqual(self.brain.calls, [])
        self.assertEqual(channel.group_jobs, {})


class GroupAttentionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="studio-public-attention-")
        self.provider = _Provider()
        self.brain = Brain(Path(self.temp.name) / "brain.sqlite3",
                           provider=self.provider, public_verify=False)
        self.addCleanup(self.brain.close)
        self.addCleanup(self.temp.cleanup)

    def test_batch_is_bounded_and_unknown_labels_are_anonymized(self):
        batch = tuple((f"内部昵称{i}", f"消息{i}-" + "内容" * 70) for i in range(1, 12))
        rendered = group_batch_text(batch)
        self.assertNotIn("内部昵称1", rendered)
        self.assertNotIn("内部昵称2", rendered)
        self.assertIn("群成员：", rendered)
        self.assertLessEqual(len(rendered), 900)

    def test_group_prompt_uses_one_cadence_decision(self):
        self.brain.set_group_cooldown(True)
        batch = (
            ("本轮发言人", "我在做一个开源工具"),
            ("群成员1", "能看看这个报错吗"),
            ("非公开昵称", "先别急"),
            ("群成员2", "\ufffc"),
        )
        result = self.brain.reply(
            "synthetic-group", "group", "能看看这个报错吗", [], group_batch=batch,
        )
        self.assertEqual(result, "一次合并答复")
        request = self.provider.payloads[-1]["request"]
        self.assertIn("十秒内合并的群消息", request)
        self.assertIn("以最新纠正为准", request)
        self.assertIn("普通寒暄、群友互聊、单个反应和无关消息选 skip", request)
        context = self.provider.inputs[-1]["project_text"]
        self.assertIn("本轮发言人：我在做一个开源工具", context)
        self.assertIn("群成员1：能看看这个报错吗", context)
        self.assertIn("群成员2：（图片或表情）", context)
        self.assertNotIn("非公开昵称", context)

    def test_group_batch_is_not_carried_into_private_prompt(self):
        self.brain.reply(
            "synthetic-private", "dm", "帮我看一下", [],
            group_batch=(("群成员1", "不能进入私聊"),),
        )
        request = self.provider.payloads[-1]["request"]
        self.assertNotIn("十秒内合并的群消息", request)
        self.assertNotIn("不能进入私聊", str(self.provider.inputs[-1]))


if __name__ == "__main__":
    unittest.main()
