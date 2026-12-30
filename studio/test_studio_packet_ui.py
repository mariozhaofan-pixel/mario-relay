"""Offline checks for the red-packet control and sanitized counters."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parent
APP = ROOT / "studio_ui" / "app.js"


@unittest.skipUnless(shutil.which("node"), "Node.js is needed for the workbench UI")
class PacketUiTests(unittest.TestCase):
    def run_node(self, assertions: str) -> None:
        source = APP.read_text(encoding="utf-8")
        marker = "  document.addEventListener('DOMContentLoaded', boot);"
        source = source.replace(
            marker,
            "  globalThis.__packetTest = { state, renderGroupCooldown, renderPacketControl, packetSummary, redPacketKey, windowListKey };\n" + marker,
            1,
        )
        script = f"""
const vm = require('vm');
const source = {json.dumps(source, ensure_ascii=False)};
const nodes = new Map();
for (const id of ['groupCooldownControl', 'groupCooldownCopy', 'groupCooldownStatus', 'groupCooldownToggle', 'packetControl', 'packetControlCopy', 'packetControlStatus', 'autoOpenPacketsToggle']) {{
  nodes.set(id, {{ id, checked: false, disabled: false, dataset: {{}}, textContent: '' }});
}}
const context = {{
  document: {{ querySelector: selector => selector.startsWith('#') ? nodes.get(selector.slice(1)) || null : null, addEventListener: () => {{}} }},
  console, setTimeout, clearTimeout
}};
vm.runInNewContext(source, context);
const helpers = context.__packetTest;
const node = id => nodes.get(id);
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

    def test_toggle_and_status_are_bound_to_server_state(self):
        self.run_node(
            """
helpers.state.autoOpenPackets = true;
helpers.state.packetBusy = false;
helpers.state.groupCooldown = true;
helpers.state.groupCooldownBusy = false;
helpers.renderGroupCooldown();
helpers.renderPacketControl();
if (!node('autoOpenPacketsToggle').checked) throw new Error('toggle is not enabled');
if (node('packetControl').dataset.enabled !== 'true') throw new Error('control state missing');
if (node('packetControlStatus').textContent !== '自动点开') throw new Error('status missing');
for (const detail of ['只处理已勾选且可操作窗口的新红包', '领取后自动关掉红包详情', '不记录金额']) {
  if (!node('packetControlCopy').textContent.includes(detail)) throw new Error('enabled copy missing: ' + detail);
}
if (!node('groupCooldownToggle').checked) throw new Error('group cooldown changed while packet toggle rendered');
if (node('groupCooldownStatus').textContent !== '回复后合并 10 秒') throw new Error('group cooldown status missing');
helpers.state.autoOpenPackets = false;
helpers.state.packetBusy = true;
helpers.renderPacketControl();
if (!node('autoOpenPacketsToggle').disabled) throw new Error('busy state not disabled');
if (node('packetControlStatus').textContent !== '保存中…') throw new Error('busy label missing');
helpers.state.packetBusy = false;
helpers.renderPacketControl();
for (const detail of ['不会点开新红包', '也不侦测新红包', '关闭后无记录行为']) {
  if (!node('packetControlCopy').textContent.includes(detail)) throw new Error('disabled copy missing: ' + detail);
}
""",
        )

    def test_red_packet_summary_has_counts_without_private_details(self):
        self.run_node(
            """
const html = helpers.packetSummary({ redPackets: {
  seen: 2, opened: 1, claimed: 1, missed: 2, pending: 0,
  lastStatus: '已点开红包页面'
}});
for (const detail of ['发现 <b>2</b>', '点开 <b>1</b>', '领取 <b>1</b>', '未确认 <b>2</b>', '已点开红包页面']) {
  if (!html.includes(detail)) throw new Error('missing ' + detail);
}
if (html.includes('未处理')) throw new Error('missed packets must not be described as handled');
for (const detail of ['￥', '金额', 'speaker-a', '成员']) {
  if (html.includes(detail)) throw new Error('private detail leaked: ' + detail);
}
if (helpers.packetSummary({ redPackets: { seen: 0, opened: 0, claimed: 0, missed: 0, pending: 0 } })) {
  throw new Error('empty packet summary should be hidden');
}
const first = helpers.redPacketKey({ redPackets: { seen: 1, opened: 0, claimed: 0, missed: 0, pending: 0, lastStatus: '待处理', at: 100 } });
const second = helpers.redPacketKey({ redPackets: { seen: 1, opened: 1, claimed: 0, missed: 0, pending: 0, lastStatus: '待处理', at: 101 } });
if (first === second) throw new Error('red-packet field change did not invalidate window card');
const firstCard = helpers.windowListKey([{ id: 'group-a', title: '测试群', redPackets: { seen: 1, opened: 0, claimed: 0, missed: 0, pending: 0, lastStatus: '待处理', at: 100 } }]);
const secondCard = helpers.windowListKey([{ id: 'group-a', title: '测试群', redPackets: { seen: 1, opened: 1, claimed: 0, missed: 0, pending: 0, lastStatus: '待处理', at: 101 } }]);
if (firstCard === secondCard) throw new Error('window card key ignored red-packet field change');
""",
        )


if __name__ == "__main__":
    unittest.main()
