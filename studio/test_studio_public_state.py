"""Synthetic state polling regressions for the public workbench."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import studio_app as app


class _TraceLock:
    def __init__(self):
        self._lock = threading.RLock()
        self.holds = []
        self.active = False

    def __enter__(self):
        self._lock.acquire()
        self.active = True
        self._started = time.perf_counter()
        return self

    def __exit__(self, *exc):
        self.holds.append(time.perf_counter() - self._started)
        self.active = False
        self._lock.release()

    def acquire(self, *args, **kwargs):
        return self._lock.acquire(*args, **kwargs)

    def release(self):
        return self._lock.release()


class _Target:
    def __init__(self, scope, kind):
        self.id = scope
        self.title = "演示窗口"
        self.kind = kind
        self.available = True


class _Channel:
    def __init__(self, target):
        self.target = target
        self.kind = target.kind
        self.read_only = False
        self.reference = None
        self.group_jobs = []
        self.group_reply_after = 0
        self.stats = Counter()
        self.media_folder = None
        self.weixin_folder = True
        self.stop = threading.Event()
        self.last_image = {}
        self.red_packets = SimpleNamespace(counts={})
        self.waiting_references = {}
        self.baseline = True
        self.header_missing_at = None
        self.status = "监听中"
        self.writing = False
        self.editor_occupied = False
        self.last_work = ""
        self.turn = {}

    def can_send_image(self):
        return True

    def pending_counts(self):
        return 0, 0


def _synthetic_studio(root: Path, trace: _TraceLock, calls):
    studio = app.Studio.__new__(app.Studio)
    studio.root = root
    studio.live = root
    studio.mutex = threading.RLock()
    studio.own = True
    studio.paused = False
    studio.switch = False
    studio._state_metadata_cache = None
    studio._state_metadata_at = 0.0
    studio._state_metadata_ttl = 5.0
    studio.read_only = set()
    studio.model = "synthetic-model"
    studio.rag_counts = Counter()
    targets = [_Target("private-scope", "dm"), _Target("group-scope", "group")]
    studio.bindings = {target.id: (target, target.kind) for target in targets}
    channels = {target.id: _Channel(target) for target in targets}

    class Receipts:
        def latest(self, scope, **_):
            calls.append(("receipt", trace.active))
            time.sleep(0.001)
            return {"phase": "CONFIRMED"}

    class Context:
        def stats(self, scope):
            calls.append(("context", trace.active))
            time.sleep(0.001)
            return {"count": 3, "updatedAt": 1.0, "openTasks": 0}

    studio.runtime = SimpleNamespace(lock=trace, channels=channels, group_cooldown=False, auto_open_packets=False,
                                     receipts=Receipts(), events=[], clock=lambda: 0.0)
    studio.discover = lambda: targets
    studio.legacy = SimpleNamespace(status=lambda: {}, healthy=lambda _: True)
    studio.images = SimpleNamespace(model="synthetic-image", state=lambda: {"state": "available"})
    studio.skills = []
    studio.brain = SimpleNamespace(
        route_mode="auto",
        settings=lambda: {"persona": "synthetic", "adaptive": True, "knowledge": 0, "memories": 0},
        context=Context(),
    )
    return studio, targets


class PublicStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="studio-public-state-")
        self.addCleanup(self.temp.cleanup)
        self.trace = _TraceLock()
        self.calls = []
        self.studio, self.targets = _synthetic_studio(Path(self.temp.name), self.trace, self.calls)
        patches = (
            patch.object(app, "known", lambda target: target.id),
            patch.object(app.capture, "verify", lambda target: True),
            patch.object(app.studio_drafts, "location", lambda live, scope: Path(live) / ("draft-" + scope)),
        )
        for item in patches:
            item.start()
        self.addCleanup(lambda: [item.stop() for item in reversed(patches)])

    def test_state_keeps_values_and_does_not_hold_runtime_lock_for_metadata(self):
        state = self.studio.state()
        self.assertEqual([row["id"] for row in state["windows"]], ["private-scope", "group-scope"])
        self.assertTrue(all(row["selected"] and row["captureReady"] for row in state["windows"]))
        self.assertTrue(all(row["lastReceipt"]["phase"] == "CONFIRMED" for row in state["windows"]))
        self.assertTrue(all(row["context"]["count"] == 3 for row in state["windows"]))
        self.assertEqual([name for name, held in self.calls if held], [])

    def test_packet_events_update_without_reloading_chat_metadata(self):
        before = self.studio.state()
        self.assertFalse(before["autoOpenPackets"])
        self.assertEqual([row["redPackets"] for row in before["windows"]], [{}, {}])
        self.studio.runtime.auto_open_packets = True
        self.studio.runtime.channels["group-scope"].red_packets.counts = {"seen": 1, "claimed": 1}
        after = self.studio.state()
        self.assertTrue(after["autoOpenPackets"])
        self.assertEqual([row["redPackets"] for row in after["windows"]], [{}, {"seen": 1, "claimed": 1}])
        self.assertEqual([name for name, _ in self.calls if name in ("receipt", "context")],
                         ["receipt", "context", "receipt", "context"])

    def test_unchanged_poll_reuses_metadata_until_cache_expiry(self):
        with patch.object(self.studio.brain, "settings", wraps=self.studio.brain.settings) as settings:
            first = self.studio.state()
            for _ in range(19):
                second = self.studio.state()
            settings.assert_called_once()
        self.assertEqual(first["windows"], second["windows"])
        self.assertEqual([name for name, _ in self.calls if name in ("receipt", "context")],
                         ["receipt", "context", "receipt", "context"])
        self.studio._state_metadata_at -= self.studio._state_metadata_ttl + 0.01
        self.studio.state()
        self.assertEqual([name for name, _ in self.calls if name in ("receipt", "context")],
                         ["receipt", "context", "receipt", "context"] * 2)

    def test_media_state_is_a_local_snapshot_without_io(self):
        channel = self.studio.runtime.channels["private-scope"]
        channel.group_jobs = [
            SimpleNamespace(picture=True, result=None, turn={"imagePhase": "等待图片模型"}),
            SimpleNamespace(picture=True, result=(b"done", None, 0), turn={"imagePhase": "已出图"}),
        ]
        started = time.perf_counter()
        result = None
        for _ in range(500):
            result = app.Studio.media_state(channel)
        elapsed = time.perf_counter() - started
        self.assertEqual(result["pendingImages"], 1)
        self.assertEqual(result["waitingImages"], 1)
        self.assertTrue(result["folderBound"])
        self.assertEqual(self.calls, [])
        self.assertLess(elapsed, 1.0)


if __name__ == "__main__":
    unittest.main()
