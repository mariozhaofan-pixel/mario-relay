"""Codex CLI accounting stays separate from paid provider usage."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from studio_usage import UsageLedger, UsageLimit, billable, usage_turn


class CodexUsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1_798_700_000.0
        self.ledger = UsageLedger(Path(self.temp.name), clock=lambda: self.now)
        self.target = SimpleNamespace(id="test-scope", title="Example", kind="dm")
        self.windows = [dict(id="test-scope", title="Example", kind="dm", selected=True)]

    def call(self, provider="codex", job=None, usage=None):
        with usage_turn(self.ledger, self.target, job):
            with billable(provider, "Codex CLI" if provider == "codex" else "grok-4.7", "text") as charge:
                charge.finish(usage or {"input_tokens": 4, "output_tokens": 3, "total_tokens": 7}, ms=12)

    def test_codex_has_its_own_log_and_optional_report_section(self):
        self.call()
        report = self.ledger.report(windows=self.windows)
        self.assertIn("codex", report["totals"])
        self.assertIn("codex", report["windows"][0])
        self.assertEqual(report["totals"]["codex"]["tokens"], 7)
        self.assertEqual(report["totals"]["codex"]["usd"], 0)
        self.assertEqual(report["totals"]["codex"]["unknownCost"], 1)
        self.assertFalse((Path(self.temp.name) / "grok-api-usage.jsonl").exists())
        self.assertEqual(len((Path(self.temp.name) / "codex-cli-usage.jsonl").read_text().splitlines()), 1)
        restored = UsageLedger(Path(self.temp.name), clock=lambda: self.now)
        self.assertEqual(restored.report(windows=self.windows)["totals"]["codex"]["tokens"], 7)

    def test_empty_day_keeps_legacy_provider_shape(self):
        report = self.ledger.report(windows=self.windows)
        self.assertEqual(set(report["totals"]), {"grok", "openlux"})
        self.assertEqual(set(report["windows"][0]), {"id", "title", "kind", "selected", "grok", "openlux", "limits", "quota"})

    def test_same_job_grok_to_codex_fallback_uses_one_chat_slot(self):
        self.ledger.set_limits("test-scope", {"chatPerMinute": 1}, self.windows)
        job = SimpleNamespace()
        self.call("grok", job, {"total_tokens": 2, "cost_usd": 0})
        self.call("codex", job, {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7})
        with self.assertRaisesRegex(UsageLimit, "对话"):
            self.call("codex")
        report = self.ledger.report(windows=self.windows)
        self.assertEqual(report["totals"]["grok"]["turns"], 1)
        self.assertEqual(report["totals"]["codex"]["turns"], 0)
        self.assertEqual(report["windows"][0]["quota"]["chatMinute"], 1)

    def test_codex_respects_reached_daily_total_without_inventing_cost(self):
        self.ledger.set_limits("test-scope", {"dailyUsd": .01}, self.windows)
        self.call("grok", usage={"total_tokens": 2, "cost_usd": .01})
        with self.assertRaisesRegex(UsageLimit, "合计"):
            self.call("codex")
        report = self.ledger.report(windows=self.windows)
        self.assertNotIn("codex", report["totals"])


if __name__ == "__main__":
    unittest.main()
