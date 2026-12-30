"""Offline routing and conversational attribution across a complete provider request."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import relay_grok_api as api
from studio_brain import Brain
from studio_media import ModelAction


class GroupDeliberation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "session.db"
        self.brain = Brain(self.db, rag_query=lambda *a: {}, image_service=object(), public_verify=False)
        self.addCleanup(self.brain.close)
        self.trace = {}
        self.calls = []

    def request(self, _session, method, endpoint, *, data, timeout):
        self.calls.append(json.loads(json.dumps(data)))
        output = dict(action="skip", deliverable="text", reply="", prompt="")
        if "task" in data["text"]["format"]["schema"]["properties"]:
            output = {"task": "same"}
        return {"status": "completed", "model": data["model"],
                "output": [{"type": "message", "role": "assistant", "content": [
                    {"type": "output_text", "text": json.dumps(output)}]}],
                "usage": {"input_tokens": 3, "output_tokens": 1}}

    def ask(self, text, **kwargs):
        with patch.object(api, "load_config", return_value={"model": "grok-4.7"}), \
             patch.object(api, "request", side_effect=self.request), patch.object(api, "record_usage"):
            result = self.brain.reply("room", "group", text, [], received_at=200,
                                      speaker="a", on_context=self.trace.update, **kwargs)
        self.assertIsInstance(result, ModelAction)
        self.assertEqual(result.action, "skip")
        self.assertEqual(len(self.calls), 1)
        body = self.calls[0]
        self.assertEqual(body["model"], "grok-4.7")
        self.assertEqual(body["reasoning"]["effort"], "low")
        self.assertEqual(self.trace["modelRoute"], "main")
        self.assertEqual(self.trace["providerStatus"], "skip")
        content = body["input"][-1]["content"]
        return json.loads(content[-1]["text"]), "\n".join(row["text"] for row in content[:-1])

    def test_peer_quote_retains_adjacent_exchange_but_is_not_an_order(self):
        store = self.brain.context
        store.append("elsewhere", "left", "异窗资料", speaker="b", at=192)
        store.append("room", "left", "上次活动", speaker="c", at=5)
        store.append("room", "left", "报名分公开组和邀请组", speaker="b", at=185)
        store.append("room", "left", "邀请组要单独申请", speaker="b", at=190)
        cursor = store.append("room", "left", "两组都能参加吗", speaker="a", at=198)
        store.append("room", "left", "尚未发生的话题", speaker="b", at=199)
        payload, background = self.ask("两组都能参加吗\n某个昵称：邀请组要单独申请", context_before=cursor)
        self.assertEqual(payload["latest"], "两组都能参加吗")
        self.assertEqual(payload["reference"], {"role": "user", "text": "邀请组要单独申请"})
        self.assertIn("群友之间的对话", payload["request"])
        self.assertIn("先弄清具体平台", payload["request"])
        self.assertIn("报名分公开组和邀请组", background)
        self.assertEqual(self.trace["quoteRole"], "user")
        for text in ("某个昵称", "异窗资料", "上次活动", "尚未发生的话题"):
            self.assertNotIn(text, str(payload) + background)

    def test_direct_correction_retains_our_answer_and_can_end_silently(self):
        store = self.brain.context
        store.append("room", "left", "你看过流程吗", speaker="a", at=180)
        store.append("room", "right", "我以为是周一", at=185)
        store.append("room", "left", "时间改到周三了", speaker="a", at=191)
        payload, background = self.ask("@Mario 等下，这段先别接了")
        self.assertTrue(payload["targeted_mention"])
        self.assertNotIn("直接点名问你", payload["request"])
        self.assertIn("即使点名也选 skip", payload["request"])
        self.assertIn("我以为是周一", background)
        self.assertIn("时间改到周三了", background)
        self.assertEqual(self.trace["backgroundTurns"], 1)

    def test_new_speaker_has_no_unrelated_background(self):
        self.brain.context.append("room", "left", "无关的订单", speaker="b", at=190)
        self.brain.context.append("room", "right", "另一人的回复", at=195)
        payload, background = self.ask("@Mario 你是谁")
        self.assertFalse(payload["recent"])
        self.assertFalse(background)

    def test_auxiliary_image_decision_and_explicit_opt_in(self):
        self.assertEqual(self.brain.route_mode, "main")
        with patch.object(api, "load_config", return_value={"model": "grok-4.7"}), \
             patch.object(api, "request", side_effect=self.request), patch.object(api, "record_usage"):
            for mode in ("main", "auto"):
                self.brain.set_route(mode)
                self.brain.image_relation("group", "做一张海报", "字再大点", lambda: True)
        self.assertEqual([b["model"] for b in self.calls], ["grok-4.7", "grok-4.3"])
        self.assertEqual([b["reasoning"]["effort"] for b in self.calls], ["low", "none"])


if __name__ == "__main__":
    unittest.main()
