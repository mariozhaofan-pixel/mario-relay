"""Offline checks for local sticker-memory evidence in the workbench UI."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parent
APP = ROOT / "studio_ui" / "app.js"


@unittest.skipUnless(shutil.which("node"), "Node.js is needed for the workbench UI")
class StickerMemoryUiTests(unittest.TestCase):
    def run_node(self, assertions: str) -> None:
        source = APP.read_text(encoding="utf-8")
        marker = "  document.addEventListener('DOMContentLoaded', boot);"
        source = source.replace(
            marker,
            "  globalThis.__stickerTest = { state, currentTurnInfo };\n" + marker,
            1,
        )
        script = f"""
const vm = require('vm');
const source = {json.dumps(source, ensure_ascii=False)};
const context = {{
  document: {{ querySelector: () => null, addEventListener: () => {{}} }},
  console, setTimeout, clearTimeout
}};
vm.runInNewContext(source, context);
const helpers = context.__stickerTest;
{assertions}
"""
        result = subprocess.run(
            ["node"], cwd=ROOT, input=script, capture_output=True,
            text=True, encoding="utf-8", check=False,
        )
        if result.returncode:
            self.fail(result.stderr or result.stdout or "node synthetic assertion failed")

    def test_sticker_counters_and_memory_labels_are_present(self):
        source = APP.read_text(encoding="utf-8")
        for token in ("stickerLearned", "stickerHits", "本地记住表情", "复用本地表情",
                      "表情先记入本地索引"):
            self.assertIn(token, source)

    def test_hit_does_not_report_a_visual_model_call(self):
        self.run_node(
            """
helpers.state.selected.add('dm');
const hit = helpers.currentTurnInfo({ id: 'dm', turn: {
  phase: '已复用本地表情记忆', stickerMemory: 'hit',
  visionSource: '窗口预览', visionKind: 'sticker'
}});
if (!hit.includes('表情本地记忆') || !hit.includes('未重复送视觉模型')) throw new Error('hit evidence missing');
if (hit.includes('Grok 看图') || hit.includes('窗口预览')) throw new Error('hit must not report visual model input');
const learned = helpers.currentTurnInfo({ id: 'dm', turn: {
  phase: '识别图片与表情', stickerMemory: 'learned', visionSource: '原图', visionKind: 'sticker'
}});
if (!learned.includes('已记住，下次直接查本地记录') || !learned.includes('Grok 看图')) throw new Error('learn evidence missing');
""",
        )


if __name__ == "__main__":
    unittest.main()
