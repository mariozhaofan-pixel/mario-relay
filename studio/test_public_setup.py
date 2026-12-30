"""Exercise a clean, unconfigured checkout without opening a desktop window."""
import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.request

import configure
from knowledge import rag
import studio_app as app
import studio_capture as capture
import studio_profile as profile
import studio_roles


class PublicSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "examples").mkdir()
        shutil.copyfile(profile.ROOT / "examples/profile.example.json", self.root / "examples/profile.example.json")

    def test_placeholders_do_not_grant_windows_and_setup_preserves_local_changes(self):
        path = configure.initialize(self.root)
        settings = profile.read_profile(path)
        self.assertTrue(all(not v for k, v in settings.items() if k.endswith("_title")))
        self.assertFalse(settings["github_owner"])
        self.assertFalse(any(settings["mention_aliases"]))
        local = {"owner_title": "示例会话", "group_title": "示例工作组"}
        path.write_text(json.dumps(local), encoding="utf-8")
        configure.initialize(self.root)
        self.assertEqual(profile.read_profile(path)["owner_title"], local["owner_title"])
        self.assertEqual(json.loads((self.root / "knowledge/local/cards.json").read_text()), [])
        self.assertFalse(list((self.root / "local").glob("*.dpapi")))
        self.assertNotEqual(capture._opaque_id(0, 0, 0, 0, "", "dm"), capture._opaque_id(0, 0, 0, 0, "", "group"))

    def test_duplicate_titles_do_not_link_a_private_audience(self):
        path = configure.initialize(self.root)
        path.write_text(json.dumps({"owner_title": "title", "group_title": "title"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "不同"):
            profile.read_profile(path)
        binding = (0, 0, 0, 0, "title", "dm")
        session = {"MARIO": binding}
        with patch.object(capture, "AUTHORIZED", dict(session)), patch.object(capture, "SESSION", session), \
             patch.object(capture, "_iter_window_metadata", return_value=[(1, 2, "title", True), (3, 2, "title", True)]), \
             patch.object(capture, "_make_target", return_value=None):
            capture.discover()
        self.assertEqual(session["MARIO"], binding)

    def test_secret_storage_roundtrip_with_synthetic_values_only(self):
        import relay_grok_api
        import studio_openlux
        configure.initialize(self.root)
        with patch.dict("os.environ", {"XAI_API_KEY": "", "OPENLUX_API_KEY": ""}), \
             patch.object(relay_grok_api, "SECRET_PATH", self.root / "local/xai.dpapi"), \
             patch.object(profile, "LOCAL", self.root / "local"):
            for name, get in (("xai", relay_grok_api.credential), ("openlux", studio_openlux._credential)):
                self.assertTrue(configure.save_key(name, "placeholder-value", self.root))
                self.assertFalse(configure.save_key(name, "", self.root))
                self.assertEqual(get(), "placeholder-value")
                self.assertNotIn(b"placeholder-value", (self.root / f"local/{name}.dpapi").read_bytes())

    def test_console_serves_catalog_and_main_mode_with_no_access(self):
        controller = app.Studio(self.root, discover=lambda: [])
        self.addCleanup(controller.close)
        http = app.server(controller)
        self.addCleanup(http.server_close)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(http.shutdown)
        base = "http://" + http.host + http.prefix
        with urllib.request.urlopen(base, timeout=4) as response:
            html = response.read().decode("utf-8")
        self.assertIn('"schema":"mario-studio-public-catalog/v1"', html)
        with urllib.request.urlopen(base + "api/state", timeout=4) as response:
            state = json.load(response)
        self.assertFalse(state["windows"])
        self.assertEqual(state["routing"]["mode"], "main")
        self.assertFalse(controller.own)
        self.assertFalse(controller.bindings)

    def test_selected_groups_require_their_own_reply_choice(self):
        targets = [capture.Target(capture._opaque_id(h, 2, 3, 4, title, "group"), title,
                                  h, 2, 3, 4, "group", True, 360, 920)
                   for h, title in ((101, "讨论组甲"), (102, "讨论组乙"))]
        binary = self.root / "build/wgc-probe/StudioDynamic.exe"
        binary.parent.mkdir(parents=True)
        binary.touch()
        controller = app.Studio(self.root, discover=lambda: targets)
        self.addCleanup(controller.close)
        with patch.object(capture, "verify", return_value=True), patch.object(app, "qualify"), \
             patch.object(controller.runtime, "ocr"), patch.object(controller.runtime, "select") as select, \
             patch.object(app, "GROUP_AUDIENCES", {"讨论组乙": "SECONDARY_GROUP"}), \
             patch.object(capture, "_unique_chat", return_value=(102, 2, "讨论组乙", True)):
            controller.post("apply", {"selected": [t.id for t in targets], "allowGroupReplies": [targets[0].id]})
            self.assertEqual(select.call_args.kwargs["read_only"], {targets[1].id})
            self.assertEqual(controller.brain._audience, {targets[1].id: "SECONDARY_GROUP"})
            self.assertEqual(controller.state()["windows"][1]["groupConsent"], True)
            controller.post("apply", {"selected": []})
            self.assertFalse(controller.bindings)

    def test_customer_card_search_and_full_role_source(self):
        configure.initialize(self.root)
        data = self.root / "knowledge/local"
        cards = data / "cards.json"
        template = json.loads(rag.EXAMPLE_CARDS.read_text(encoding="utf-8"))[0]
        template.update(aliases=["光线测试"], decision="用窗边的散射光")
        cards.write_text(json.dumps([template]), encoding="utf-8")
        db = data / "knowledge.sqlite3"
        rag.build(cards, db)
        self.assertEqual(rag.query("请解释光线测试流程", "SELF", db_path=db)["hits"][0]["model_summary"], template["decision"])
        self.assertFalse(rag.query("请解释光线测试流程", "PRIMARY_GROUP", db_path=db)["hits"])
        (data / "skills/导演/SKILL.md").write_text("开场说明\n最后一条构图规则", encoding="utf-8")
        with patch.object(studio_roles, "SKILLS", data / "skills"):
            rules, source, meta = studio_roles.prepare("导演", "拆分镜", {"编剧": "完整剧本"}, {"source": "编剧全文"})
        self.assertIn("最后一条构图规则", rules)
        self.assertIn("完整剧本", source)
        self.assertEqual(meta["ruleFiles"], 1)


if __name__ == "__main__":
    unittest.main()
