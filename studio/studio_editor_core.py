"""Reusable editor/OCR primitives for the public Studio runtime.

The module contains only deterministic frame proofs and an injected Windows
editor adapter.  Window identity, capture lifetime, and the durable send
ticket remain owned by the caller.  No account binding, title, transcript, or
coordinator state is loaded here.
"""
from __future__ import annotations

import ctypes
import re
import time
import unicodedata
from ctypes import wintypes as wt
from types import SimpleNamespace

import numpy as np

from relay_view import empty, preview, read_line, lines
import wgc_group_reactor as group_module


def normalized_preview_text(value):
    """Canonicalize only renderer-equivalent whitespace and punctuation."""
    if not isinstance(value, str):
        return ""
    return re.sub(
        r"\s+", "", unicodedata.normalize("NFKC", value).translate(str.maketrans({
            "。": ".", "，": ",", "！": "!", "？": "?", "：": ":", "；": ";",
            "“": '"', "”": '"', "‘": "'", "’": "'", "️": "", "\u200b": "",
        }))
    )


def preview_digests(frame, ocr):
    """Return two independent normalized OCR reads from the editor.

    The historical name is retained for callers.  The values are normalized
    text, not persisted digests, so a caller can compare exact content without
    storing the raw frame or OCR output in this module.
    """
    if frame is None or not getattr(frame, "size", 0) or ocr is None:
        return ()
    if frame[873:888, 300:336, 1].max() < 192:
        return ()
    region = frame[preview_editor_top(frame) + 7:862, 21:340]
    if not region.size:
        return ()
    y, x = np.where(region.min(2) > 137)
    if not len(x):
        return ()
    observed = []
    for margin in (4, 6):
        if np.ptp(y) > 22:
            value = lines(ocr, region, True, margin)
        else:
            value = read_line(ocr, region[max(0, int(y.min()) - margin):
                                          int(y.max()) + margin + 1,
                                      :min(319, int(x.max()) + margin + 1)])
        value = normalized_preview_text(value)
        if not value:
            return ()
        observed.append(value)
    return tuple(observed)


def preview_editor_top(frame):
    from relay_view import editor_top
    return editor_top(frame)


def normalized_preview(frame, draft, ocr):
    """Require two equal full-text OCR reads of the editor preview."""
    if getattr(draft, "kind", None) != "text":
        return bool(preview(frame, draft, ocr))
    wanted = normalized_preview_text(getattr(draft, "text", ""))
    return bool(wanted and preview_digests(frame, ocr) == (wanted, wanted))


def strict_group_echo_status(source, current, expected, ocr, *, semantic_status=None):
    """Delegate the public two-stage group echo proof."""
    from studio_preview import strict_group_echo_status as check
    return check(source, current, expected, ocr, semantic_status=semantic_status)


def _frame_from_read(value):
    if isinstance(value, tuple) and value and hasattr(value[0], "shape"):
        return value[0]
    return value


def _clear_frame(frame):
    if hasattr(frame, "fill"):
        frame.fill(0)


def _tick(w):
    try:
        import win32api
        return win32api.GetLastInputInfo()
    except (ImportError, AttributeError):
        return getattr(w, "input_tick", None)


def _tick_unchanged(w, tick):
    if tick is None:
        return True
    return _tick(w) == tick


def wait_exact_unicode_preview(w, draft, ocr, header_fn, guard, input_tick,
                               *, timeout=2.0, clock=time.monotonic,
                               sleep=time.sleep):
    """Wait for two independent complete previews without refreshing a ticket."""
    end = clock() + timeout
    matches = 0
    attempts = 0
    while clock() < end and attempts < 12:
        if not guard() or not _tick_unchanged(w, input_tick):
            return False
        header_fn()
        frame = _frame_from_read(w.read())
        try:
            ok = normalized_preview(frame, draft, ocr)
        finally:
            _clear_frame(frame)
        attempts += 1
        if not guard() or not _tick_unchanged(w, input_tick):
            return False
        matches = matches + 1 if ok else 0
        if matches >= 2:
            return True
        sleep(.08)
    return False


def unicode_input_units(text):
    """Encode text as UTF-16 code units for Qt's Unicode input path."""
    if (not isinstance(text, str) or not text or len(text) > 1600 or "\x00" in text
            or any(ord(c) < 32 and c not in "\r\n\t" for c in text)):
        raise ValueError("unsupported_text_input")
    raw = text.encode("utf-16-le")
    return [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]


