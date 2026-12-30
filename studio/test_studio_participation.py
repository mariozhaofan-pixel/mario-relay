"""Offline checks for the high-frequency group participation mode.

The provider below only records the local prompt and returns a structured skip.
No window discovery, network call, credential lookup, or message delivery is
performed by these tests.
"""

from pathlib import Path
import tempfile
import unittest

from studio_brain import Brain, ModelAction


class _Provider:
    def __init__(self):
        self.payloads = []

    def __call__(self, system, payload, schema, active, **inputs):
        self.payloads.append(payload)
        return {"action": "skip", "reply": ""}


class ParticipationPromptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="studio-participation-")
        self.trace = {}
        self.provider = _Provider()
        self.brain = Brain(
            Path(self.temp.name) / "brain.sqlite3",
            provider=self.provider,
            public_verify=False,
        )

    def tearDown(self):
        self.brain.close()
        self.temp.cleanup()

    def reply(self, latest, *, kind="group"):
        result = self.brain.reply(
            "synthetic-group" if kind == "group" else "synthetic-private",
            kind,
            latest,
            [],
            on_context=self.trace.update,
        )
        self.assertIsInstance(result, ModelAction)
        self.assertEqual(result.action, "skip")
        return self.provider.payloads[-1]["request"]

    def test_realtime_mode_prompts_high_frequency_participation(self):
        request = self.reply("有人问这个工具怎么装？")
        self.assertEqual(self.trace["groupParticipation"], "active")
        self.assertIn("高频实时", request)
        self.assertNotIn("群聊默认旁听", request)
        self.assertNotIn("未必需要发言", request)
        self.assertNotIn("只对当前一段话题回复一次", request)

    def test_cooldown_mode_is_explicit_and_toggle_restores_realtime(self):
        self.brain.set_group_cooldown(True)
        cooled = self.reply("有人补充了一个问题")
        self.assertIn("群聊默认旁听", cooled)
        self.assertEqual(self.trace["groupParticipation"], "quiet")
        self.brain.set_group_cooldown(False)
        realtime = self.reply("继续补充一个问题")
        self.assertIn("高频实时", realtime)
        self.assertEqual(self.trace["groupParticipation"], "active")
        self.assertNotIn("群聊默认旁听", realtime)
        self.assertNotIn("未必需要发言", realtime)

    def test_private_prompt_has_no_group_participation_policy(self):
        request = self.reply("帮我看一下这个报错", kind="dm")
        self.assertNotIn("groupParticipation", self.trace)
        self.assertNotIn("高频实时", request)
        self.assertNotIn("群聊默认旁听", request)
        self.assertNotIn("未必需要发言", request)

    def test_model_can_still_skip_an_explicit_stop_request(self):
        request = self.reply("@Mario 先别接了")
        self.assertIn("即使点名也选 skip", request)


if __name__ == "__main__":
    unittest.main()
