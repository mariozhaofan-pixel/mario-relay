"""Short-lived, sequence-owned CF_DIB clipboard leases.

The lease is an optional transport primitive for an already-authorized caller;
it never sends input and never reads a real clipboard unless the caller uses
the default Windows backend.  Every pre-existing clipboard format is copied in
memory before mutation.  Formats that cannot be copied and restored safely are
rejected before ``EmptyClipboard``.  Restoration is sequence-conditional, so a
new clipboard owner is never overwritten.
"""
from __future__ import annotations

from contextlib import contextmanager, suppress
from dataclasses import dataclass
from io import BytesIO
import ctypes
from ctypes import wintypes as wt
from pathlib import Path
import struct
import time
from typing import Callable, Iterable
import uuid

import numpy as np
from PIL import Image


CF_TEXT = 1
CF_METAFILEPICT = 3
CF_BITMAP = 2
CF_PALETTE = 9
CF_UNICODETEXT = 13
CF_ENHMETAFILE = 14
CF_DIB = 8
CF_DIBV5 = 17
CF_OEMTEXT = 7
CF_HDROP = 15
CF_LOCALE = 16
CF_DSPBITMAP = 0x82
CF_DSPMETAFILEPICT = 0x83
CF_DSPENHMETAFILE = 0x8E
CF_OWNERDISPLAY = 0x80

BI_RGB = 0
IMAGE_BITMAP = 0
LR_CREATEDIBSECTION = 0x00002000
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040

_MARKER_NAMES = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "CanIncludeInClipboardHistory",
    "CanUploadToCloudClipboard",
)
_BITMAP_FORMATS = {CF_BITMAP, CF_DSPBITMAP}
_UNSUPPORTED_HANDLE_FORMATS = {
    CF_METAFILEPICT, CF_PALETTE, CF_ENHMETAFILE, CF_DSPMETAFILEPICT,
    CF_DSPENHMETAFILE, CF_OWNERDISPLAY,
}
_METADATA_NAMES = {"dataobject", "ole private data"}
_INDEPENDENT_REGISTERED_NAMES = {
    "html format", "rich text format", "text/html", "text/rtf",
    "application/rtf", "text/plain", "image/png", "image/jpeg",
    "image/bmp", "image/tiff", "image/gif", "image/webp", "image/jpg",
    "image/pbm", "image/pgm", "image/ppm", "image/xbm", "image/xpm",
    "application/x-capturer-status", "wechatscreenshotformat",
    "wechat_richedit_format", "qq_unicode_richedit_format", "x-application-mimetype-xwechat",
    "chromium web custom mime data format", "chromium internal source rfh token",
    "chromium internal source url",
    "uniformresourcelocator", "uniformresourcelocatorw",
}
_WECHAT_SCREENSHOT_NAMES = {
    "application/x-capturer-status", "wechatscreenshotformat",
}
_STANDARD_GLOBAL_FORMATS = {
    CF_TEXT, CF_OEMTEXT, CF_DIB, CF_DIBV5, CF_UNICODETEXT, CF_HDROP,
    CF_LOCALE, 4, 5, 6, 10, 11, 12, 0x81,
}


class ClipboardLeaseError(Exception):
    """An image lease could not be established without risking clipboard loss."""


@dataclass
class _FormatEntry:
    fmt: int
    kind: str
    data: bytearray | None = None
    handle: object | None = None
    rollback: object | None = None


@dataclass
class ClipboardSnapshot:
    sequence: int
    entries: list[_FormatEntry]
    released: bool = False

    def clear(self, backend=None):
        if self.released:
            return
        self.released = True
        for entry in self.entries:
            if entry.data is not None:
                entry.data[:] = b"\0" * len(entry.data)
                entry.data = None
            if entry.kind == "bitmap" and entry.handle:
                if backend is not None:
                    with suppress(Exception):
                        backend.delete_bitmap(entry.handle)
                entry.handle = None
            if entry.rollback is not None and backend is not None:
                with suppress(Exception):
                    backend.free_global(entry.rollback)
                entry.rollback = None


def _is_metadata_name(name):
    return str(name or "").casefold() in _METADATA_NAMES


