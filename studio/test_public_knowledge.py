from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import public_skill_catalog
import studio_catalog
import studio_roles
from knowledge import rag, role_index
from knowledge.privacy import current_input, redact
from studio_brain import Brain


class PublicKnowledgeTests(unittest.TestCase):
    def test_example_cards_build_and_query(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "knowledge.sqlite3"
            info = rag.build(rag.EXAMPLE_CARDS, db_path=db)
            self.assertEqual(info["indexed"], 4)
            found = rag.query("工程偏好", "SELF", "engineering", db_path=db)
            self.assertEqual(found["schema"], "mario-relay-local-rag/v1")
            self.assertEqual(len(found["hits"]), 1)
            self.assertEqual(found["hits"][0]["model_summary"], found["hits"][0]["decision"])
            self.assertIn("does not authorize sending", found["fallback"])

    def test_invalid_card_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cards.json"
            path.write_text(json.dumps([{"id": "x"}]), encoding="utf-8")
            with self.assertRaises(ValueError):
                rag.load_cards(path)

    def test_role_words_are_human_facing_triggers(self):
        self.assertEqual(studio_roles.route("你现在是编剧，写一段"), "编剧")
        self.assertEqual(studio_roles.route("你现在是导演，拆分镜"), "导演")
        self.assertIsNone(studio_roles.route("普通聊天"))
        self.assertTrue(studio_roles.screenplay_request("帮我写一个剧本"))
        self.assertTrue(studio_roles.director_request("帮我做分镜"))

    def test_privacy_functions_redact_values_without_topic_filtering(self):
        number = "139" + "0" * 8
        value = f"讨论密码: abcdef123 和手机号 {number}，以及示例话题"
        self.assertIn("示例话题", current_input(value))
        self.assertIn(number, current_input(value))
        self.assertNotIn("abcdef123", redact(value))
        self.assertNotIn(number, redact(value))
        self.assertIn("示例话题", redact(value))

    def test_placeholder_skill_files_are_indexed(self):
        for role in studio_roles.ROLES:
            text = studio_roles.load_skill(role, local=False)
            self.assertIn("占位", text)
            self.assertIn("<PUBLIC_REPOSITORY_URL>", text)
            self.assertIn(role, studio_roles.instruction(role))
        catalog = role_index.catalog()
        self.assertEqual({item["role"] for item in catalog}, {"导演", "编剧"})
        self.assertEqual(public_skill_catalog.route("请用导演规则做角色板")["role"], "导演")

    def test_role_contracts_match_brain_and_harness(self):
        self.assertEqual(studio_roles.WORK_SCHEMA["required"], ["reply", "is_work"])
        self.assertEqual(studio_roles.ASSET_SCHEMA["required"], ["task", "reference_controls", "prompt", "size", "checks"])
        schema, hint = studio_roles.route_options(
            {"type": "object", "properties": {"action": {"type": "string", "enum": ["reply"]}}, "required": ["action"]},
            ["导演"], {"编剧": "原稿"},
        )
        self.assertIn("导演", schema["properties"]["action"]["enum"])
        self.assertIn("编剧全文", schema["properties"]["source"]["enum"])
        self.assertIn("Skill", hint)
        rules, sources, details = studio_roles.prepare("导演", "做角色板", {"编剧": "示例剧本"}, {"source": "编剧全文"})
        self.assertNotIn("<PUBLIC_REPOSITORY_URL>", rules)
        self.assertIn("示例剧本", sources)
        self.assertEqual(details["role"], "导演")

    def test_brain_call_chain_uses_public_role_contract(self):
        calls = []

        def provider(system, payload, schema, active, **kwargs):
            calls.append((payload, schema))
            actions = schema.get("properties", {}).get("action", {}).get("enum", [])
            if "导演" in payload.get("latest", "") and "导演" in actions:
                return {"action": "导演", "reply": "", "prompt": "", "source": "本轮", "style": "沿用", "revision_only": False}
            if "is_work" in schema.get("properties", {}):
                return {"reply": "离线导演稿", "is_work": True}
            return {"action": "reply", "reply": "离线回复", "prompt": ""}

        with tempfile.TemporaryDirectory() as folder:
            brain = Brain(Path(folder) / "brain.sqlite3", provider=provider)
            brain.bind("MARIO", "SELF")
            result = brain.reply("MARIO", "dm", "请用导演写分镜", [], preview_only=True)
        self.assertEqual(result, "离线导演稿")
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(calls[1][1], studio_roles.WORK_SCHEMA)

    def test_catalog_has_stable_internal_audience_keys_and_no_html_write(self):
        data = studio_catalog.catalog(rag.EXAMPLE_CARDS)
        self.assertEqual(data["schema"], "mario-studio-public-catalog/v1")
        self.assertEqual(data["knowledge"]["cards"], 4)
        self.assertEqual(studio_catalog.AUDIENCES["MARIO"], "SELF")
        self.assertEqual(studio_catalog.AUDIENCES["FOOTBALL-GROUP"], "PRIMARY_GROUP")
        selected = studio_catalog.catalog(rag.EXAMPLE_CARDS, scopes={"SELF": "opaque-self"})
        self.assertEqual(next(card["scope"] for card in selected["cards"] if card["audience"] == "SELF"), "opaque-self")
        self.assertEqual(next(card["scope"] for card in selected["cards"] if card["audience"] == "PRIMARY_GROUP"), "")
        html = '<script id="ragCatalog" type="application/json">{}</script>'
        rendered = studio_catalog.render_html(html, data)
        self.assertIn('"schema":"mario-studio-public-catalog/v1"', rendered)
        self.assertNotEqual(html, rendered)


if __name__ == "__main__":
    unittest.main()
