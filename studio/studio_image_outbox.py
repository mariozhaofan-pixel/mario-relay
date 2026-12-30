"""Deliver an image through one verified Qt editor and the shared send ticket."""
from __future__ import annotations

from contextlib import suppress
from io import BytesIO
import ctypes
from ctypes import wintypes as wt
import time

import cv2
import numpy as np
from PIL import Image
import win32api
import win32con
import win32gui
import win32process

import studio_send as send
import studio_fields as fields
from studio_window_writer import dispatch

MAX_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 16_000_000
MAX_FRAMES = 200
_user=ctypes.WinDLL("user32",use_last_error=True)
_keyboard=wt.BYTE*256


class ImageOutboxError(send.Hold):
    """An image operation stopped before a verified click."""


def _owned_hwnd(target,writer):
    return (writer.h==target.hwnd and win32gui.IsWindow(target.hwnd)
            and win32process.GetWindowThreadProcessId(target.hwnd)[1]==target.pid)


def _directed_key(hwnd, pid, guard, key, error_type=ImageOutboxError, *, ctrl=True):
    """Send one key through the verified target UI queue.

    The caller keeps the target bound and supplies the operation-specific
    error class.  No global keyboard event or foreground activation is used.
    """
    try:
        key = str(key).upper()
        scan, virtual = {
            "A": (0x1E, ord("A")), "C": (0x2E, ord("C")),
            "V": (0x2F, ord("V")), "RIGHT": (0x4D, 0x27),
            "END": (0x4F, 0x23), "DELETE": (0x53, 0x2E), "BACKSPACE": (0x0E, 0x08),
        }[key]
    except (KeyError, TypeError, ValueError):
        raise error_type("不支持的定向按键")
    tid,actual=win32process.GetWindowThreadProcessId(hwnd)
    own=win32api.GetCurrentThreadId()
    state=_keyboard()
    if (actual!=pid or own==tid or not guard() or not _user.GetKeyboardState(state)
            or not _user.AttachThreadInput(own,tid,True)):
        raise error_type("编辑器尚未就绪")
    try:
        if not _user.GetKeyboardState(state) or not guard():
            raise error_type("窗口或剪贴板已变化")
        if any(state[k]&128 for k in (16,17,18,91,92,160,161,162,163,164,165)):
            raise error_type("检测到人工操作")
        if ctrl:
            keys=_keyboard(*state)
            keys[17]=keys[162]=128
            if not _user.SetKeyboardState(keys):
                raise error_type("无法核对定向输入")
        try:
            flags=((scan << 16) | 1) | (0x01000000 if key in ("RIGHT","END","DELETE") else 0)
            dispatch(hwnd,win32con.WM_KEYDOWN,virtual,flags)
            dispatch(hwnd,win32con.WM_KEYUP,virtual,0xC0000000 | flags)
        finally:
            if ctrl and not _user.SetKeyboardState(state):
                raise error_type("定向输入状态未恢复")
    finally:
        if not _user.AttachThreadInput(own,tid,False):
            raise error_type("编辑器状态未恢复")


def _paste_action(hwnd,pid,guard):
    """Compatibility entry point for the image outbox's Ctrl+V action."""
    return _directed_key(hwnd,pid,guard,"V",ImageOutboxError)


def _recover_literal_v(writer, before, tick, guard, owned):
    """Remove one accidental Ctrl+V literal only from a proven empty editor.

    Some Weixin builds can commit the ``V`` key while the clipboard lease is
    still valid.  The native editor is read twice and the exact single-letter
    value is replaced only while the target, user-input tick and clipboard
    lease remain unchanged.  Any other value is left untouched.
    """
    if before != "" or not guard() or not owned():
        return False
    import studio_fields as fields

    observed = fields.editor(writer.target)
    if observed not in ("v", "V"):
        return False
    if fields.editor(writer.target) != observed:
        return False
    if not guard() or not owned() or win32api.GetLastInputInfo() != tick:
        raise ImageOutboxError("图片输入时窗口或剪贴板已变化")
    if getattr(writer,"active_at_start",True):
        if not fields.replace_editor(writer.target, observed, ""):
            raise ImageOutboxError("误输入清理未确认，保留草稿")
    else:
        # SetValue can activate a background Weixin window.
        _directed_key(writer.h,writer.target.pid,lambda: guard() and owned() and
                      win32api.GetLastInputInfo()==tick,"BACKSPACE",ctrl=False)
    time.sleep(.08)
    if not guard() or not owned() or win32api.GetLastInputInfo() != tick:
        raise ImageOutboxError("图片输入时窗口或剪贴板已变化")
    if fields.editor(writer.target) != "":
        raise ImageOutboxError("误输入清理未确认，保留草稿")
    return True


