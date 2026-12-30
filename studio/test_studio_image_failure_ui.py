"""Offline synthetic checks for the indexed image-failure card."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parent
APP = ROOT / "studio_ui" / "app.js"


@unittest.skipUnless(shutil.which("node"), "Node.js is needed for the workbench UI")
class ImageFailureUiTests(unittest.TestCase):
    def run_node(self, assertions: str) -> None:
        source = APP.read_text(encoding="utf-8")
        marker = "  document.addEventListener('DOMContentLoaded', boot);"
        source = source.replace(
            marker,
            "  globalThis.__imageFailureTest = { imageFailureInfo, imageFailureMarkup, currentTurnInfo, state };\n" + marker,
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
const helpers = context.__imageFailureTest;
{assertions}
"""
        result = subprocess.run(
            ["node"],
            cwd=ROOT,
            input=script,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if result.returncode:
            self.fail(result.stderr or result.stdout or "node synthetic assertion failed")

    def test_policy_rejection_is_explicit_and_keeps_feedback_separate_from_output(self):
        self.run_node(
            """
const html = helpers.imageFailureMarkup({
  turn: { phase: '普通聊天' },
  media: { lastImageFailure: {
    stage: 'openlux', code: 'POLICY', http: 400, action: 'edit', at: 1,
    attempts: 1, clicks: 0, feedback: 'none', message: 'raw upstream text'
  }}
});
if (!html.includes('OpenLux 拒绝本次原图编辑，未出图')) throw new Error('missing policy headline');
if (!html.includes('<b>反馈</b>无发送回执') || !html.includes('<b>成图</b>未生成')) throw new Error('feedback/output are not distinct');
if (!html.includes('<b>HTTP</b>400') || !html.includes('<b>错误码</b>POLICY')) throw new Error('missing sanitized evidence');
if (html.includes('raw upstream text')) throw new Error('raw upstream text leaked');
helpers.state.selected.add('synthetic');
const detail = helpers.currentTurnInfo({
  id: 'synthetic',
  turn: { phase: '图片请求失败', delivery: 'image', imageError: 'POLICY' },
  media: { lastImageFailure: { stage: 'openlux', code: 'POLICY', action: 'edit', feedback: 'none' } }
});
if (detail.includes('<span>交付</span><b>图片</b>')) throw new Error('failure shown as delivered image');
""",
        )

    def test_notice_confirmed_is_not_mistaken_for_picture_delivery(self):
        self.run_node(
            """
const html = helpers.imageFailureMarkup({media: {lastImageFailure: {
  stage: 'openlux', code: 'POLICY', action: 'edit', http: 400, attempts: 1, clicks: 0, feedback: 'confirmed'
}}});
for (const detail of ['已在原对话发出换图提醒', '微信已回显', '未生成', '<b>图片发送点击</b>0']) {
  if (!html.includes(detail)) throw new Error('missing evidence ' + detail);
}
if (helpers.imageFailureMarkup({media: {lastImageFailure: null}})) throw new Error('stale evidence');
""",
        )

    def test_unconfirmed_send_is_neutral_and_not_called_a_failure(self):
        self.run_node(
            """
const html = helpers.imageFailureMarkup({media: {lastImageFailure: {
  stage: 'send', code: 'ECHO_UNCONFIRMED', action: 'edit', at: 2,
  attempts: 1, clicks: 1, feedback: 'unknown'
}}});
if (!html.includes('图片发送回显未确认，未重发')) throw new Error('missing neutral headline');
if (!html.includes('仅记录反馈，未发起重试。')) throw new Error('missing no-retry copy');
if (html.includes('未重画或重试')) throw new Error('uncertain send rendered as hard failure');
""",
        )


if __name__ == "__main__":
    unittest.main()
