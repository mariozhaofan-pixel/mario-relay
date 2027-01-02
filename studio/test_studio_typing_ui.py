"""Evidence labels for the native text input paths in the workbench UI."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parent
APP = ROOT / "studio_ui" / "app.js"


@unittest.skipUnless(shutil.which("node"), "Node.js is needed for the workbench UI")
class TypingEvidenceUiTests(unittest.TestCase):
    def run_node(self, assertions: str) -> None:
        source = APP.read_text(encoding="utf-8")
        marker = "  document.addEventListener('DOMContentLoaded', boot);"
        source = source.replace(
            marker,
            "  globalThis.__typingTest = { editorSourceLabel, editorSourceLabels };\n" + marker,
            1,
        )
        script = f"""
const vm = require('vm');
const source = {json.dumps(source, ensure_ascii=False)};
const context = {{
  document: {{ querySelector: () => null, querySelectorAll: () => [], addEventListener: () => {{}} }},
  console, setTimeout, clearTimeout
}};
vm.runInNewContext(source, context);
const labels = context.__typingTest;
{assertions}
"""
        result = subprocess.run(
            ["node"], cwd=ROOT, input=script, capture_output=True,
            text=True, encoding="utf-8", check=False,
        )
        if result.returncode:
            self.fail(result.stderr or result.stdout or "node synthetic assertion failed")

    def test_new_input_paths_are_distinct_and_clipboard_is_historical(self):
        self.run_node(
            """
const expected = {
  directed: '定向逐字输入 · 原生全文核对',
  native: '微信原生字段 · 全文核对',
  visual: '定向逐字输入 · 双帧全文核对',
  clipboard: '剪贴板输入（历史记录）',
};
for (const [key, value] of Object.entries(expected)) {
  if (labels.editorSourceLabel(key) !== value) throw new Error(key + ' label mismatch');
  if (labels.editorSourceLabels[key] !== value) throw new Error(key + ' map mismatch');
}
if (labels.editorSourceLabel('unknown') === expected.clipboard) throw new Error('unknown path relabeled as clipboard');
if (labels.editorSourceLabel('') === expected.clipboard) throw new Error('empty path relabeled as clipboard');
""",
        )


if __name__ == "__main__":
    unittest.main()