def _paste(writer,data):
    from studio_image_clipboard import image_lease, ClipboardLeaseError
    import studio_fields as fields
    tick=win32api.GetLastInputInfo()
    def guard():
        return (writer.verify() and tick==win32api.GetLastInputInfo()
                and _owned_hwnd(writer.target,writer))
    if not guard() or not send.idle():
        raise ImageOutboxError("等待输入框空闲")
    # With no native value, keep the two WGC empty checks and skip literal recovery.
    before_editor = fields.editor(writer.target)
    if before_editor:
        raise ImageOutboxError("保留现有草稿")
    if getattr(writer,"image_mode",False) and getattr(writer,"peer",None) is None:
        # Weixin dispatches paste to its focused child widget. Select the
        # verified empty editor with local client coordinates, never the cursor.
        from studio_capture import action_point
        x,y=action_point(writer.target,90,822)
        pos=(y<<16)|x
        dispatch(writer.h,win32con.WM_LBUTTONDOWN,win32con.MK_LBUTTON,pos)
        if _owned_hwnd(writer.target,writer):
            dispatch(writer.h,win32con.WM_LBUTTONUP,0,pos)
        time.sleep(.16)
        if not guard():
            raise ImageOutboxError("编辑器状态变化，未粘贴")
    try:
        with image_lease(data,guard) as owned:
            if not owned():
                raise ImageOutboxError("剪贴板内容需保留，未粘贴图片")
            writer.image_paste_attempted=True
            _paste_action(writer.h,writer.target.pid,lambda:guard() and owned())
            # Qt queues QKeyEvent handling after the native call returns.
            # Keep the bitmap available for that event loop turn.
            time.sleep(.42)
            if not owned():
                raise ImageOutboxError("图片输入时窗口或剪贴板已变化")
            if _recover_literal_v(writer,before_editor,tick,guard,owned):
                writer.image_paste_attempted=False
                raise ImageOutboxError("已清除误输入，重新核对图片")
    except ClipboardLeaseError as exc:
        if str(exc)=="clipboard_restore_failed":
            raise ImageOutboxError("原剪贴板未恢复，请检查剪贴板") from exc
        raise ImageOutboxError("剪贴板已变化，保留当前内容") from exc
    if not guard():
        raise ImageOutboxError("图片输入时窗口已变化，保留草稿")


def _validate_image(data: bytes):
    if isinstance(data, bytearray):
        data = bytes(data)
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES:
        raise ImageOutboxError("图片内容无效，保留草稿")
    try:
        with Image.open(BytesIO(data)) as image:
            fmt = image.format
            frames = int(getattr(image, "n_frames", 1))
            width, height = map(int, image.size)
            if fmt not in {"PNG", "JPEG", "WEBP", "GIF"}:
                raise ImageOutboxError("图片格式不受支持，保留草稿")
            if width < 1 or height < 1 or width * height > MAX_PIXELS:
                raise ImageOutboxError("图片尺寸超出范围，保留草稿")
            if frames > MAX_FRAMES or width * height * frames > 64_000_000:
                raise ImageOutboxError("动图帧数超出范围，保留草稿")
            image.verify()
        # Require a complete decode of every frame.
        with Image.open(BytesIO(data)) as image:
            for index in range(frames):
                image.seek(index)
                image.load()
    except ImageOutboxError:
        raise
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning):
        raise ImageOutboxError("图片内容无法核验，保留草稿")
    # Decode through Pillow rather than cv2's container support: GIF is a
    # supported input but cv2 commonly returns no frame for it.  The first
    # frame is the exact artifact staged below; matching uses BGR like WGC.
    with Image.open(BytesIO(data)) as image:
        image.seek(0)
        rgb = np.asarray(image.convert("RGB"), dtype=np.uint8).copy()
    decoded = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    rgb.fill(0)
    if decoded.size == 0 or decoded.std() < 1:
        raise ImageOutboxError("图片像素无法核验，保留草稿")
    return data, decoded


