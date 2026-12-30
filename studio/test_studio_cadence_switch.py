"""Neither mode needs a desktop, a remote provider, or a real receipt."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from studio_app import Problem, Studio
from studio_capture import Target
from studio_runtime import Channel, Runtime


class ReplyMode(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = Studio(self.root, discover=lambda: [])
        self.addCleanup(lambda: self.app.close())
        self.runtime = self.app.runtime
        self.runtime.clock = lambda: 100.0

    def toggle(self, enabled):
        self.assertEqual(self.app.post("group-cooldown", {"enabled": enabled}),
                         {"ok": True, "groupCooldown": enabled})

    def test_realtime_default_and_local_preference_survives_restart(self):
        self.assertIs(self.app.state()["groupCooldown"], False)
        route = self.app.brain.route_mode
        for value in (True, False):
            self.toggle(value)
            self.app.close()
            self.app = Studio(self.root, discover=lambda: [])
            self.assertIs(self.app.state()["groupCooldown"], value)
            self.assertIs(self.app.runtime.group_cooldown, value)
            self.assertEqual(self.app.brain.route_mode, route)

    def test_invalid_requests_preserve_the_previous_mode(self):
        self.toggle(True)
        for data in ({}, {"enabled": "false"}, {"enabled": 1}, {"enabled": None}):
            with self.assertRaises(Problem):
                self.app.post("group-cooldown", data)
            self.assertIs(self.app.state()["groupCooldown"], True)

    def group(self, name):
        c = Channel(Target(name, "合成测试窗口", 100, 2, 3, 4, "group", True, 360, 911), "group")
        c.baseline = True
        c.rows = (("left", "基线", 180, "甲", None), ("right", "早前答复", 240, None, None))
        c.native_ids = {row[2]: str(row[2]) for row in c.rows}
        self.runtime.channels[name] = c
        return c

    def incoming(self, c, text):
        rows = c.rows + (("left", text, c.rows[-1][2]+60, "甲", None),)
        self.runtime.observe(c, rows, native_ids={r[2]: str(r[2]) for r in rows})

    @patch.object(Runtime, "join_delay", staticmethod(lambda *_: 0))
    def test_realtime_does_not_collect_while_a_previous_turn_is_in_flight(self):
        c = self.group("first")
        c.group_reply_after = 110
        entered, second, release = threading.Event(), threading.Event(), threading.Event()
        def decide(scope, kind, text, *args, **kwargs):
            if text == "上一条问题":
                entered.set()
                release.wait(3)
            else:
                second.set()
            return None
        self.app.brain.reply = decide
        try:
            self.incoming(c, "上一条问题")
            self.assertTrue(entered.wait(2))
            self.incoming(c, "另一条新问题")
            self.assertTrue(second.wait(2))
            self.assertEqual(c.stats["group_collected"], 0)
        finally:
            release.set()

    @patch.object(Runtime, "join_delay", staticmethod(lambda *_: 0))
    def test_disable_releases_one_batch_per_window_without_replaying(self):
        self.toggle(True)
        a, b = self.group("first"), self.group("second")
        a.group_reply_after = b.group_reply_after = 110
        calls, done = {}, threading.Event()
        def decide(scope, kind, text, *args, **kwargs):
            calls.setdefault(scope, []).append([t for _, t in kwargs["group_batch"]])
            if len(calls) == 2:
                done.set()
            return None
        self.app.brain.reply = decide
        for c in (a, b):
            self.incoming(c, c.target.id+" 第一句")
            self.incoming(c, c.target.id+" 补充问题？")
        self.assertFalse(calls)
        self.runtime.send_event.clear()
        self.toggle(False)
        self.assertTrue(self.runtime.send_event.is_set())
        with self.runtime.lock:
            for c in (a, b):
                self.assertEqual(c.group_reply_after, 0)
                self.runtime.promote_group_job(c)
                self.runtime.promote_group_job(c)
                self.assertFalse(any(j.deferred for j in c.group_jobs))
        self.assertTrue(done.wait(2))
        self.assertEqual(calls, {s: [[s+" 第一句", s+" 补充问题？"]] for s in ("first", "second")})
