import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import studio_draft_journal as journal


class DraftJournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "receipts.sqlite3"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "CREATE TABLE studio_receipts(ticket TEXT PRIMARY KEY, scope TEXT, phase TEXT, at REAL)"
            )
        self.target = SimpleNamespace(
            id="scope-a", hwnd=101, pid=202,
            born_high=303, born_low=404,
        )

    def tearDown(self):
        self.temp.cleanup()

    def receipt(self, ticket, scope="scope-a", phase="QUEUED"):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO studio_receipts VALUES (?,?,?,?)",
                (ticket, scope, phase, 0),
            )

    def test_remember_and_same_ticket_update(self):
        self.receipt("t1")
        self.assertTrue(journal.remember(self.path, self.target, "t1", "第一次"))
        self.assertTrue(journal.remember(self.path, self.target, "t1", "完整全文"))
        self.assertEqual(journal.lookup(self.path, self.target), ("t1", "QUEUED", "完整全文"))

    def test_other_ticket_cannot_replace_scope(self):
        self.receipt("t1")
        self.receipt("t2")
        self.assertTrue(journal.remember(self.path, self.target, "t1", "原稿"))
        self.assertFalse(journal.remember(self.path, self.target, "t2", "另一票"))
        self.assertEqual(journal.lookup(self.path, self.target)[0], "t1")

    def test_only_retired_same_window_entries_can_yield_to_verified_empty(self):
        self.receipt("old")
        self.receipt("new")
        self.assertTrue(journal.remember(self.path, self.target, "old", "原稿"))
        def remember(target=self.target, empty=True):
            return journal.remember(self.path, target, "new", "新稿", verified_empty=empty)
        for phase in ("QUEUED", "ARMED", "UNKNOWN", "CONFIRMED", "HELD"):
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE studio_receipts SET phase=? WHERE ticket='old'", (phase,))
            if phase!="HELD":
                self.assertFalse(remember())
        self.assertFalse(remember(empty=False))
        self.assertFalse(remember(SimpleNamespace(**{**vars(self.target),"pid":999})))
        self.assertTrue(remember())
        self.assertEqual(journal.lookup(self.path,self.target), ("new","QUEUED","新稿"))

    def test_only_claimable_receipt_phases_are_visible(self):
        for index, phase in enumerate(("QUEUED", "HELD", "CANCELLED")):
            ticket = "claim-" + str(index)
            self.receipt(ticket, scope="scope-a" if index == 0 else f"scope-{index}", phase=phase)
        self.assertTrue(journal.remember(self.path, self.target, "claim-0", "queued"))
        self.assertEqual(journal.lookup(self.path, self.target), ("claim-0", "QUEUED", "queued"))

        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE studio_receipts SET phase='ARMED' WHERE ticket='claim-0'")
        self.assertIsNone(journal.lookup(self.path, self.target))

    def test_identity_must_match_all_window_fields(self):
        self.receipt("t1")
        self.assertTrue(journal.remember(self.path, self.target, "t1", "原稿"))
        for field, value in (("hwnd", 102), ("pid", 203), ("born_high", 304), ("born_low", 405)):
            changed = SimpleNamespace(**vars(self.target))
            setattr(changed, field, value)
            self.assertIsNone(journal.lookup(self.path, changed))

    def test_forget_and_drop_armed(self):
        self.receipt("t1")
        self.assertTrue(journal.remember(self.path, self.target, "t1", "原稿"))
        self.assertTrue(journal.forget(self.path, "t1"))
        self.assertFalse(journal.forget(self.path, "t1"))

        self.receipt("t2")
        self.assertTrue(journal.remember(self.path, self.target, "t2", "原稿2"))
        db = sqlite3.connect(self.path)
        try:
            db.execute("UPDATE studio_receipts SET phase='ARMED' WHERE ticket='t2'")
            self.assertTrue(journal.drop_armed(db, "t2"))
            self.assertIsNotNone(db.execute("SELECT 1 FROM studio_receipts WHERE ticket='t2'").fetchone())
            db.commit()
        finally:
            db.close()
        self.assertIsNone(journal.lookup(self.path, self.target))


if __name__ == "__main__":
    unittest.main()