def _is_independent_format(fmt, name, marker_formats=()):
    if fmt in _STANDARD_GLOBAL_FORMATS or fmt in _BITMAP_FORMATS:
        return True
    if fmt in marker_formats:
        return True
    return str(name or "").casefold() in _INDEPENDENT_REGISTERED_NAMES


def _wechat_screenshot_ready(names: Iterable[str], formats: Iterable[int]):
    screenshot_seen = any(str(name or "").casefold() in _WECHAT_SCREENSHOT_NAMES
                          for name in names)
    return not screenshot_seen or CF_DIB in set(formats)


def _handle_value(handle):
    if handle is None:
        return 0
    if isinstance(handle, int):
        return handle
    return int(getattr(handle, "value", 0) or 0)


def _png_to_dib(png_bytes: bytes) -> bytes:
    """Decode one first frame and return a top-down 32-bit CF_DIB payload."""
    if isinstance(png_bytes, bytearray):
        png_bytes = bytes(png_bytes)
    if not isinstance(png_bytes, bytes) or not png_bytes:
        raise ClipboardLeaseError("image_invalid")
    try:
        with Image.open(BytesIO(png_bytes)) as image:
            width, height = map(int, image.size)
            if image.format not in {"PNG", "JPEG", "WEBP", "GIF"}:
                raise ClipboardLeaseError("image_format")
            if width < 1 or height < 1 or width * height > 16_000_000:
                raise ClipboardLeaseError("image_size")
            image.seek(0)
            rgba = np.asarray(image.convert("RGBA"), dtype=np.uint8).copy()
    except ClipboardLeaseError:
        raise
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise ClipboardLeaseError("image_decode") from exc
    try:
        # Windows DIB scanlines are BGR(A); a negative height means top-down.
        bgra = rgba[:, :, [2, 1, 0, 3]].tobytes(order="C")
        header = struct.pack(
            "<IiiHHIIiiII", 40, width, -height, 1, 32, BI_RGB,
            len(bgra), 0, 0, 0, 0,
        )
        return header + bgra
    finally:
        rgba.fill(0)


