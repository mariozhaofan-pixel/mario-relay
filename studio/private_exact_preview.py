"""Exact text clipboard lease used by the optional Windows editor bridge.

Clipboard access is imported only when ``ClipboardBackend`` is constructed,
so the offline public package remains importable without pywin32.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import time
import uuid

URL = re.compile(r"https?://[^\s。！？；）]+", re.I)


def canonical(value):
    return value.replace("\r\n", "\n").replace("\r", "\n") if isinstance(value, str) else None


def approved(text):
    if not isinstance(text, str) or not text.strip() or "\x00" in text:
        return False
    urls = URL.findall(text)
    if not urls:
        return True
    from urllib.parse import urlsplit
    try:
        return all(urlsplit(url).hostname for url in urls)
    except ValueError:
        return False


@dataclass
class Lease:
    backend: object
    original: object
    seq: int
    owned: object

    def restore(self):
        backend = self.backend
        if hasattr(backend, "restore_owned"):
            return backend.restore_owned(self)
        if backend.seq() != self.seq or backend.current_text(self.seq) != self.owned:
            return False
        return backend.set_text(self.original, expected_seq=self.seq) is not None


class ClipboardBackend:
    """Win32 clipboard adapter with sequence ownership and bounded retry."""

    def __init__(self, guard=lambda: True, delay=time.sleep):
        import win32api as api
        import win32con as constants
        import win32clipboard as clipboard
        self.api, self.c, self.cb = api, constants, clipboard
        self.guard, self.delay = guard, delay
        self.open_retry_count = 0

    def _open(self, expected_seq, *, guard=None):
        guard = self.guard if guard is None else guard
        for index, wait in enumerate((0, .015, .030, .055, .090)):
            if wait:
                self.delay(wait)
            if not guard() or self.seq() != expected_seq:
                return False
            try:
                self.cb.OpenClipboard()
                return True
            except Exception as exc:
                if (getattr(exc, "funcname", "") != "OpenClipboard" or
                        getattr(exc, "winerror", None) not in (5, 170)):
                    raise
                if index == 4:
                    raise
                self.open_retry_count += 1
        return False

    def seq(self):
        return self.cb.GetClipboardSequenceNumber()

    def current_text(self, expected_seq):
        if not self._open(expected_seq):
            return None
        try:
            if self.seq() != expected_seq or not self.cb.IsClipboardFormatAvailable(self.c.CF_UNICODETEXT):
                return None
            return self.cb.GetClipboardData(self.c.CF_UNICODETEXT)
        finally:
            self.cb.CloseClipboard()

    def snapshot(self):
        initial = self.seq()
        if not self._open(initial):
            return None
        try:
            if self.seq() != initial:
                return None
            formats, index = [], 0
            while True:
                index = self.cb.EnumClipboardFormats(index)
                if not index:
                    break
                formats.append(index)
            if any(value not in (1, 7, 13, 16) for value in formats):
                return None
            text = self.cb.GetClipboardData(self.c.CF_UNICODETEXT) if formats else None
            return (self.seq(), text) if not formats or isinstance(text, str) else None
        finally:
            self.cb.CloseClipboard()

    def set_text(self, value, expected_seq=None):
        expected_seq = self.seq() if expected_seq is None else expected_seq
        if not self._open(expected_seq):
            return None
        try:
            if self.seq() != expected_seq:
                return None
            self.cb.EmptyClipboard()
            if value is not None:
                self.cb.SetClipboardData(self.c.CF_UNICODETEXT, value)
        finally:
            self.cb.CloseClipboard()
        return self.seq()

    def restore_owned(self, lease):
        if not self._open(lease.seq, guard=lambda: True):
            return False
        try:
            if self.seq() != lease.seq:
                return False
            current = (self.cb.GetClipboardData(self.c.CF_UNICODETEXT)
                       if self.cb.IsClipboardFormatAvailable(self.c.CF_UNICODETEXT) else None)
            if current != lease.owned:
                return False
            if current == lease.original:
                return True
            self.cb.EmptyClipboard()
            if lease.original is not None:
                self.cb.SetClipboardData(self.c.CF_UNICODETEXT, lease.original)
            return True
        finally:
            self.cb.CloseClipboard()

    def user_keys_idle(self):
        return not any(self.api.GetAsyncKeyState(k) & 0x8000
                       for k in (1, 2, 16, 17, 18, 91, 92))

    def combo(self, key):
        self.api.keybd_event(self.c.VK_CONTROL, 0, 0, 0)
        try:
            self.api.keybd_event(ord(key), 0, 0, 0)
            self.api.keybd_event(ord(key), 0, self.c.KEYEVENTF_KEYUP, 0)
        finally:
            self.api.keybd_event(self.c.VK_CONTROL, 0, self.c.KEYEVENTF_KEYUP, 0)

    def end(self):
        self.api.keybd_event(self.c.VK_END, 0, 0, 0)
        self.api.keybd_event(self.c.VK_END, 0, self.c.KEYEVENTF_KEYUP, 0)


def begin(text, guard, *, existing=False, backend=None):
    """Acquire an exact text lease and optionally paste it."""
    backend = backend or ClipboardBackend(guard=guard)
    if not approved(text) or not guard() or not backend.user_keys_idle():
        return None
    snapshot = backend.snapshot()
    if snapshot is None:
        return None
    seq, original = snapshot
    lease = Lease(backend, original, seq, original)
    if existing:
        return lease
    owned = backend.set_text(text, expected_seq=seq)
    if owned is None:
        return None
    lease.seq, lease.owned = owned, text
    if not guard() or backend.seq() != owned or canonical(backend.current_text(owned)) != canonical(text):
        lease.restore()
        return None
    try:
        backend.combo("V")
        if not guard():
            lease.restore()
            return None
        return lease
    except Exception:
        lease.restore()
        raise


def exact_readback(text, lease, guard, delay=time.sleep):
    """Return ``exact`` only after a fresh, complete copy proof."""
    if not approved(text) or not isinstance(lease, Lease) or not guard():
        return "precondition"
    backend, selected = lease.backend, False
    try:
        if (not backend.user_keys_idle() or backend.seq() != lease.seq or
                backend.current_text(lease.seq) != lease.owned):
            return "clipboard_changed"
        nonce = "mario-relay-preview-" + uuid.uuid4().hex
        sent = backend.set_text(nonce, expected_seq=lease.seq)
        if sent is None:
            return "nonce_failed"
        lease.seq, lease.owned = sent, nonce
        if backend.seq() != sent or backend.current_text(sent) != nonce:
            return "nonce_failed"
        if not guard() or not backend.user_keys_idle():
            return "precondition"
        backend.combo("A")
        selected = True
        if not guard() or not backend.user_keys_idle():
            return "selection_unverified"
        backend.combo("C")
        until = time.monotonic() + .45
        fresh = backend.seq()
        while fresh == sent and time.monotonic() < until:
            delay(.02)
            fresh = backend.seq()
        if fresh == sent:
            return "no_fresh_copy"
        if not guard() or backend.seq() != fresh:
            return "copy_scope_changed"
        value = backend.current_text(fresh)
        if canonical(value) != canonical(text):
            return "copy_mismatch"
        lease.seq, lease.owned = fresh, value
        if not guard() or not backend.user_keys_idle() or backend.seq() != fresh:
            return "copy_scope_changed"
        return "exact"
    finally:
        if selected and guard() and backend.user_keys_idle():
            backend.end()