def local_picture(data):
    """Normalize only a static user-selected picture. Never forward metadata."""
    from PIL import ImageOps
    with Image.open(BytesIO(data)) as image:
        if (image.format not in {"PNG","JPEG","WEBP"} or image.width*image.height>MAX_PIXELS
                or getattr(image,"n_frames",1)!=1):
            raise ValueError("static image required")
        pixels=ImageOps.exif_transpose(image).convert("RGBA")
        opaque=Image.new("RGB",pixels.size,"white")
        opaque.paste(pixels,mask=pixels.getchannel("A"))
        buf=BytesIO()
        opaque.save(buf,format="PNG")
        if buf.tell()>MAX_BYTES:
            raise ValueError("image too large")
        return buf.getvalue()


def _empty(frame, writer):
    return bool(writer.m.empty(frame))


def _same_scroll(source, frame, top, shift, kind):
    """Compare the full retained transcript, including labels, at native scale."""
    from relay_view import editor_top, unchanged
    from studio_visual_inbox import visible_tiles
    if shift is None or abs(editor_top(source)-top-shift)>7:
        return False
    new_tiles=visible_tiles(frame,kind)
    old_tiles=visible_tiles(source,kind)
    for dy in sorted(range(max(0,shift-5),shift+6),key=lambda d:abs(d-shift)):
        bottom=min(top-3,767-dy)
        if bottom-84<250:
            continue
        old=source[84+dy:bottom+dy,13:345]
        new=frame[84:bottom,13:345]
        if unchanged(old,new):
            return True
        if not new_tiles or not old_tiles:
            continue
        # Animation interiors can advance. Keep every surrounding pixel,
        # especially the speaker line, and require exactly aligned tile boxes.
        diff=cv2.absdiff(old,new)
        for _,(x,y,w,h) in new_tiles:
            if y+h>bottom or (x,y+dy,w,h) not in (rect for _,rect in old_tiles):
                continue
            diff[y-84:y+h-84,x-13:x+w-13]=0
        if np.count_nonzero(diff>26)<36:
            return True
    return False


def _only_picture(frame,expected,source=None):
    from group_media_transport_v4 import preview_evidence, anchor_evidence
    match = preview_evidence(frame, expected, source)
    if not match:
        return None
    # A matching picture alone does not rule out a second attachment or text.
    top = match["editor_top"]
    x, y, w, h = (match[k] for k in ("x", "y", "w", "h"))
    if y <= top or not 475 <= top <= 775:
        return None
    start = top + 4
    ink = (frame[start:862, 16:344].max(axis=2) >= 105)
    ink[max(0,y-start-3):y-start+h+3, max(0,x-19):x-16+w+3] = False
    # Qt uses the full inline picture height for its insertion caret.
    yy, xx = np.nonzero(ink)
    if len(xx):
        if np.ptp(xx)>1:
            return None
        if np.ptp(yy)>26:
            left=int(xx.min())+16
            if (not 0<=left-x-w<=5 or abs(int(yy.min())+start-y)>3 or
                    abs(int(yy.max())+start+1-y-h)>3 or
                    len(xx)!=(np.ptp(xx)+1)*(np.ptp(yy)+1)):
                return None
            pixels=frame[yy+start,xx+16]
            if not np.all(pixels==pixels[0]) or not (pixels[0,1]>pixels[0,0] and pixels[0,1]>pixels[0,2]):
                return None
    return match