class WinClipboardBackend:
    """Win32 standard clipboard wrapper used only when explicitly selected."""

    def __init__(self):
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.gdi = ctypes.WinDLL("gdi32", use_last_error=True)

        self.user.OpenClipboard.argtypes = [wt.HWND]
        self.user.OpenClipboard.restype = wt.BOOL
        self.user.CloseClipboard.argtypes = []
        self.user.CloseClipboard.restype = wt.BOOL
        self.user.EmptyClipboard.argtypes = []
        self.user.EmptyClipboard.restype = wt.BOOL
        self.user.EnumClipboardFormats.argtypes = [wt.UINT]
        self.user.EnumClipboardFormats.restype = wt.UINT
        self.user.GetClipboardData.argtypes = [wt.UINT]
        self.user.GetClipboardData.restype = wt.HANDLE
        self.user.GetClipboardFormatNameW.argtypes = [wt.UINT, wt.LPWSTR, ctypes.c_int]
        self.user.GetClipboardFormatNameW.restype = ctypes.c_int
        self.user.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
        self.user.SetClipboardData.restype = wt.HANDLE
        self.user.RegisterClipboardFormatW.argtypes = [wt.LPCWSTR]
        self.user.RegisterClipboardFormatW.restype = wt.UINT
        self.user.GetClipboardSequenceNumber.argtypes = []
        self.user.GetClipboardSequenceNumber.restype = wt.DWORD
        self.user.GetClipboardOwner.argtypes = []
        self.user.GetClipboardOwner.restype = wt.HWND
        self.user.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        self.user.GetWindowThreadProcessId.restype = wt.DWORD
        self.user.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR,
                                              wt.DWORD, ctypes.c_int, ctypes.c_int,
                                              ctypes.c_int, ctypes.c_int, wt.HWND,
                                              wt.HMENU, wt.HINSTANCE, wt.LPVOID]
        self.user.CreateWindowExW.restype = wt.HWND
        self.user.DestroyWindow.argtypes = [wt.HWND]
        self.user.DestroyWindow.restype = wt.BOOL

        self.kernel.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
        self.kernel.GlobalAlloc.restype = wt.HGLOBAL
        self.kernel.GlobalLock.argtypes = [wt.HGLOBAL]
        self.kernel.GlobalLock.restype = ctypes.c_void_p
        self.kernel.GlobalUnlock.argtypes = [wt.HGLOBAL]
        self.kernel.GlobalUnlock.restype = wt.BOOL
        self.kernel.GlobalFree.argtypes = [wt.HGLOBAL]
        self.kernel.GlobalFree.restype = wt.HGLOBAL
        self.kernel.GlobalSize.argtypes = [wt.HGLOBAL]
        self.kernel.GlobalSize.restype = ctypes.c_size_t

        self.user.CopyImage.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_int,
                                        ctypes.c_int, wt.UINT]
        self.user.CopyImage.restype = wt.HANDLE
        self.gdi.DeleteObject.argtypes = [wt.HANDLE]
        self.gdi.DeleteObject.restype = wt.BOOL

        self.marker_formats = tuple(
            self._register(name) for name in _MARKER_NAMES
        )
        self.owner_hwnd = self.user.CreateWindowExW(
            0, "STATIC", "mario-relay-clipboard-lease", 0,
            0, 0, 0, 0, None, None, None, None,
        )
        if not self.owner_hwnd:
            raise ClipboardLeaseError("clipboard_owner_unavailable")

    def close(self):
        if self.owner_hwnd:
            self.user.DestroyWindow(self.owner_hwnd)
            self.owner_hwnd = None

    def _register(self, name):
        value = int(self.user.RegisterClipboardFormatW(name))
        if not value:
            raise ClipboardLeaseError("clipboard_marker_unavailable")
        return value

    def sequence(self):
        return int(self.user.GetClipboardSequenceNumber())

    def owner_pid(self, hwnd=None):
        """Return the process owning the current clipboard HWND."""
        hwnd = self.user.GetClipboardOwner() if hwnd is None else hwnd
        if not hwnd:
            return 0
        pid = wt.DWORD()
        if not self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
            return 0
        return int(pid.value)

    def _open(self):
        for wait in (0.0, 0.015, 0.030, 0.055, 0.090):
            if wait:
                time.sleep(wait)
            if self.user.OpenClipboard(self.owner_hwnd):
                return
        raise ClipboardLeaseError("clipboard_busy")

    def _close(self):
        self.user.CloseClipboard()

    def delete_bitmap(self, handle):
        if handle:
            self.gdi.DeleteObject(handle)

    def free_global(self, handle):
        if handle:
            self.kernel.GlobalFree(handle)

    def _format_name(self, fmt):
        names = {
            CF_TEXT: "CF_TEXT", CF_OEMTEXT: "CF_OEMTEXT",
            CF_UNICODETEXT: "CF_UNICODETEXT", CF_DIB: "CF_DIB",
            CF_DIBV5: "CF_DIBV5", CF_HDROP: "CF_HDROP", CF_LOCALE: "CF_LOCALE",
        }
        if fmt in names:
            return names[fmt]
        buffer = ctypes.create_unicode_buffer(256)
        length = self.user.GetClipboardFormatNameW(fmt, buffer, len(buffer))
        return buffer.value[:length] if length else ""

    def _independent_format(self, fmt, name):
        return _is_independent_format(fmt, name, self.marker_formats)

    def _copy_global(self, handle):
        size = int(self.kernel.GlobalSize(handle))
        if size <= 0:
            raise ClipboardLeaseError("unsupported_clipboard_format")
        pointer = self.kernel.GlobalLock(handle)
        if not pointer:
            raise ClipboardLeaseError("clipboard_data_unreadable")
        try:
            return bytearray(ctypes.string_at(pointer, size))
        finally:
            self.kernel.GlobalUnlock(handle)

    def _copy_bitmap(self, handle):
        copy = self.user.CopyImage(handle, IMAGE_BITMAP, 0, 0, LR_CREATEDIBSECTION)
        if not copy:
            raise ClipboardLeaseError("clipboard_bitmap_unreadable")
        return copy

    def _prepare_rollback(self, snapshot):
        """Preallocate every HGLOBAL needed before any clipboard is emptied."""
        for entry in snapshot.entries:
            if entry.kind == "global":
                entry.rollback = self._alloc_global(entry.data or b"")

    def snapshot(self):
        initial = self.sequence()
        snapshot = None
        self._open()
        try:
            if self.sequence() != initial:
                return None
            entries = []
            independent_count = 0
            saw_format = False
            screenshot_names = []
            fmt = 0
            while True:
                fmt = int(self.user.EnumClipboardFormats(fmt))
                if not fmt:
                    break
                saw_format = True
                name = self._format_name(fmt)
                if _is_metadata_name(name):
                    # DataObject/Ole Private Data belongs to the producing
                    # process/COM apartment.  Never copy its handle back.
                    continue
                if name.casefold() in _WECHAT_SCREENSHOT_NAMES:
                    screenshot_names.append(name)
                if fmt in _UNSUPPORTED_HANDLE_FORMATS:
                    raise ClipboardLeaseError("unsupported_clipboard_format")
                if not self._independent_format(fmt, name) and fmt not in self._marker_set:
                    raise ClipboardLeaseError("unsupported_clipboard_format")
                handle = self.user.GetClipboardData(fmt)
                if fmt in self._marker_set and not handle:
                    entries.append(_FormatEntry(fmt, "null"))
                    continue
                if (fmt==CF_BITMAP and not handle and
                        any(entry.fmt in (CF_DIB,CF_DIBV5) for entry in entries)):
                    # Windows advertises a synthesized GDI bitmap even where
                    # it cannot materialize one. The original DIB is complete.
                    continue
                if not handle:
                    raise ClipboardLeaseError("clipboard_format_unavailable")
                if fmt in _BITMAP_FORMATS:
                    try:
                        copy=self._copy_bitmap(handle)
                    except ClipboardLeaseError:
                        # A published DIB can also advertise a synthesized DDB
                        # that CopyImage cannot duplicate. Windows reconstructs
                        # the display bitmap from the original DIB on restore.
                        if fmt==CF_BITMAP and any(e.fmt in (CF_DIB,CF_DIBV5) for e in entries):
                            continue
                        raise
                    entries.append(_FormatEntry(fmt, "bitmap", handle=copy))
                    independent_count += 1
                    continue
                entries.append(_FormatEntry(fmt, "global", data=self._copy_global(handle)))
                if fmt not in self._marker_set:
                    independent_count += 1
            if not _wechat_screenshot_ready(
                    screenshot_names, [entry.fmt for entry in entries]):
                raise ClipboardLeaseError("wechat_screenshot_without_cf_dib")
            if saw_format and independent_count == 0:
                raise ClipboardLeaseError("clipboard_data_not_reusable")
            if self.sequence() != initial:
                raise ClipboardLeaseError("clipboard_changed")
            snapshot = ClipboardSnapshot(initial, entries)
            self._prepare_rollback(snapshot)
            return snapshot
        except Exception:
            for entry in locals().get("entries", ()):
                if entry.data is not None:
                    entry.data[:] = b"\0" * len(entry.data)
                if entry.kind == "bitmap" and entry.handle:
                    self.delete_bitmap(entry.handle)
                if entry.rollback:
                    self.free_global(entry.rollback)
            raise
        finally:
            self._close()

    @property
    def _marker_set(self):
        return set(self.marker_formats)

    def _alloc_global(self, data):
        handle = self.kernel.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(data))
        if not handle:
            raise ClipboardLeaseError("clipboard_memory_unavailable")
        pointer = self.kernel.GlobalLock(handle)
        if not pointer:
            self.kernel.GlobalFree(handle)
            raise ClipboardLeaseError("clipboard_memory_unavailable")
        try:
            ctypes.memmove(pointer, bytes(data), len(data))
        finally:
            self.kernel.GlobalUnlock(handle)
        return handle

    def _set(self, fmt, handle):
        result = self.user.SetClipboardData(fmt, handle)
        # A NULL handle is the documented marker/delayed-rendering form.  The
        # marker APIs intentionally use NULL and return NULL on success.
        if handle is None:
            return True
        return bool(result)

    @staticmethod
    def _text_bytes(text):
        if not isinstance(text, str) or not text:
            raise ClipboardLeaseError("text_invalid")
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        return (normalized.replace("\n", "\r\n") + "\0").encode("utf-16-le")

    @staticmethod
    def _decode_text(data):
        if not isinstance(data, (bytes, bytearray)) or len(data) < 2:
            return None
        raw = bytes(data)
        if len(raw) % 2:
            raw = raw[:-1]
        try:
            value = raw.decode("utf-16-le", "strict").split("\0", 1)[0]
        except UnicodeDecodeError:
            return None
        return value.replace("\r\n", "\n").replace("\r", "\n")

    def read_unicode(self, *, sequence=None, owner_pid=None):
        """Read CF_UNICODETEXT while retaining the owner proof after rendering.

        ``GetClipboardData`` may synchronously ask the owner to render a
        delayed format.  That callback can publish a new sequence while the
        clipboard remains open, so a changed sequence is returned to the
        caller for a second proof instead of being treated as an old read.
        """
        self._open()
        try:
            actual_sequence = self.sequence()
            actual_owner = self.owner_pid()
            if sequence is not None and actual_sequence != int(sequence):
                return None
            if owner_pid is not None and actual_owner != int(owner_pid):
                return None
            handle = self.user.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return None
            value = self._decode_text(self._copy_global(handle))
            # The owner must remain the same across delayed rendering.  The
            # sequence is intentionally not required to remain unchanged;
            # accept_copy() adopts the latest target-owned sequence below.
            if self.owner_pid() != actual_owner:
                return None
            return value
        finally:
            self._close()

    def _restore_open(self, snapshot):
        if not self.user.EmptyClipboard():
            return False
        try:
            for entry in snapshot.entries:
                if entry.kind == "null":
                    if not self._set(entry.fmt, None):
                        raise ClipboardLeaseError("clipboard_restore_failed")
                elif entry.kind == "bitmap":
                    if not entry.handle or not self._set(entry.fmt, entry.handle):
                        raise ClipboardLeaseError("clipboard_restore_failed")
                    entry.handle = None  # ownership transferred to clipboard
                else:
                    handle = entry.rollback
                    # All rollback HGLOBALs must have been allocated before
                    # the original clipboard was emptied.
                    if not handle:
                        raise ClipboardLeaseError("clipboard_rollback_unprepared")
                    if not self._set(entry.fmt, handle):
                        raise ClipboardLeaseError("clipboard_restore_failed")
                    entry.rollback = None  # ownership transferred
            return True
        except Exception:
            return False

    def install(self, snapshot, dib, guard):
        return self._install_data(snapshot, dib, guard, CF_DIB)

    def _install_data(self, snapshot, data, guard, fmt_id):
        if not guard():
            return None
        if any(entry.kind == "global" and not entry.rollback
               for entry in snapshot.entries):
            raise ClipboardLeaseError("clipboard_rollback_unprepared")
        image_handle = None
        marker_handles = []
        opened = False
        empty_attempted = False
        try:
            # Allocate all new data before taking ownership.  In particular,
            # rollback memory from snapshot() is already ready before the old
            # clipboard is ever emptied.
            image_handle = self._alloc_global(data)
            for _ in self.marker_formats:
                marker_handles.append(self._alloc_global(b"\0\0\0\0"))
            self._open()
            opened = True
            try:
                if self.sequence() != snapshot.sequence or not guard():
                    return None
                empty_attempted = True
                if not self.user.EmptyClipboard():
                    raise ClipboardLeaseError("clipboard_empty_failed")
                if not self._set(fmt_id, image_handle):
                    raise ClipboardLeaseError("clipboard_file_failed" if fmt_id == CF_HDROP else "clipboard_image_failed")
                image_handle = None
                for index, fmt in enumerate(self.marker_formats):
                    marker = marker_handles[index]
                    if not self._set(fmt, marker):
                        raise ClipboardLeaseError("clipboard_marker_failed")
                    marker_handles[index] = None
            except Exception:
                if empty_attempted and not self._restore_open(snapshot):
                    raise ClipboardLeaseError("clipboard_restore_failed")
                raise
            # Windows publishes synthesized bitmap formats on CloseClipboard.
            # Bind the lease to that published sequence only if we still own it.
            self._close()
            opened = False
            sequence = self.sequence()
            if self.user.GetClipboardOwner() != self.owner_hwnd:
                raise ClipboardLeaseError("clipboard_changed_not_owned")
            return sequence
        finally:
            if opened:
                self._close()
            if image_handle:
                self.kernel.GlobalFree(image_handle)
            for marker in marker_handles:
                if marker:
                    self.kernel.GlobalFree(marker)

    def install_text(self, snapshot, text, guard):
        """Atomically install Unicode text and lease markers over a snapshot."""
        if not guard():
            return None
        if any(entry.kind == "global" and not entry.rollback
               for entry in snapshot.entries):
            raise ClipboardLeaseError("clipboard_rollback_unprepared")
        text_handle = None
        marker_handles = []
        opened = False
        empty_attempted = False
        try:
            text_handle = self._alloc_global(self._text_bytes(text))
            for _ in self.marker_formats:
                marker_handles.append(self._alloc_global(b"\0\0\0\0"))
            self._open()
            opened = True
            try:
                if self.sequence() != snapshot.sequence or not guard():
                    return None
                empty_attempted = True
                if not self.user.EmptyClipboard():
                    raise ClipboardLeaseError("clipboard_empty_failed")
                if not self._set(CF_UNICODETEXT, text_handle):
                    raise ClipboardLeaseError("clipboard_text_failed")
                text_handle = None
                for index, fmt in enumerate(self.marker_formats):
                    marker = marker_handles[index]
                    if not self._set(fmt, marker):
                        raise ClipboardLeaseError("clipboard_marker_failed")
                    marker_handles[index] = None
            except Exception:
                if empty_attempted and not self._restore_open(snapshot):
                    raise ClipboardLeaseError("clipboard_restore_failed")
                raise
            self._close()
            opened = False
            sequence = self.sequence()
            if self.user.GetClipboardOwner() != self.owner_hwnd:
                raise ClipboardLeaseError("clipboard_changed_not_owned")
            return sequence
        finally:
            if opened:
                self._close()
            if text_handle:
                self.kernel.GlobalFree(text_handle)
            for marker in marker_handles:
                if marker:
                    self.kernel.GlobalFree(marker)

    @staticmethod
    def _hdrop_bytes(path):
        try:
            candidate = Path(path).expanduser().resolve(strict=True)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise ClipboardLeaseError("file_invalid") from exc
        if not candidate.is_file() or candidate.suffix.casefold() != ".md":
            raise ClipboardLeaseError("file_invalid")
        value = str(candidate)
        if not value:
            raise ClipboardLeaseError("file_invalid")
        # DROPFILES uses a byte offset followed by UTF-16 paths terminated by
        # an additional UTF-16 NUL.  No file contents are read.
        header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
        return header + value.encode("utf-16-le") + b"\0\0\0\0"

    def install_file(self, snapshot, path, guard):
        return self._install_data(snapshot, self._hdrop_bytes(path), guard, CF_HDROP)

    def replace_text(self, sequence, text, guard, allowed_pids=()):
        """Replace an already-owned text lease without touching its snapshot."""
        if not guard():
            return None
        text_handle = None
        marker_handles = []
        opened = False
        try:
            text_handle = self._alloc_global(self._text_bytes(text))
            for _ in self.marker_formats:
                marker_handles.append(self._alloc_global(b"\0\0\0\0"))
            self._open()
            opened = True
            owner = self.owner_pid()
            allowed = {int(self.owner_pid(self.owner_hwnd)), *(int(pid) for pid in allowed_pids)}
            if self.sequence() != int(sequence) or owner not in allowed or not guard():
                return None
            if not self.user.EmptyClipboard():
                raise ClipboardLeaseError("clipboard_empty_failed")
            if not self._set(CF_UNICODETEXT, text_handle):
                raise ClipboardLeaseError("clipboard_text_failed")
            text_handle = None
            for index, fmt in enumerate(self.marker_formats):
                marker = marker_handles[index]
                if not self._set(fmt, marker):
                    raise ClipboardLeaseError("clipboard_marker_failed")
                marker_handles[index] = None
            self._close()
            opened = False
            sequence = self.sequence()
            if self.user.GetClipboardOwner() != self.owner_hwnd:
                raise ClipboardLeaseError("clipboard_changed_not_owned")
            return sequence
        finally:
            if opened:
                self._close()
            if text_handle:
                self.kernel.GlobalFree(text_handle)
            for marker in marker_handles:
                if marker:
                    self.kernel.GlobalFree(marker)

    def restore(self, snapshot, owned_sequence):
        self._open()
        try:
            if self.sequence() != owned_sequence:
                return False
            return self._restore_open(snapshot)
        finally:
            self._close()


