"""Synthetic integration checks for local context persistence and isolation."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from studio_context import ContextStore


class PublicContextIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="studio-public-context-")
        self.store = ContextStore(Path(self.temp.name) / "context.sqlite3")
        self.addCleanup(self.temp.cleanup)

    def test_window_scopes_keep_complete_rows_separate(self):
        self.store.append("private-scope", "left", "私聊问题", speaker="用户A", at=10)
        self.store.append("private-scope", "right", "私聊答复", speaker="", at=11)
        self.store.append("group-scope", "left", "群聊问题", speaker="群成员A", at=10)
        self.store.append("group-scope", "right", "群聊答复", speaker="", at=11)

        private = self.store.recent("private-scope")
        group = self.store.recent("group-scope")
        self.assertEqual([row["text"] for row in private], ["私聊问题", "私聊答复"])
        self.assertEqual([row["text"] for row in group], ["群聊问题", "群聊答复"])
        self.assertEqual(self.store.search("private-scope", "群聊"), [])
        self.assertEqual(self.store.stats("private-scope")["count"], 2)

    def test_batch_commit_preserves_order_and_duplicate_messages(self):
        ids = []
        count = self.store.append_many(
            "group-scope",
            [("left", "同一句", "成员A"), ("left", "同一句", "成员B"), ("right", "一次答复", "")],
            row_ids=ids,
        )
        self.assertEqual(count, 3)
        self.assertEqual(len(ids), 3)
        self.assertEqual([row["speaker"] for row in self.store.recent("group-scope")],
                         ["成员A", "成员B", ""])

    def test_invalid_scope_cannot_cross_window_boundary(self):
        with self.assertRaises(ValueError):
            self.store.append("*", "left", "不应写入全局范围")
        with self.assertRaises(ValueError):
            self.store.recent("group-scope", limit=0)


if __name__ == "__main__":
    unittest.main()
