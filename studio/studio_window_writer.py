"""Window-addressed input without global keystrokes, cursor moves or activation."""
from __future__ import annotations

from contextlib import closing
import ctypes
from ctypes import wintypes as wt
import threading
import time
from types import SimpleNamespace

import numpy as np
import win32api
import win32con as con
import win32gui as gui
import win32process

import studio_capture as capture
import studio_preview
import studio_send as send

_user = ctypes.WinDLL("user32", use_last_error=True)
_dispatch = _user.SendMessageTimeoutW
_dispatch.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t,
                      wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t)]
_dispatch.restype = ctypes.c_ssize_t
_popup = _user.GetLastActivePopup
_popup.argtypes = [wt.HWND]
_popup.restype = wt.HWND


class ThreadInfo(ctypes.Structure):
    _fields_ = [("size", wt.DWORD), ("flags", wt.DWORD), ("active", wt.HWND),
                ("focus", wt.HWND), ("capture", wt.HWND), ("menu", wt.HWND),
                ("move", wt.HWND), ("caret", wt.HWND), ("rect", wt.RECT)]


def window_ready(target,peer=None,*,direct_text=False):
    h = target.hwnd
    if not gui.IsWindow(h) or not gui.IsWindowEnabled(h) or _popup(h) != h:
        return False
    fg = gui.GetForegroundWindow()
    if not fg:
        return False
    same_app=fg!=h and win32process.GetWindowThreadProcessId(fg)[1]==target.pid
    if same_app:
        from studio_fields import empty_main
        if (not send.idle() or
                not gui.IsWindowEnabled(fg) or _popup(fg)!=fg or
                win32process.GetWindowThreadProcessId(fg)!=win32process.GetWindowThreadProcessId(h)):
            return False
        if peer is None:
            if gui.GetClassName(fg)!=capture.WEIXIN_CLASS or not empty_main(target,fg):
                return False
        elif peer.hwnd!=fg or peer.pid!=target.pid or not capture.verify(peer):
            return False
    elif fg != h and not direct_text:
        # The character path never asks Windows to activate a background
        # window. Keep the foreground lock interval for attachment dialogs.
        timeout=wt.UINT()
        idle_ms=(win32api.GetTickCount()-win32api.GetLastInputInfo()) % 2**32
        if (not _user.SystemParametersInfoW(0x2000,0,ctypes.byref(timeout),0)
                or idle_ms+15000>=timeout.value):
            return False
    tid, pid = win32process.GetWindowThreadProcessId(h)
    info = ThreadInfo()
    info.size = ctypes.sizeof(info)
    if pid != target.pid or not _user.GetGUIThreadInfo(tid, ctypes.byref(info)):
        return False
    if info.capture or info.menu or info.move or info.flags & 0x1e:
        return False
    if (fg==h or same_app) and (info.active!=fg or not info.focus or gui.GetAncestor(info.focus,2)!=fg):
        return False
    return True


def dispatch(hwnd, msg, wparam, lparam):
    value = ctypes.c_size_t()
    # SMTO_BLOCK | SMTO_ABORTIFHUNG | SMTO_ERRORONEXIT. A zero return is
    # indeterminate, never an instruction to issue a second input.
    if not _dispatch(hwnd, msg, wparam, lparam, 0x23, 700, ctypes.byref(value)):
        raise send.Hold("窗口输入未确认，保留草稿")