class _ImageLease:
    def __init__(self, backend, snapshot, sequence, guard):
        self.backend = backend
        self.snapshot = snapshot
        self.sequence = int(sequence)
        self.guard = guard
        self.done = False
        self.failure_reason = None

    def owned(self):
        if self.done:
            return False
        try:
            if not self.guard():
                return False
            return self.backend.sequence() == self.sequence
        except Exception:
            return False

    def restore(self):
        if self.done:
            return False
        self.done = True
        try:
            if self.backend.sequence() != self.sequence:
                self.failure_reason = "clipboard_changed_not_owned"
                return False
            result = bool(self.backend.restore(self.snapshot, self.sequence))
            if not result:
                self.failure_reason = "clipboard_restore_failed"
            return result
        except Exception:
            self.failure_reason = "clipboard_restore_failed"
            return False
        finally:
            self.snapshot.clear(self.backend)


class _TextLease:
    def __init__(self, backend, snapshot, sequence, guard, target_pid):
        self.backend = backend
        self.snapshot = snapshot
        self.sequence = int(sequence)
        self.guard = guard
        self.target_pid = int(target_pid)
        self.done = False
        self.failure_reason = None
        self.accepted = False
        self.target_sequence = False

    def _backend_pid(self):
        return self.backend.owner_pid(self.backend.owner_hwnd)

    def owned(self):
        if self.done:
            return False
        try:
            if not self.guard() or self.backend.sequence() != self.sequence:
                return False
            return self.backend.owner_pid() in {self._backend_pid(), self.target_pid}
        except Exception:
            return False

    def begin_copy(self):
        """Install an opaque temporary text before the caller sends Ctrl+C."""
        if self.done or not self.guard():
            raise ClipboardLeaseError("clipboard_lease_unavailable")
        owner = self.backend.owner_pid()
        if self.backend.sequence() != self.sequence or owner not in {
            self._backend_pid(), self.target_pid
        }:
            raise ClipboardLeaseError("clipboard_not_owned")
        nonce = "\u2063" + uuid.uuid4().hex
        sequence = self.backend.replace_text(
            self.sequence,
            nonce,
            self.guard,
            allowed_pids=(self.target_pid,),
        )
        if sequence is None:
            raise ClipboardLeaseError("clipboard_changed_not_owned")
        self.sequence = int(sequence)
        self.accepted = False
        self.target_sequence = False
        return True

    def accept_copy(self, expected, timeout=0.65):
        """Accept only a fresh target-owned sequence with exact full readback."""
        if self.done or not isinstance(expected, str) or not expected:
            return False
        try:
            timeout = float(timeout)
        except (TypeError, ValueError, OverflowError):
            return False
        if timeout < 0 or not self.guard():
            return False
        baseline = self.sequence
        end = time.monotonic() + timeout
        while True:
            # EmptyClipboard synchronously notifies the preceding owner HWND.
            # This worker owns that HWND and has no GUI event loop of its own.
            if isinstance(self.backend, WinClipboardBackend):
                import win32gui
                win32gui.PumpWaitingMessages()
            if not self.guard():
                return False
            sequence = self.backend.sequence()
            if sequence != baseline:
                owner = self.backend.owner_pid()
                if not owner and time.monotonic()<end:
                    time.sleep(.02)
                    continue
                if owner != self.target_pid:
                    return False
                value = self.backend.read_unicode(
                    sequence=sequence,
                    owner_pid=self.target_pid,
                )
                # Re-check both proofs after the read.  A delayed render can
                # publish another sequence while GetClipboardData is open;
                # adopt that sequence only when the same target still owns it.
                if not self.guard():
                    return False
                current_sequence = self.backend.sequence()
                current_owner = self.backend.owner_pid()
                if current_sequence == baseline or current_owner != self.target_pid:
                    return False
                if value is None and time.monotonic()<end:
                    time.sleep(.02)
                    continue
                self.sequence = int(current_sequence)
                self.target_sequence = True
                if (isinstance(value, str)
                        and value.replace("\r\n", "\n").replace("\r", "\n")
                        == expected.replace("\r\n", "\n").replace("\r", "\n")):
                    self.accepted = True
                    return True
                # The target-owned sequence is still restorable, but a
                # partially rendered body is never accepted as exact.
                return False
            if time.monotonic() >= end:
                return False
            time.sleep(0.01)

    def restore(self):
        if self.done:
            return True
        self.done = True
        try:
            if self.backend.sequence() != self.sequence:
                # Another owner has changed the clipboard.  Never overwrite it.
                return True
            owner = self.backend.owner_pid()
            allowed = {self._backend_pid()}
            if self.accepted or self.target_sequence:
                allowed.add(self.target_pid)
            if owner not in allowed:
                return True
            result = bool(self.backend.restore(self.snapshot, self.sequence))
            if not result:
                self.failure_reason = "clipboard_restore_failed"
            return result
        except Exception:
            self.failure_reason = "clipboard_restore_failed"
            return False
        finally:
            self.snapshot.clear(self.backend)