def _preview(frame, expected, source, *, shift=None, kind="dm", aligned=True):
    from group_media_transport_v4 import anchor_evidence
    match=_only_picture(frame,expected,source)
    if match and shift is None:
        from relay_view import editor_top
        shift=editor_top(source)-match["editor_top"]
    if match and ((aligned and anchor_evidence(source,frame,match))
                  or _same_scroll(source,frame,match["editor_top"],shift,kind)):
        return match
    return None


def _retained_preview(frame,expected,source,before,current,shift):
    """Recover an expanded editor after the oldest nickname scrolls off."""
    if shift is None or min(len(before),len(current))<4:
        return False
    old,new=send.anchors(before),send.anchors(current)
    tail=old[-4:]
    if (new[-4:]!=tail or any(sum(seq[i:i+4]==tail for i in range(len(seq)-3))!=1
                            for seq in (old,new))):
        return False
    if any(abs((a[2]-b[2])-shift*1.25)>8 for a,b in zip(before[-4:],current[-4:])):
        return False
    from relay_view import editor_top
    if abs(editor_top(source)-editor_top(frame)-shift)>7:
        return False
    # Only leading, clipped names and times may be absent. Content and
    # direction of every retained row must still be identical.
    if len(current)>len(before) or send.content(before[-len(current):])!=send.content(current):
        return False
    for a,b in zip(before[-len(current):],current):
        if abs(a[2]-b[2]-shift*1.25)>8 or len(a)!=len(b):
            return False
        if any(x!=y and y is not None for x,y in zip(a[3:],b[3:])):
            return False
    return bool(_only_picture(frame,expected,source))