def snapshot(target, ocr, *, row_cache=None, with_rows=True, native_chat=False,source=None,
             rows_if=None,upper_out=None):
    """Use a post-request frame from this window, or start a fresh subscription."""
    def inspect(packet):
        try:
            if not capture.verify(target) or not packet.meta.get("valid"):
                raise send.Hold("窗口身份已变化")
            raw=np.frombuffer(packet.pixels,np.uint8).reshape(
                packet.meta["height"],packet.meta["width"],3)
            frame,rows=capture.inspect_frame(target,raw,ocr,client=False,
                                            with_rows=with_rows and rows_if is None,row_cache=row_cache,
                                            line_owner=source if row_cache is not None else None,
                                            upper_out=upper_out)
            if target.client_width==360:
                # Keep the native composer borders and original 96-DPI chat anchors.
                frame[769:775]=raw[-143:-137]
                frame[898:905]=raw[-14:-7]
                if native_chat:
                    offset=raw.shape[0]-912
                    start=max(80,80-offset)
                    frame[start:770]=raw[start+offset:770+offset]
            if rows_if is not None:
                try:
                    if rows_if(frame):
                        extra,rows=capture.inspect_frame(target,raw,ocr,client=False,with_rows=True)
                        extra.fill(0)
                except BaseException:
                    frame.fill(0)
                    raise
            return frame,rows
        finally:
            packet.clear()

    if source is not None:
        packet=source.read(target)
        if packet is not None:
            return inspect(packet)
    stop = threading.Event()
    timer = threading.Timer(4, stop.set)
    timer.daemon = True
    timer.start()
    try:
        with closing(capture.stream([target], stop)) as frames:
            actual, packet = next(frames)
            if actual!=target or not packet.meta.get("baseline"):
                packet.clear()
                raise send.Hold("窗口身份已变化")
            return inspect(packet)
    finally:
        timer.cancel()
        stop.set()