@contextmanager
def text_lease(text, guard: Callable[[], bool], target_pid, *, backend=None):
    """Expose exact Unicode text while preserving the caller's clipboard.

    The caller owns all input.  This context never sends keys or changes focus.
    ``begin_copy`` and ``accept_copy`` provide a sequence-bound, target-PID
    readback proof for a later copy operation.
    """
    if not callable(guard):
        raise ClipboardLeaseError("clipboard_guard_unavailable")
    try:
        target_pid = int(target_pid)
    except (TypeError, ValueError, OverflowError):
        raise ClipboardLeaseError("target_pid_invalid")
    if target_pid <= 0:
        raise ClipboardLeaseError("target_pid_invalid")
    backend_created = False
    snapshot = None
    lease = None
    body_error = None
    try:
        if not guard():
            raise ClipboardLeaseError("clipboard_guard_unavailable")
        if backend is None:
            backend = WinClipboardBackend()
            backend_created = True
        snapshot = backend.snapshot()
        if snapshot is None:
            raise ClipboardLeaseError("clipboard_snapshot_failed")
        sequence = backend.install_text(snapshot, text, guard)
        if sequence is None:
            raise ClipboardLeaseError("clipboard_changed_not_owned")
        lease = _TextLease(backend, snapshot, sequence, guard, target_pid)
        yield lease
    except BaseException as exc:
        body_error = exc
        raise
    finally:
        restored = lease.restore() if lease else True
        if lease is None and snapshot is not None:
            snapshot.clear(backend)
        if backend_created:
            with suppress(Exception):
                backend.close()
        if not restored and body_error is None:
            raise ClipboardLeaseError(lease.failure_reason or "clipboard_restore_failed")
        if not restored and body_error is not None and hasattr(body_error, "add_note"):
            body_error.add_note(lease.failure_reason or "clipboard_restore_failed")