def _echo(source, frame, expected, writer):
    """Prove one new right image bubble, including direction and no error icon.

    The shared evidence routine deliberately does not assume a green Weixin
    outgoing bubble: image cards, sticker cards, and theme variants can use
    other fills.  Geometry, image pixels, direction, and the status-icon area
    remain the proof instead.
    """
    if not _empty(frame, writer):
        return False
    from group_media_transport_v4 import echo_evidence,locate_image
    result=echo_evidence(source,frame,expected)
    if result=="MATCH":
        return True
    if result=="IMAGE_MISMATCH":
        # Weixin can display a wide message card up to 250px, anchored
        # beside the avatar. Use the same unique append and pixel proof.
        from relay_view import added_rows
        fresh=added_rows(source,frame)
        if not fresh or len(fresh)!=1 or fresh[0][1]!="right":
            return False
        y=fresh[0][0]
        if not 88<=y<705:
            return False
        scale=min(1.,640/max(expected.shape[:2]))
        small=cv2.resize(expected,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
        try:
            hit=locate_image(frame[y-5:767,6:299],small,60,266)
        finally:
            small.fill(0)
        if not hit or abs(hit["y"]-5)>6:
            return False
        x=6+hit["x"]
        start=y-5+hit["y"]
        return (abs(x+hit["w"]-294)<=9 and x>=35 and
                frame[start:start+hit["h"],x-34:x-5].max()<=105)
    if result!="NO_UNIQUE_NEW_RIGHT_IMAGE":
        return False
    from studio_visual_inbox import _left_avatar_rows,visible_tiles
    from relay_view import unchanged,editor_top
    kind=writer.target.kind
    old=visible_tiles(source,kind)
    new=visible_tiles(frame,kind)
    if not old or not new:
        return False
    oy,(_,_,ow,oh)=old[-1]
    ny,(_,_,nw,nh)=new[-1]
    right=_left_avatar_rows(frame[:,::-1])
    prior_right=_left_avatar_rows(source[:,::-1])
    if (not right or abs(ow-nw)>2 or abs(oh-nh)>2 or ny>oy+1 or
            oy+oh>editor_top(source) or _left_avatar_rows(source)[-1]!=oy
            or _left_avatar_rows(frame)[-1]!=ny or sum(y>ny for y in right)!=1
            or any(oy<y<editor_top(source) for y in prior_right)):
        return False
    # The same previously received media and its sender line must precede
    # exactly one new right-hand row, even for an avatar split by a dark line.
    if not unchanged(source[oy:oy+32,25:57],frame[ny:ny+32,25:57]):
        return False
    if kind=="group" and not unchanged(source[oy:oy+20,58:182],frame[ny:ny+20,58:182]):
        return False
    y=right[-1]
    if y<ny+nh-3:
        return False
    found=locate_image(frame[y-4:768,35:298],expected,60,266)
    if not found or found["y"]>10:
        return False
    x=35+found["x"]
    start=y-4+found["y"]
    return (abs(x+found["w"]-294)<=9 and
            frame[start:start+found["h"],x-34:x-5].max()<=105)


def _anchored_photo(before,after):
    old=[item["id"] for item in before]
    new=[item["id"] for item in after]
    if (not old or len(new)<2 or not all(old+new) or len(set(old))!=len(old)
            or len(set(new))!=len(new) or old[-1] not in new):
        return None
    retained=new.index(old[-1])+1
    if old[-retained:]!=new[:retained] or set(old).intersection(new[retained:]):
        return None
    photos=[item for item in after[retained:] if item["image"]]
    return photos[0] if len(photos)==1 else None


def _appended_photo(before,after):
    """Use the retained chat tail, or just its photos when text IDs repaint."""
    photo=_anchored_photo(before,after)
    if photo or not any(row["image"] for row in before):
        return photo
    return _anchored_photo([row for row in before if row["image"]],
                           [row for row in after if row["image"]])


def _visible_outgoing_image(frame,expected,writer,native=None):
    """Verify the latest right image, optionally bound to its new native row."""
    from studio_visual_inbox import _left_avatar_rows
    from group_media_transport_v4 import locate_image
    if not _empty(frame,writer):
        return False
    right=_left_avatar_rows(frame[:,::-1])
    if not right:
        return False
    y=right[-1]
    hit=locate_image(frame[y-5:min(768,y+273),35:299],expected,60,266)
    if not hit or abs(hit["y"]-5)>6:
        return False
    x=35+hit["x"]
    top=y-5+hit["y"]
    if native is not None:
        from studio_capture import action_point,dpi_scale
        start=action_point(writer.target,x,top)[1]
        end=action_point(writer.target,x,top+hit["h"]-1)[1]
        scale=dpi_scale(writer.target.client_width)
        if (not 0<=start-native["y"]<=18*scale or
                not 0<=native["y"]+native["h"]-end<=22*scale):
            return False
    return bool(abs(x+hit["w"]-294)<=9 and frame[top:top+hit["h"],x-34:x-5].max()<=105)


def deliver_image(writer, rows, data: bytes, arm, *,
                  sleep=time.sleep, timeout=5.0, echo_timeout=7.0):
    """Deliver one validated image through a single exact-once click boundary.

    ``rows`` is the caller's source transcript from the same target. ``arm``
    must reserve the caller's durable ticket.  The function never calls arm
    until two fresh image previews and their source anchors are proven.
    """
    source = expected = None
    armed = False
    clicked = False
    try:
        if not callable(arm):
            raise ImageOutboxError("发送票据无效，保留草稿")
        data, expected = _validate_image(data)
        if max(expected.shape[:2])>640:
            scale=640/max(expected.shape[:2])
            full=expected
            expected=cv2.resize(full,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
            full.fill(0)
        target = getattr(writer, "target", None)
        writer.image_mode=True
        writer.focus(False)
        writer.verify()
        if not _owned_hwnd(target, writer):
            raise ImageOutboxError("窗口句柄与授权进程不一致，保留草稿")
        # Each read checks the full window identity and title. A pinned image
        # belongs to this window even when new messages replace the viewport.
        local=getattr(writer,"local_image",False)
        bound=local and getattr(writer,"bound_picture",False)
        request=getattr(writer,"request_row",None)
        def same_source(current):
            if bound:
                return _owned_hwnd(target,writer) and writer.verify()
            if not local:
                return send.exact_source(rows,current,request)
            matched = (len(rows)>=2 and send.anchors(rows)==send.anchors(current)
                       and all(abs(a[2]-b[2])<=8 for a,b in zip(rows,current)))
            if not matched or request is None:
                return matched
            return (send.request_visible(rows,request)
                    and send.request_visible(current,request))
        staged=getattr(writer,"resume_image_preview",False)
        if local:
            frame,current=writer.read(with_rows=not bound)
            try:
                if not same_source(current) or not (_only_picture(frame,expected) if staged else _empty(frame,writer)):
                    raise ImageOutboxError("窗口已有草稿或对话已变化，保留草稿")
            finally:
                frame.fill(0)
        else:
            writer.source(rows, empty=True)
        frame, current = writer.read(with_rows=not bound)
        try:
            if not same_source(current) or not (_only_picture(frame,expected) if staged else _empty(frame,writer)):
                raise ImageOutboxError("窗口已有草稿或对话已变化，保留草稿")
            source = frame.copy()
        finally:
            frame.fill(0)
        writer.verify()
        if not staged:
            _paste(writer,data)
        previews = 0
        writer.preview_count = 0
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline and previews < 2:
            sleep(.08)
            frame, current = writer.read(with_rows=not bound)
            try:
                if bound:
                    proven=same_source(current) and _only_picture(frame,expected,None if staged else source)
                elif staged:
                    proven=same_source(current) and _only_picture(frame,expected)
                else:
                    added = send.delta(rows, current)
                    shift=send.image_scroll(rows,current)
                    aligned=added is not None and not added
                    proven=(aligned or added is None) and _preview(
                        frame,expected,source,shift=shift,kind=target.kind,aligned=aligned)
                    if not proven and (added is None or not added):
                        proven=_retained_preview(frame,expected,source,rows,current,shift)
                if proven:
                    previews += 1
                    if bound and previews==2:
                        source.fill(0)
                        source=frame.copy()
                else:
                    previews = 0
                writer.preview_count = previews
            finally:
                frame.fill(0)
        if previews < 2:
            raise ImageOutboxError("图片预览未核实，保留草稿")
        previous=fields.echo_rows(target) if bound else []
        writer.verify()
        if not arm():
            raise ImageOutboxError("发送已撤销，保留草稿")
        armed = True
        tick = writer.input_tick
        writer.click(313, 880, tick)
        clicked = True
        matches = 0
        writer.echo_count = 0
        deadline = time.monotonic() + float(echo_timeout)
        extended=False
        native_id=None
        while time.monotonic() < deadline:
            sleep(.15)
            try:
                frame = writer.read_image_echo()
            except (StopIteration, OSError, EOFError, ValueError, RuntimeError, send.Hold):
                matches = writer.echo_count = 0
                native_id=None
                continue
            try:
                if matches and bound and not native_id:
                    verified=_visible_outgoing_image(frame,expected,writer)
                else:
                    verified=False
                    if previous:
                        photo=_appended_photo(previous,fields.echo_rows(target))
                        verified=bool(photo and (not native_id or photo["id"]==native_id)
                                      and _visible_outgoing_image(frame,expected,writer,photo))
                    if verified:
                        native_id=photo["id"]
                    elif native_id:
                        native_id=None
                    else:
                        verified=_echo(source,frame,expected,writer)
                matches = matches + 1 if verified else 0
                writer.echo_count = matches
                if matches >= 2:
                    if native_id:
                        writer.native_image_echo=True
                    return "CONFIRMED", "本机图片回显已确认"
                if bound and matches and not extended:
                    # A slow first WGC read must leave a full second read window.
                    deadline=max(deadline,time.monotonic()+float(echo_timeout))
                    extended=True
            finally:
                frame.fill(0)
        return "UNKNOWN", "图片回显未确认，不重发"
    except ImageOutboxError as exc:
        return ("UNKNOWN", "图片回显未确认，不重发") if armed or clicked else ("HELD", str(exc))
    except send.Hold as exc:
        return ("UNKNOWN", "图片回显未确认，不重发") if armed or clicked else ("HELD", str(exc))
    except Exception:
        return ("UNKNOWN", "图片回显未确认，不重发") if armed or clicked else ("HELD", "图片发送前核验中断，保留草稿")
    finally:
        if source is not None:
            source.fill(0)
        if expected is not None:
            expected.fill(0)
        with suppress(Exception):
            writer.close()