class WindowWriter(send.Desktop):
    """Use the verified Qt top-level window for text and a single button action."""
    background = True
    resume_prefix = 0
    resume_tick = None
    peer = None
    frame_source = peer_source = None

    def _snapshot(self,target,**options):
        source=self.frame_source if target==self.target else self.peer_source
        if source is not None:
            options["source"]=source
        return snapshot(target,self.ocr,**options)

    def __init__(self, target, valid, ocr):
        super().__init__(target, valid, ocr)
        self.foreground = None
        self.input_tick = None
        self.typed = False
        self.preview_count = 0
        self.click_count = 0
        self.echo_count = 0
        self.active_at_start = False
        self.wechat_active = False
        self.sent_units = 0
        self.unchanged = True
        self.input_pending = False
        self.can_wait = True
        self.text_mode = False
        self.full_copies = 0
        self.local_work = False

    def continuation(self, text):
        """Only unclicked, acknowledged input can be verified again on this ticket."""
        if not self.can_wait or self.input_pending or self.click_count:
            return None
        if getattr(self,"recheck_chars",0):
            if (self.input_tick is not None and win32api.GetLastInputInfo()==self.input_tick
                    and self.recheck_chars<=len(text)):
                return self.recheck_chars,self.input_tick
            return None
        if not self.sent_units and not self.resume_prefix:
            return 0, None
        tick = self.resume_tick if self.resume_prefix else self.input_tick
        if (self.target.kind != "dm" or tick is None or
                tick != self.input_tick or win32api.GetLastInputInfo() != tick):
            return None
        rest = text[self.resume_prefix:].encode("utf-16-le")
        try:
            typed = rest[:self.sent_units*2].decode("utf-16-le")
        except UnicodeDecodeError:
            return None
        return self.resume_prefix + len(typed), tick

    def focus(self, idle_switch=False):
        self.foreground = gui.GetForegroundWindow()
        self.active_at_start = self.foreground == self.h
        self.wechat_active = win32process.GetWindowThreadProcessId(self.foreground)[1] == self.target.pid
        self.input_tick = win32api.GetLastInputInfo()
        if self.active_at_start and not send.idle():
            raise send.Hold("检测到人工操作")
        self.verify()
        if self.peer is not None:
            if self.foreground!=self.peer.hwnd:
                raise send.Hold("前台变化，已中止输入")
            frame,_=self._snapshot(self.peer,with_rows=False)
            try:
                if not self.m.empty(frame):
                    raise send.Hold("保留另一窗口的草稿")
            finally:
                frame.fill(0)
            self.verify()

    def verify(self):
        if not self.valid() or not capture.verify(self.target):
            raise send.Hold("窗口或授权已变化")
        if gui.GetForegroundWindow() != self.foreground:
            self.unchanged = False
            raise send.Hold("前台变化，已中止输入")
        if not window_ready(self.target,self.peer,direct_text=getattr(self,"direct_text",False)):
            raise send.Hold("等待窗口恢复空闲")
        if (self.wechat_active or self.resume_prefix) and win32api.GetLastInputInfo() != self.input_tick:
            raise send.Hold("检测到人工操作")
        if any(win32api.GetAsyncKeyState(k) & 0x8000 for k in (1,2,13,16,17,18,27,91,92)):
            raise send.Hold("检测到人工操作")
        return True

    def read(self, *, check=True, with_rows=True):
        self.verify()
        options={"native_chat":True} if (
            self.target.kind=="dm" or getattr(self,"image_mode",False)
            or getattr(self,"text_mode",False)
        ) else {}
        frame, rows = self._snapshot(self.target,row_cache=self.row_cache,with_rows=with_rows,**options)
        try:
            self.verify()
            return frame, rows
        except BaseException:
            frame.fill(0)
            raise

    def read_image_echo(self):
        """After the click, an unrelated foreground change allows observation only."""
        if not self.valid() or self.click_count!=1 or not capture.verify(self.target):
            raise send.Hold("图片回显窗口已变化")
        frame,_=self._snapshot(self.target,with_rows=False,native_chat=True)
        try:
            self.unchanged &= gui.GetForegroundWindow()==self.foreground
            if not self.valid() or not capture.verify(self.target):
                raise send.Hold("图片回显窗口已变化")
            return frame
        except BaseException:
            frame.fill(0)
            raise

    def _preview(self, frame, draft):
        if self.m.empty(frame) or frame[873:888,300:336,1].max() < 192:
            return False
        return bool(studio_preview.exact_single_line(frame, draft.text, self.ocr)
                    or self.m.normalized_preview(frame, draft, self.ocr)
                    or studio_preview.strict_preview(frame, draft.text, self.ocr))

    def stage(self, before, text):
        from studio_text_outbox import needs_full_check, stage as text_stage
        self.text_mode = False
        self.full_copies = 0
        if not isinstance(text,str) or not text.strip() or any(ord(c)<32 and c not in "\r\n\t" for c in text):
            self.can_wait=False
            raise send.Hold("当前内容不能安全输入")
        journaled=getattr(self,"remember_text",None)
        if self.resume_prefix and journaled:
            if not 0<self.resume_prefix<=len(text) or self.resume_tick!=self.input_tick:
                self.can_wait=False
                raise send.Hold("草稿来源已变化，保留草稿")
            self.resume_owned=text[:self.resume_prefix]
        if journaled or (not self.resume_prefix and (getattr(self,"resume_owned","")
                or needs_full_check(text) or self.target.kind=="group"
                or getattr(self,"resume_document",False) or getattr(self,"collect",None))):
            if self.frame_source is not None:
                from studio_text_echo import native_source
                self.native_before=native_source(self.target,before,text)
            return text_stage(self,before,text)
        if self.resume_prefix:
            if (self.target.kind!="dm" or not 0 < self.resume_prefix <= len(text)
                    or self.resume_tick != self.input_tick):
                raise send.Hold("草稿来源已变化，保留草稿")
            for _ in range(2):
                f,current=self.read()
                try:
                    if (not send.exact_source(before,current,getattr(self,"request_row",None))
                            or (np.ptp(f[780:861,18:342],axis=2)>=60).any()):
                        self.can_wait = False
                        raise send.Hold("原草稿与本次消息不一致，保留草稿")
                    if self.resume_prefix == len(text):
                        matches = self._preview(f, SimpleNamespace(kind="text",text=text))
                    else:
                        matches = studio_preview.exact_single_line(f,text[:self.resume_prefix],self.ocr)
                    if not matches:
                        raise send.Hold("原草稿与本次消息不一致，保留草稿")
                finally:
                    f.fill(0)
        else:
            for _ in range(2):
                self.source(before, empty=True)
        units = self.m.unicode_input_units(text)[len(text[:self.resume_prefix].encode("utf-16-le"))//2:]
        self.verify()
        self.typed = True
        self.sent_units = 0
        for unit in units:
            self.verify()
            self.input_pending = True
            dispatch(self.h, con.WM_CHAR, unit, 1)
            self.sent_units += 1
            self.input_pending = False
        draft = SimpleNamespace(kind="text", text=text)
        end = time.monotonic()+5
        empty_count = 0
        while time.monotonic() < end:
            time.sleep(.08)
            f, current = self.read()
            try:
                if not send.exact_source(before, current, getattr(self,"request_row",None)):
                    raise send.Hold("对话已变化，保留草稿")
                empty_count += int(self.m.empty(f))
                self.preview_count = self.preview_count+1 if self._preview(f, draft) else 0
                if self.preview_count == 2:
                    self.verify()
                    if self.target.kind == "dm":
                        self.echo_frame = f.copy()
                        self.echo_frame[:80].fill(0)
                        self.echo_frame[770:].fill(0)
                    return self.input_tick
                if empty_count >= 2:
                    self.can_wait = False
                    raise send.Hold("窗口未接收文字，未发送")
            finally:
                f.fill(0)
        raise send.Hold("双帧预览失败，保留草稿")

    def click(self, x, y, tick):
        if (self.text_mode and self.full_copies!=2) or (x,y) != (313,880) or self.click_count or self.preview_count != 2 or tick != self.input_tick:
            raise send.Hold("草稿或发送票据失效")
        self.verify()
        px, py = capture.action_point(self.target, x, y)
        pos = (py << 16) | px
        self.click_count += 1
        dispatch(self.h, con.WM_LBUTTONDOWN, con.MK_LBUTTON, pos)
        # Release is always directed at the same original window, never at
        # the desktop or whatever window is under the cursor.
        if capture.verify(self.target):
            dispatch(self.h, con.WM_LBUTTONUP, 0, pos)

    def confirm(self, before, text):
        from studio_text_outbox import needs_full_check
        if getattr(self,"native_before",()) and getattr(self,"editor_source",None) in ("directed","native"):
            from studio_text_echo import native_confirm
            if native_confirm(self,before,text):
                return True
        if getattr(self, "text_mode", False) and needs_full_check(text):
            import studio_text_echo
            return bool(studio_text_echo.confirm(self, before, text))
        self.clear_rows()
        end = time.monotonic()+9
        group=self.target.kind=="group"
        def check_alignment(frame):
            nonlocal status
            status=studio_preview.strict_group_echo_status(self.echo_frame,frame,text,self.ocr,
                                                          semantic_status=self.m.group_module.semantic_echo_status)
            return status=="ALIGNMENT"
        while self.valid() and time.monotonic() < end:
            time.sleep(.065 if self.frame_source else .15)
            status=None
            try:
                options={"rows_if":check_alignment} if group else {}
                f, current = self._snapshot(self.target,with_rows=True,native_chat=not group or self.text_mode,**options)
            except (StopIteration, OSError, EOFError, ValueError, RuntimeError, send.Hold):
                self.echo_count = 0
                if not capture.verify(self.target):
                    return False
                continue
            try:
                self.unchanged &= gui.GetForegroundWindow() == self.foreground
                if group:
                    if status is None:
                        check_alignment(f)
                    match=(status=="MATCH" or (status=="ALIGNMENT" and
                           send.group_echo_alignment(f,before,current,text,self.ocr)))
                else:
                    height=self.target.client_height+1
                    if capture.dpi_scale(self.target.client_width)==1:
                        height=round(height*1.25)
                    match = send.private_echo(self.echo_frame, f, before, current, text, self.ocr,physical_height=height)
                self.echo_count = self.echo_count+1 if match else 0
                if self.echo_count == 2:
                    if group:
                        from studio_text_echo import remember_posted_item
                        remember_posted_item(self,f,text)
                    return True
            finally:
                f.fill(0)
        return False