def image_lease(png_bytes, guard: Callable[[], bool], *, backend=None):
    """Lease a validated CF_DIB image until the directed paste completes."""
    return _data_lease(_png_to_dib(png_bytes), guard, backend, "install")


def file_lease(path, guard: Callable[[], bool], *, backend=None):
    """Lease one Markdown attachment as a Unicode CF_HDROP."""
    return _data_lease(path, guard, backend, "install_file")


@contextmanager
def _data_lease(value, guard, backend, install):
    snapshot = None
    lease = None
    backend_created = False
    body_error = None
    try:
        try:
            if callable(guard) and guard():
                if backend is None:
                    backend = WinClipboardBackend()
                    backend_created = True
                snapshot = backend.snapshot()
        except ClipboardLeaseError:
            snapshot = None
        if snapshot is not None and guard():
            owned_sequence = getattr(backend, install)(snapshot, value, guard)
            if owned_sequence is not None:
                lease = _ImageLease(backend, snapshot, owned_sequence, guard)
        yield lease.owned if lease else (lambda: False)
    except BaseException as exc:
        body_error = exc
        raise
    finally:
        restored = lease.restore() if lease else True
        if not lease and snapshot is not None:
            snapshot.clear(backend)
        if backend_created:
            with suppress(Exception):
                backend.close()
        if not restored and body_error is None:
            raise ClipboardLeaseError(lease.failure_reason or "clipboard_restore_failed")
        if not restored and body_error is not None and hasattr(body_error, "add_note"):
            body_error.add_note(lease.failure_reason or "clipboard_restore_failed")