def exact_group_keyboard_focus(hwnd, last_tick):
    """Read-only proof that the verified top-level editor still owns focus."""
    try:
        import win32api as api
        import win32gui as gui
        import win32process as proc
    except ImportError:
        return False
    if gui.GetForegroundWindow() != hwnd or api.GetLastInputInfo() != last_tick:
        return False
    if any(api.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 13, 16, 17, 18, 27, 91, 92)):
        return False

    class GuiInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD), ("flags", wt.DWORD),
            ("hwndActive", wt.HWND), ("hwndFocus", wt.HWND),
            ("hwndCapture", wt.HWND), ("hwndMenuOwner", wt.HWND),
            ("hwndMoveSize", wt.HWND), ("hwndCaret", wt.HWND),
            ("rcCaret", wt.RECT),
        ]

    info = GuiInfo()
    info.cbSize = ctypes.sizeof(info)
    tid, _pid = proc.GetWindowThreadProcessId(hwnd)
    if not ctypes.windll.user32.GetGUIThreadInfo(tid, ctypes.byref(info)):
        return False
    return bool(
        info.hwndActive == hwnd and info.hwndFocus and
        gui.GetAncestor(info.hwndFocus, 2) == hwnd and
        not info.hwndCapture and not info.hwndMenuOwner and not info.hwndMoveSize
    )


def unicode_type_text(w, text, guard):
    """Type Unicode code units through the already-focused editor.

    This is a fallback for text that cannot use the clipboard lease.  It never
    activates a window; every segment is preceded by the focus and input-tick
    proof supplied by ``guard``.
    """
    try:
        import win32api
    except ImportError:
        return False
    if any(c in text for c in ("\r", "\n", "\t")):
        return False
    if not guard() or not exact_group_keyboard_focus(w.h, win32api.GetLastInputInfo()):
        return False

    class KeyboardInput(ctypes.Structure):
        _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                    ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class MouseInput(ctypes.Structure):
        _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                    ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t)]

    class HardwareInput(ctypes.Structure):
        _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]

    class InputUnion(ctypes.Union):
        _fields_ = [("ki", KeyboardInput), ("mi", MouseInput), ("hi", HardwareInput)]

    class Input(ctypes.Structure):
        _fields_ = [("type", wt.DWORD), ("u", InputUnion)]

    send = ctypes.windll.user32.SendInput
    send.argtypes = (wt.UINT, ctypes.POINTER(Input), ctypes.c_int)
    send.restype = wt.UINT
    for offset in range(0, len(text), 60):
        if not guard() or not exact_group_keyboard_focus(w.h, win32api.GetLastInputInfo()):
            return False
        segment = unicode_input_units(text[offset:offset + 60])
        events = (Input * (len(segment) * 2))()
        for index, unit in enumerate(segment):
            events[index * 2].type = 1
            events[index * 2].u.ki = KeyboardInput(0, unit, 0x0004, 0, 0)
            events[index * 2 + 1].type = 1
            events[index * 2 + 1].u.ki = KeyboardInput(0, unit, 0x0004 | 0x0002, 0, 0)
        if send(len(events), events, ctypes.sizeof(Input)) != len(events):
            return False
        time.sleep(.04)
    return True


def safe_text_entry(w, draft, guard, ocr, ownership=None):
    """Use an owned clipboard lease, then the verified Unicode fallback."""
    from private_exact_preview import begin
    if ownership is not None and hasattr(ownership, "phase"):
        ownership.phase("input_started", _tick(w))
    lease = begin(draft.text, guard, existing=False)
    if lease is not None:
        return "clipboard", lease
    frame = _frame_from_read(w.read())
    try:
        if not empty(frame):
            if ownership is not None and hasattr(ownership, "phase"):
                ownership.phase("unarmed_pending", _tick(w))
            return "unverified", None
    finally:
        _clear_frame(frame)
    if unicode_type_text(w, draft.text, guard):
        return "unicode", None
    frame = _frame_from_read(w.read())
    try:
        if ownership is not None and hasattr(ownership, "phase"):
            ownership.phase("not_written" if empty(frame) else "unarmed_pending", _tick(w))
    finally:
        _clear_frame(frame)
    return "not_written", None


class Window:
    """Minimal verified client-pixel reader used by the base editor adapter."""

    @staticmethod
    def _pixels(owner, x, y, width, height):
        import win32con
        import win32gui

        hwnd = owner.h
        left, top = win32gui.ClientToScreen(hwnd, (0, 0))
        screen = win32gui.GetDC(0)
        dest = win32gui.CreateCompatibleDC(screen)
        bitmap = win32gui.CreateCompatibleBitmap(screen, width, height)
        try:
            previous = win32gui.SelectObject(dest, bitmap)
            win32gui.PatBlt(dest, 0, 0, width, height, win32con.BLACKNESS)
            win32gui.BitBlt(dest, 0, 0, width, height, screen, left + x, top + y,
                            win32con.SRCCOPY)
            win32gui.SelectObject(dest, previous)
            raw = ctypes.create_string_buffer(width * height * 4)
            if ctypes.windll.gdi32.GetBitmapBits(ctypes.c_void_p(int(bitmap)), len(raw), raw) != len(raw):
                raise RuntimeError("pixel_format")
            return np.frombuffer(raw, np.uint8).reshape(height, width, 4)[:, :, :3].copy()
        finally:
            win32gui.DeleteDC(dest)
            win32gui.ReleaseDC(0, screen)
            win32gui.DeleteObject(bitmap)
