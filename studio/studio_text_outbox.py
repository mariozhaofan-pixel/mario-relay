"""Exact-once Unicode text staging for the verified Studio editor."""
from __future__ import annotations

import time

import studio_send as send
import studio_fields as fields
import win32api
from studio_image_outbox import _directed_key, _owned_hwnd


_LONG_TEXT_CHARS = 48
_TEXT_CONTROLS = frozenset("\r\n\t")


class TextOutboxError(send.Hold):
    """A text edit stopped before the send ticket was armed."""


def _normalized(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\u2028","\n").replace("\u2029","\n")


def needs_native_editor(text: str) -> bool:
    """Qt 5 drops surrogate halves when they arrive as separate WM_CHAR messages."""
    return any(ord(char)>0xFFFF for char in text)


def needs_full_check(text: str) -> bool:
    """Long, multiline or supplementary text uses the full-text echo reader."""
    if not isinstance(text, str) or not text:
        return False
    return ("\n" in _normalized(text) or "\t" in text or len(text) > _LONG_TEXT_CHARS
            or needs_native_editor(text))


def _validate(text):
    if (not isinstance(text, str) or not text.strip()
            or any(ord(char) < 32 and char not in _TEXT_CONTROLS for char in text)):
        raise TextOutboxError("当前文字不能安全输入")
    return _normalized(text)


def _local_source_match(before,current,request=None):
    matched = (len(before)>=2 and send.anchors(before)==send.anchors(current)
               and all(abs(a[2]-b[2])<=8 for a,b in zip(before,current)))
    if not matched or request is None:
        return matched
    return (send.request_visible(before,request)
            and send.request_visible(current,request))


def _editor_click(writer, tick):
    """Select the editor through the verified top-level queue only."""
    from studio_capture import action_point
    from studio_window_writer import dispatch
    import win32con

    writer.verify()
    x, y = action_point(writer.target, 90, 822)
    position = (y << 16) | x
    dispatch(writer.h, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, position)
    if not _owned_hwnd(writer.target, writer):
        raise TextOutboxError("编辑器窗口已变化，保留草稿")
    dispatch(writer.h, win32con.WM_LBUTTONUP, 0, position)
    if writer.wechat_active and win32api.GetLastInputInfo() != tick:
        raise TextOutboxError("输入票据已变化，保留草稿")


def _native_group_source(writer,before,current,request):
    """Verify the named question and its stable native neighbours after older rows repaint."""
    key=getattr(writer,"request_native_id",None)
    ids=getattr(writer,"source_ids",{})
    if not key or not request or not request[3] or writer.target.kind!="group":
        return False
    i=send._request_index(before,request,queued=True)
    j=send._request_index(current,request,queued=True)
    if i is None or j is None or len(before)-i!=len(current)-j or ids.get(before[i][2])!=key:
        return False
    start=next((n for n in range(i-1,-1,-1) if ids.get(before[n][2]) and before[n][1]!="\ufffc"),i)
    old=before[start:]
    new=current[-len(old):]
    if (send.anchors(old)!=send.anchors(new)
            or any(abs(a[2]-b[2])>8 for a,b in zip(old,new))):
        return False
    text=[(ids.get(a[2]),b) for a,b in zip(old,new) if a[1]!="\ufffc"]
    if len(text)<2 or not all(k for k,_ in text) or len({k for k,_ in text})!=len(text):
        return False
    items=fields.read(writer.target)
    if len(items)<len(text) or len({it.get("id") for it in items})!=len(items):
        return False
    from studio_capture import dpi_scale
    ratio=1.25/dpi_scale(writer.target.client_width)
    for (ident,row),item in zip(text,items[-len(text):]):
        offset=39 if row[0]=="left" else 18
        if (item.get("file") or item.get("id")!=ident or item.get("text")!=row[1]
                or abs(item["y"]*ratio+(offset-80)*1.25-row[2])>12):
            return False
    return True


def _check_editor(writer,before,staged):
    frame,current=writer.read(with_rows=True)
    try:
        match=_local_source_match if writer.local_work else send.exact_source
        request=getattr(writer,"request_row",None)
        if not match(before,current,request):
            if writer.local_work or not _native_group_source(writer,before,current,request):
                raise TextOutboxError("对话已变化")
            writer.native_reanchored=True
        if staged:
            if writer.m.empty(frame) or frame[873:888,300:336,1].max()<192:
                raise TextOutboxError("原稿已不在编辑区，未重新输入")
        elif not writer.m.empty(frame):
            raise TextOutboxError("保留现有草稿")
        if writer.echo_frame is not None:
            writer.echo_frame.fill(0)
        writer.echo_frame=frame.copy()
    finally:
        frame.fill(0)


def _retained(writer,frame,before=None):
    from relay_view import editor_top,unchanged
    from studio_image_outbox import _same_scroll
    if writer.m.empty(frame) or frame[873:888,300:336,1].max()<192:
        return False
    source=writer.echo_frame
    top=editor_top(frame)
    shift=editor_top(source)-top
    bottom=min(767,top-3)
    if unchanged(source[84:bottom,13:345],frame[84:bottom,13:345]):
        return True
    if shift>=0 and _same_scroll(source,frame,top,shift,writer.target.kind):
        return True
    request=getattr(writer,"request_row",None)
    if not request and not before:
        return False
    # Replies can arrive while the file or text is in the editor. Re-anchor
    # to the same named question in the same window before verifying the draft.
    fresh,rows=writer.read(with_rows=True)
    try:
        if request:
            same=send.queued_visible(rows,request)
        else:
            same=(_local_source_match if writer.local_work else send.exact_source)(before,rows)
        if (not same or writer.m.empty(fresh)
                or fresh[873:888,300:336,1].max()<192):
            return False
        source.fill(0)
        writer.echo_frame=fresh.copy()
        return True
    finally:
        fresh.fill(0)


def _guard(writer, target, tick):
    try:
        if writer.verify() is False:
            return False
    except Exception:
        return False
    if writer.wechat_active and win32api.GetLastInputInfo() != tick:
        return False
    if not _owned_hwnd(target, writer):
        return False
    return True


def _remember(writer,value):
    writer.owned_text=value
    remember=getattr(writer,"remember_text",None)
    if remember:
        writer.persisted_text=remember(value)


def _accept_native(writer,before,original,value,tick):
    """Journal only the exact value accepted by the two native editor fields."""
    target=writer.target
    for pause in (0,.05,.10):
        if pause:
            time.sleep(pause)
        current=fields.editor(target)
        if current is not None and _normalized(current)==value:
            _remember(writer,value)
            return
        if current not in (None,original):
            writer.can_wait=False
            raise TextOutboxError("输入框内容与本轮文字不同，保留草稿")
    if (not original and current=="" and not writer.input_pending and not writer.click_count
            and _guard(writer,target,tick)):
        _check_editor(writer,before,False)
        if fields.editor(target)=="" and _guard(writer,target,tick):
            writer.empty_write=True
            writer.sent_units=0
            writer.typed=False
            writer.can_wait=getattr(writer,"empty_writes",0)<2
            raise TextOutboxError("微信未接收文字，输入框仍为空")
    writer.can_wait=False
    raise TextOutboxError("原生输入状态未确认，保留草稿")


def _background_write(writer,original,value,tick):
    """Weixin's ValuePattern.SetValue may activate an otherwise hidden editor."""
    target=writer.target
    def guard():
        return _guard(writer,target,tick)
    if not guard() or fields.editor(target)!=original:
        raise TextOutboxError("输入前草稿已变化，未覆盖")
    # A viewer or a chat-history selection can leave Qt routing text away
    # from the composer. Re-select only this verified, still empty editor.
    misses=getattr(writer,"empty_writes",0)
    if not original and (misses or (getattr(writer,"after_viewer",False) and writer.peer is None)):
        if writer.peer is not None and fields.editor(writer.peer)!="":
            writer.can_wait=True
            raise TextOutboxError("保留另一窗口的草稿")
        try:
            _editor_click(writer,tick)
        except send.Hold:
            writer.can_wait=True
            raise
        if not guard():
            writer.can_wait=True
            raise TextOutboxError("输入框定位后窗口已变化，等待重试")
        if fields.editor(target)!="":
            writer.can_wait=False
            raise TextOutboxError("输入框定位后出现草稿，保留草稿")
    prefix=_normalized(original)
    if not value.startswith(prefix):
        raise TextOutboxError("原稿与本轮内容不一致，保留草稿")
    _type_suffix(writer,value,prefix,tick)
    writer.editor_source="directed"


def _type_suffix(writer,value,prefix,tick):
    """Send only the missing characters to this editor. Never send an Enter key."""
    from studio_window_writer import dispatch
    import win32con
    suffix=value[len(prefix):]
    if needs_native_editor(suffix):
        writer.waiting_native=True
        writer.can_wait=not prefix and not writer.sent_units
        raise TextOutboxError("特殊字符等待原生输入")
    # Qt drops a literal LF on the Windows character path. A paragraph
    # separator inserts a line without invoking the client's send shortcut.
    units=writer.m.unicode_input_units(suffix.replace("\n","\u2029"))
    initial=writer.sent_units
    try:
        for unit in units:
            if not _guard(writer,writer.target,tick):
                raise TextOutboxError("输入时窗口已变化，保留草稿")
            writer.input_pending=True
            dispatch(writer.h,win32con.WM_CHAR,unit,1)
            writer.input_pending=False
            writer.sent_units+=1
    except send.Hold:
        if not writer.input_pending:
            count=writer.sent_units-initial
            part=suffix.encode("utf-16-le")[:count*2].decode("utf-16-le","ignore")
            sent=prefix+part
            current=fields.editor(writer.target)
            if sent and current is not None and _normalized(current)==sent:
                _remember(writer,sent)
            elif current is None or (not sent and current==""):
                # No journal claim without a read. Re-check this exact prefix
                # on the same ticket before a single further character.
                writer.recheck_chars=len(sent)
                writer.can_wait=True
        raise


def remove_recorded_text(target,value,valid):
    """Retire a cancelled draft only on a full match. None means try when idle."""
    import win32gui
    if not valid() or not send.idle():
        return None
    tick=win32api.GetLastInputInfo()
    fg=win32gui.GetForegroundWindow()
    def guard():
        return valid() and tick==win32api.GetLastInputInfo() and fg==win32gui.GetForegroundWindow()
    current=fields.editor(target)
    if current is None or not guard():
        return None
    if not value or _normalized(current)!=value:
        return False
    if fields.editor(target)!=current or not guard():
        return None
    if fg==target.hwnd:
        if not fields.replace_editor(target,current,""):
            return None
    else:
        _directed_key(target.hwnd,target.pid,guard,"A",TextOutboxError)
        if not guard() or fields.editor(target)!=current:
            return None
        _directed_key(target.hwnd,target.pid,guard,"DELETE",TextOutboxError,ctrl=False)
    return True if fields.editor(target)=="" else None


def _native_stage(writer,before,value,tick):
    """Require two fresh full reads and source frames before arming."""
    t=writer.target
    original=fields.editor(t)
    resumed=getattr(writer,"resume_owned","")
    background=getattr(writer,"active_at_start",True) is False
    if resumed:
        writer.can_wait=False
        if original is None:
            return False
        if _normalized(original)!=resumed or not value.startswith(resumed):
            writer.persisted_text=False
            writer.owned_text=""
            raise TextOutboxError("未发原稿已变化，未重写")
        _check_editor(writer,before,True)
        writer.editor_source="native"
        if getattr(writer,"resume_prefix",0):
            _remember(writer,resumed)
        if resumed!=value:
            writer.final_text=value
            if not _guard(writer,t,tick):
                raise TextOutboxError("正在复核原草稿")
            if background:
                _background_write(writer,original,value,tick)
            elif not fields.replace_editor(t,original,value):
                raise TextOutboxError("追加前原稿已变化，保留草稿")
            _accept_native(writer,before,original,value,tick)
            writer.sent_units=len(value[len(resumed):].encode("utf-16-le"))//2
            writer.typed=True
        writer.recovered_text=True
    elif original is None:
        return False
    elif original:
        raise TextOutboxError("保留现有草稿")
    else:
        _check_editor(writer,before,False)
        if not _guard(writer,t,tick):
            raise TextOutboxError("输入时窗口已变化")
        writer.can_wait=False
        writer.verified_empty=True
        if background:
            _background_write(writer,"",value,tick)
        elif fields.replace_editor(t,"",value):
            writer.editor_source="native"
        elif fields.editor(t)=="":
            writer.can_wait=True
            return False
        else:
            raise TextOutboxError("原生输入状态未确认，保留草稿")
        _accept_native(writer,before,"",value,tick)
        writer.typed=True
        writer.sent_units=len(value.encode("utf-16-le"))//2
    for index in range(2):
        end=time.monotonic()+5
        while writer.full_copies<2:
            if time.monotonic()>=end:
                raise TextOutboxError("文字预览来源未确认，保留草稿")
            if not getattr(writer,"frame_source",None):
                time.sleep(.08)
            frame,_=writer.read(with_rows=False)
            try:
                if not _retained(writer,frame,before):
                    continue
            finally:
                frame.fill(0)
            current=fields.editor(t)
            if current is None or _normalized(current)!=value:
                raise TextOutboxError("全文逐字核验失败，保留草稿")
            writer.full_copies+=1
            writer.preview_count+=1
        if not _guard(writer,t,tick):
            raise TextOutboxError("输入时窗口已变化，保留草稿")
        collect=getattr(writer,"collect",None)
        suffix=collect(value) if collect and not index else ""
        if not suffix:
            return True
        combined=_validate(value+suffix)
        writer.final_text=combined
        if background:
            _background_write(writer,current,combined,tick)
        elif not fields.replace_editor(t,current,combined):
            raise TextOutboxError("追加前原稿已变化，保留草稿")
        value=combined
        _accept_native(writer,before,current,value,tick)
        writer.sent_units=len(value.encode("utf-16-le"))//2
        writer.full_copies=writer.preview_count=0


def release_own_text(writer):
    """A failed, unarmed write can relinquish only the exact text it just staged."""
    value=getattr(writer,"owned_text","")
    if (not value or writer.click_count or writer.input_pending
            or writer.input_tick!=win32api.GetLastInputInfo()
            or not _guard(writer,writer.target,writer.input_tick)):
        return False
    current=fields.editor(writer.target)
    if current is None or _normalized(current)!=value or not _guard(writer,writer.target,writer.input_tick):
        return False
    if not fields.replace_editor(writer.target,current,"") or fields.editor(writer.target)!="":
        return False
    writer.owned_text=""
    writer.released_text=True
    return True


def _visual_proof(writer,before,value,tick,*,fresh=False):
    """Read the complete editor on two fresh frames when Qt exposes no text range."""
    from types import SimpleNamespace
    draft=SimpleNamespace(kind="text",text=value)
    writer.preview_count=writer.full_copies=0
    start=time.monotonic()
    end=start+5
    empty_count=0
    while time.monotonic()<end:
        if not _guard(writer,writer.target,tick):
            raise TextOutboxError("输入时窗口已变化，保留草稿")
        frame,_=writer.read(with_rows=False)
        try:
            same=_retained(writer,frame,before) and writer._preview(frame,draft)
            if fresh:
                if not same and writer.m.empty(frame) and frame[873:888,300:336,1].max()<192:
                    empty_count+=1
                else:
                    fresh=False
        finally:
            frame.fill(0)
        if (fresh and empty_count>=2 and time.monotonic()-start>=.20
                and not writer.input_pending and not writer.click_count):
            _check_editor(writer,before,False)
            if fields.editor(writer.target) not in (None,"") or not _guard(writer,writer.target,tick):
                raise TextOutboxError("输入状态已变化，保留草稿")
            writer.empty_write=True
            writer.sent_units=0
            writer.typed=False
            writer.can_wait=getattr(writer,"empty_writes",0)<2
            raise TextOutboxError("微信未接收文字，输入框仍为空")
        if same:
            writer.preview_count+=1
            if writer.preview_count==2:
                current=fields.editor(writer.target)
                if current is not None and _normalized(current)!=value:
                    raise TextOutboxError("全文逐字核验失败，保留草稿")
                if not _guard(writer,writer.target,tick):
                    raise TextOutboxError("输入时窗口已变化，保留草稿")
                writer.full_copies=2
                return
        else:
            writer.preview_count=0
        if not getattr(writer,"frame_source",None):
            time.sleep(.06)
    raise TextOutboxError("双帧全文核验未通过，保留草稿")


def _visual_stage(writer,before,value,tick,*,staged):
    """Use addressed characters and the same double preview as the window writer."""
    prefix=getattr(writer,"resume_owned","")
    if staged or prefix:
        expected=prefix or value
        if not value.startswith(expected):
            raise TextOutboxError("原稿与本轮内容不一致，保留草稿")
        _check_editor(writer,before,True)
        _visual_proof(writer,before,expected,tick)
        if getattr(writer,"resume_prefix",0):
            _remember(writer,expected)
        if value==expected:
            writer.editor_source="visual"
            writer.recovered_text=True
            return
    else:
        if writer.peer is None and (getattr(writer,"after_viewer",False) or getattr(writer,"empty_writes",0)):
            _editor_click(writer,tick)
        _check_editor(writer,before,False)
        if fields.editor(writer.target) not in (None,""):
            raise TextOutboxError("保留现有草稿")
        writer.verified_empty=True
    writer.editor_source="visual"
    writer.can_wait=False
    _type_suffix(writer,value,prefix,tick)
    writer.typed=True
    _visual_proof(writer,before,value,tick,fresh=not prefix)
    if prefix:
        writer.recovered_text=True
    _remember(writer,value)
    collect=getattr(writer,"collect",None)
    suffix=collect(value) if collect else ""
    if suffix:
        combined=_validate(value+suffix)
        writer.final_text=combined
        _type_suffix(writer,combined,value,tick)
        _visual_proof(writer,before,combined,tick)
        _remember(writer,combined)


def stage(writer,before,text,*,appended=False):
    """Keep text off the clipboard. Prove both the source and the complete draft."""
    value=_validate(text)
    writer.text_mode=True
    staged=appended or getattr(writer,"resume_document",False)
    tick=writer.input_tick
    if not _guard(writer,writer.target,tick) or not send.idle(background=not writer.wechat_active):
        raise TextOutboxError("检测到人工操作")
    if staged:
        writer.can_wait=False
    resume=getattr(writer,"resume_owned","")
    if not resume:
        _check_editor(writer,before,staged)
    if not staged and _native_stage(writer,before,value,tick):
        return tick
    _visual_stage(writer,before,value,tick,staged=staged)
    return tick
