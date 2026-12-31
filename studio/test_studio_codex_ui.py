"""Offline checks for the local Codex CLI fallback control and evidence labels."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parent
APP = ROOT / "studio_ui" / "app.js"


@unittest.skipUnless(shutil.which("node"), "Node.js is needed for the workbench UI")
class CodexFallbackUiTests(unittest.TestCase):
    def run_node(self, assertions: str) -> None:
        source = APP.read_text(encoding="utf-8")
        marker = "  document.addEventListener('DOMContentLoaded', boot);"
        source = source.replace(
            marker,
            "  globalThis.__codexTest = { state, renderCodexFallback, providerLabel, currentTurnInfo, turnSummary };\n" + marker,
            1,
        )
        script = f"""
const vm = require('vm');
const source = {json.dumps(source, ensure_ascii=False)};
const nodes = new Map();
for (const id of ['codexFallbackControl', 'codexFallbackCopy', 'codexFallbackStatus', 'codexFallbackToggle']) {{
  nodes.set(id, {{ id, checked: false, disabled: false, dataset: {{}}, textContent: '', setAttribute: () => {{}} }});
}}
const context = {{
  document: {{ querySelector: selector => selector.startsWith('#') ? nodes.get(selector.slice(1)) || null : null, addEventListener: () => {{}} }},
  console, setTimeout, clearTimeout
}};
vm.runInNewContext(source, context);
const helpers = context.__codexTest;
const node = id => nodes.get(id);
{assertions}
"""
        result = subprocess.run(
            ["node"], cwd=ROOT, input=script, capture_output=True,
            text=True, encoding="utf-8", check=False,
        )
        if result.returncode:
            self.fail(result.stderr or result.stdout or "node synthetic assertion failed")

    def test_installed_and_missing_cli_states_are_explicit(self):
        self.run_node(
            """
helpers.state.codexFallback = false;
helpers.state.codexFallbackBusy = false;
helpers.renderCodexFallback({ codexInstalled: true, codexFallback: false });
if (node('codexFallbackToggle').disabled) throw new Error('installed CLI must be toggleable');
if (node('codexFallbackStatus').textContent !== '仅用 Grok') throw new Error('default status missing');
if (!node('codexFallbackCopy').textContent.includes('发给 OpenAI')) throw new Error('handoff disclosure missing');
if (!node('codexFallbackCopy').textContent.includes('图片生成仍走 OpenLux')) throw new Error('image routing disclosure missing');
helpers.state.codexFallback = true;
helpers.renderCodexFallback({ codexInstalled: true });
if (!node('codexFallbackToggle').checked || node('codexFallbackStatus').textContent !== '已开启接管') throw new Error('enabled fallback state missing');
helpers.state.codexFallback = false;
helpers.renderCodexFallback({ codexInstalled: false });
if (!node('codexFallbackToggle').disabled || node('codexFallbackStatus').textContent !== '未安装') throw new Error('missing CLI must be disabled');
if (!node('codexFallbackCopy').textContent.includes('未找到 Codex CLI')) throw new Error('missing CLI copy missing');
""",
        )

    def test_codex_route_and_failure_evidence_are_distinct_from_grok(self):
        self.run_node(
            """
for (const pair of [['codex_unavailable','Codex CLI 不可用'], ['codex_timeout','Codex CLI 超时'], ['codex_limit','Codex 用量达到上限'], ['codex_auth','Codex CLI 登录不可用'], ['codex_output','Codex 输出未完成']]) {
  if (helpers.providerLabel(pair[0]) !== pair[1]) throw new Error('provider label mismatch: ' + pair[0]);
}
helpers.state.selected.add('dm');
const turn = { phase: 'Codex CLI 接管中', model: 'Codex CLI', source: 'Grok 失败接管', modelRoute: 'codex', routeModel: 'Codex CLI', routeFallback: true, routeFallbackReason: 'permission_denied', providerStatus: 'codex_limit', codexTokens: 123, codexMs: 456 };
const info = helpers.currentTurnInfo({ id: 'dm', turn });
for (const detail of ['Codex CLI 接管', 'Grok 失败 · 已由 Codex CLI 接管', '123', '456', 'Codex 用量达到上限']) {
  if (!info.includes(detail)) throw new Error('current evidence missing: ' + detail);
}
if (info.includes('已回到主模型')) throw new Error('Codex fallback mislabeled as main-model recovery');
const summary = helpers.turnSummary({ id: 'dm', selected: true, turn });
if (!summary.includes('Codex CLI 接管')) throw new Error('summary route missing');
""",
        )


if __name__ == "__main__":
    unittest.main()
