"""Exact-once Markdown file delivery through one verified Qt editor."""
from __future__ import annotations

from contextlib import suppress
from pathlib import Path
import time

import studio_send as send
from studio_image_outbox import _directed_key, _owned_hwnd, _recover_literal_v
from studio_text_outbox import _check_editor, _editor_click, _guard, _retained


class MarkdownOutboxError(send.Hold):
    """A Markdown file operation stopped before a verified click."""


def _validate_path(path):
    try:
        value = Path(path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise MarkdownOutboxError("Markdown 文件不存在，保留草稿") from exc
    if not value.is_file() or value.suffix.casefold() != ".md":
        raise MarkdownOutboxError("仅支持真实 Markdown 文件，保留草稿")
    name = value.name
    if not name or "\x00" in name:
        raise MarkdownOutboxError("Markdown 文件名无效，保留草稿")
    return value, name


def _normal(value):
    return "".join(str(value or "").split()).casefold()


def _ocr_filename(frame, filename, ocr, top, bottom):
    """Return exact filename boxes in one caller-owned frame region."""
    if frame is None or frame.ndim != 3 or bottom <= top:
        return ()
    try:
        result = ocr(frame[top:bottom, 5:357], use_det=True, use_cls=False)[0] or ()
    except (AttributeError, IndexError, TypeError, ValueError, RuntimeError):
        return ()
    expected = _normal(filename)
    found = []
    for item in result:
        try:
            box, text, score = item
            if float(score) < .82 or _normal(text) != expected:
                continue
            xs = [float(point[0]) for point in box]
            ys = [float(point[1]) for point in box]
            if not xs or not ys:
                continue
            found.append((min(xs) + 5, min(ys) + top,
                          max(xs) - min(xs), max(ys) - min(ys)))
        except (TypeError, ValueError, IndexError):
            continue
    return tuple(found)


def _editor_preview(frame, filename, ocr):
    from relay_view import editor_top

    top = editor_top(frame) + 4
    if frame[873:888, 300:336, 1].max() < 192:
        return False
    matches = _ocr_filename(frame, filename, ocr, top, 863)
    return len(matches) == 1 and matches[0][1] >= top


def _empty(frame, writer):
    return bool(writer.m.empty(frame))


def _echo_file(source, frame, filename, ocr, writer):
    """Prove one new right-side filename card and an empty editor."""
    from relay_view import editor_top

    if not _empty(frame, writer):
        return False
    top = 84
    bottom = min(768, editor_top(frame) - 3)
    current = _ocr_filename(frame, filename, ocr, top, bottom)
    if len(current) != 1:
        return False
    # The staged source is captured before this ticket.  A right-side filename
    # already present there cannot be claimed as this ticket's new echo.
    prior = _ocr_filename(source, filename, ocr, top,
                          min(768, editor_top(source) - 3))
    if prior:
        return False
    from studio_visual_inbox import _left_avatar_rows
    x, y, width, height = current[0]
    right=_left_avatar_rows(frame[:,::-1])
    left=_left_avatar_rows(frame)
    return (any(-6<=y-r<=42 for r in right) and not any(-6<=y-r<=42 for r in left)
            and x+width<301 and y+height<bottom)


def deliver_markdown(writer, rows, path, arm, *, staged=False,
                     sleep=time.sleep, preview_timeout=7.0,
                     echo_timeout=9.0):
    """Send one Markdown file through the verified editor exactly once.

    ``staged`` only verifies the already-present file card.  It never installs
    a second clipboard file or sends another paste operation.
    """
    source = None
    armed = False
    clicked = False
    try:
        if not callable(arm):
            raise MarkdownOutboxError("发送票据无效，保留草稿")
        path, filename = _validate_path(path)
        target = getattr(writer, "target", None)
        writer.text_mode = False
        writer.image_mode = True
        writer.focus(False)
        writer.verify()
        if not _owned_hwnd(target, writer):
            raise MarkdownOutboxError("窗口句柄与授权进程不一致，保留草稿")
        _check_editor(writer, rows, staged)
        source=writer.echo_frame.copy()
        tick = writer.input_tick
        if staged:
            _check_editor(writer, rows, True)
        else:
            if writer.peer is None:
                _editor_click(writer, tick)
            time.sleep(.10)
            _check_editor(writer, rows, False)
            if not _guard(writer, target, tick):
                raise MarkdownOutboxError("输入窗口已变化，保留草稿")
            from studio_image_clipboard import ClipboardLeaseError, file_lease
            from studio_fields import editor
            before_editor=editor(target)
            if before_editor:
                raise MarkdownOutboxError("保留现有草稿")
            try:
                with file_lease(path, lambda: _guard(writer, target, tick)) as owned:
                    if not owned():
                        raise MarkdownOutboxError("剪贴板内容需保留，未粘贴文件")
                    writer.markdown_paste_attempted=True
                    _directed_key(writer.h, target.pid,
                                  lambda: _guard(writer, target, tick) and owned(),
                                  "V", MarkdownOutboxError)
                    time.sleep(.42)
                    if not owned():
                        raise MarkdownOutboxError("文件输入时窗口或剪贴板已变化")
                    if _recover_literal_v(writer,before_editor,tick,lambda: _guard(writer,target,tick),owned):
                        writer.markdown_paste_attempted=False
                        raise MarkdownOutboxError("已清除误输入，重新核对文件")
            except ClipboardLeaseError as exc:
                if str(exc) == "clipboard_restore_failed":
                    raise MarkdownOutboxError("原剪贴板未恢复，请检查剪贴板") from exc
                raise MarkdownOutboxError("剪贴板已变化，保留当前内容") from exc
        previews = 0
        writer.preview_count = 0
        deadline = time.monotonic() + float(preview_timeout)
        while time.monotonic() < deadline and previews < 2:
            sleep(.10)
            frame, _ = writer.read(with_rows=False)
            try:
                proven = _retained(writer,frame) and _editor_preview(frame, filename, writer.ocr)
                previews = previews + 1 if proven else 0
                writer.preview_count = previews
            finally:
                frame.fill(0)
        if previews < 2:
            raise MarkdownOutboxError("文件卡片预览未核实，保留草稿")
        if not _guard(writer,target,tick):
            raise MarkdownOutboxError("文件输入期间有人工操作，保留草稿")
        if not arm():
            raise MarkdownOutboxError("发送已撤销，保留草稿")
        armed = True
        writer.click(313, 880, writer.input_tick)
        clicked = True
        matches = 0
        writer.echo_count = 0
        deadline = time.monotonic() + float(echo_timeout)
        while time.monotonic() < deadline:
            sleep(.15)
            try:
                frame = writer.read_image_echo()
            except (StopIteration, OSError, EOFError, ValueError, RuntimeError):
                matches = writer.echo_count = 0
                continue
            try:
                proven = _echo_file(source, frame, filename, writer.ocr, writer)
                matches = matches + 1 if proven else 0
                writer.echo_count = matches
                if matches >= 2:
                    return "CONFIRMED", "本机 Markdown 文件回显已确认"
            finally:
                frame.fill(0)
        return "UNKNOWN", "Markdown 文件回显未确认，不重发"
    except (MarkdownOutboxError, send.Hold) as exc:
        return ("UNKNOWN", "Markdown 文件回显未确认，不重发") if armed or clicked else ("HELD", str(exc))
    except Exception:
        return ("UNKNOWN", "Markdown 文件回显未确认，不重发") if armed or clicked else ("HELD", "文件发送前核验中断，保留草稿")
    finally:
        if source is not None:
            source.fill(0)
        with suppress(Exception):
            writer.close()
