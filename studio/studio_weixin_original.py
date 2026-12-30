"""Get one chat photo through Weixin's own viewer and RWTemp file export."""
from __future__ import annotations
from studio_profile import WEIXIN_FILES

from io import BytesIO
from pathlib import Path
import time

import cv2
import numpy as np
from PIL import Image
import win32api
import win32clipboard
import win32con
import win32gui
import win32process

import studio_capture as capture
import studio_fields as fields
from studio_image_clipboard import WinClipboardBackend, ClipboardLeaseError
from studio_image_outbox import _directed_key
from studio_reference_files import match_rwtemp
from studio_visual_inbox import scan_media
from studio_window_writer import dispatch, snapshot


def locate_photo(frame, target, thumb, photos, *, upper=None, shift=0):
    """Match the incoming visual event and the native image row in the same viewport."""
    sample=cv2.imdecode(np.frombuffer(thumb,np.uint8),cv2.IMREAD_COLOR)
    if sample is None:
        return None
    positions=[]
    candidates=[]
    try:
        _,candidates=scan_media(frame,target.kind,upper=upper,shift=shift,target=target,photos=photos)
        scale=capture.dpi_scale(target.client_width)
        def client_y(y):
            return target.client_height-round((911-y)*scale)
        for candidate in candidates:
            x,y,w,h=candidate.box
            if not np.array_equal(sample,candidate.crop):
                continue
            point=(round((x+w//2)*target.client_width/360)-1,client_y(y+h//2))
            top,bottom=client_y(y),client_y(y+h-1)
            if (round(80*scale)<=top<bottom<target.client_height and
                    sum(row["y"]<=top and bottom<row["y"]+row["h"] for row in photos)==1):
                positions.append(point)
        return positions[0] if len(positions)==1 else None
    finally:
        sample.fill(0)
        for candidate in candidates:
            candidate.crop.fill(0)


def exported_original(bound, path, thumb, *, quoted=False):
    """The viewer may reuse an earlier file. Its CF_HDROP path identifies this export."""
    from studio_weixin_folders import _BUCKET
    path=Path(path)
    month=path.parent
    if _BUCKET.fullmatch(month.name.lower()):
        month=month.parent
    if bound is None:
        # A newly selected group has no image receipt to identify its bucket.
        # Only the single path exported by its verified viewer is eligible.
        profile=month.parent.parent.parent
        if profile.parent!=WEIXIN_FILES:
            return None
    else:
        profile=bound.profile
    base=profile/"temp"/"RWTemp"
    if month.parent!=base or path.suffix.lower() not in (".jpg",".jpeg",".png",".webp",".bmp"):
        return None
    try:
        stat=path.stat()
        if quoted:
            from studio_quoted_photo import matches
            from studio_reference_files import _read
            data=_read(path)
            if not data or not matches(data,thumb):
                return None
        else:
            data=match_rwtemp(((path,stat.st_mtime_ns,stat.st_size),),thumb)
        if data:
            with Image.open(BytesIO(data)) as image,Image.open(BytesIO(thumb)) as small:
                if max(image.size)>max(small.size):
                    return data
    except (OSError,ValueError):
        return None


def _rwtemp_original(bound, thumb, since, *, quoted=False):
    """Match a recent viewer export from the bound profile without clipboard."""
    if bound is None or not hasattr(bound, "rwtemp_files"):
        return None
    try:
        files=bound.rwtemp_files(max(0.0, float(since)), time.time()+1.0)
    except (OSError,TypeError,ValueError,AttributeError):
        return None
    if not files:
        return None
    if not quoted:
        return match_rwtemp(files,thumb)
    found=None
    for path,stamp,size in files:
        data=exported_original(bound,path,thumb,quoted=True)
        if not data:
            continue
        if found is not None and found!=data:
            return None
        found=data
    return found


def _recent_rwtemp_original(bound, thumb, since, valid, *, quoted=False):
    """Check the local export immediately and after two short writer delays."""
    for delay in (0.0,0.12,0.28):
        if delay:
            time.sleep(delay)
        if not valid():
            return None
        data=_rwtemp_original(bound,thumb,since,quoted=quoted)
        if data:
            return data
    return None


def _clipboard_failure_label(error):
    """Describe only the clipboard outcome that the lease can prove."""
    reason=str(getattr(error,"args",("",))[0] or "")
    if reason=="clipboard_restore_failed":
        return "微信剪贴板恢复失败，图片未采用"
    if reason in {"clipboard_busy","clipboard_snapshot_failed","clipboard_owner_unavailable"}:
        return "微信剪贴板不可用，未读取图片"
    if reason in {"clipboard_changed","clipboard_changed_not_owned","clipboard_not_owned"}:
        return "微信剪贴板内容发生变化，图片未采用"
    return "微信剪贴板读取失败，图片未采用"


def _windows(thread):
    handles=set()
    def collect(hwnd,_):
        if win32gui.IsWindowVisible(hwnd):
            handles.add(hwnd)
        return True
    win32gui.EnumThreadWindows(thread,collect,None)
    return handles


def _viewer(target,handle,*,download=False):
    op="download" if download else "inspect"
    reply=fields._query(target,f"photo-viewer {handle} {op}".encode("ascii"))
    if isinstance(reply,dict) and reply.get("viewer"):
        return reply["original"]


def _copy_file(target,handle,guard):
    """A private clipboard lease spans only the viewer's directed Copy action."""
    backend=WinClipboardBackend()
    prior=None
    owned=None
    try:
        prior=backend.snapshot()
        if not guard() or backend.sequence()!=prior.sequence:
            return None
        _directed_key(handle,target.pid,guard,"C")
        for _ in range(45):
            time.sleep(.05)
            if backend.sequence()==prior.sequence:
                if not guard():
                    return None
                continue
            if backend.owner_pid()!=target.pid:
                return None
            owned=backend.sequence()
            if not guard():
                return None
            backend._open()
            try:
                if backend.sequence()!=owned or backend.owner_pid()!=target.pid:
                    return None
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_HDROP):
                    paths=win32clipboard.GetClipboardData(win32con.CF_HDROP)
                    if backend.owner_pid()==target.pid:
                        owned=backend.sequence()
                        if len(paths)==1:
                            return Path(paths[0])
            finally:
                backend._close()
        return None
    finally:
        try:
            if owned is not None and backend.owner_pid()==target.pid and backend.sequence()==owned:
                if not backend.restore(prior,owned):
                    raise ClipboardLeaseError("clipboard_restore_failed")
        finally:
            if prior is not None:
                prior.clear(backend)
            backend.close()


def read_original(target, bound, thumb, ocr, active, report=lambda _label: None, *, source=None):
    """Open only a verified photo. Leave other viewers, chats and the foreground alone."""
    if not active() or not capture.verify(target) or not capture.has_binding(target):
        return None
    report("核对原生图片位置")
    upper=[]
    frame=None
    try:
        frame,_=snapshot(target,ocr,with_rows=False,source=source,upper_out=upper)
        view,shift=upper[0] if upper else (None,0)
        point=locate_photo(frame,target,thumb,fields.photos(target),upper=view,shift=shift)
    finally:
        if frame is not None:
            frame.fill(0)
        for view,_ in upper:
            view.fill(0)
    if not point:
        report("没有匹配当前图片的微信原生位置")
        return None
    if not active():
        return None
    return export_at(target,bound,thumb,point,active,report)


def export_at(target,bound,thumb,point,active,report=lambda _label:None,*,quoted=False):
    """Copy the verified photo at a client point using a newly created viewer."""
    if not active() or not capture.verify(target) or not capture.has_binding(target):
        return None
    identity=win32process.GetWindowThreadProcessId(target.hwnd)
    thread,pid=identity
    foreground=win32gui.GetForegroundWindow()
    tick=win32api.GetLastInputInfo()
    before=_windows(thread)
    viewer=None
    export_started=time.time()
    def same_input():
        return pid==target.pid and win32api.GetLastInputInfo()==tick and capture.verify(target)
    def unchanged():
        return same_input() and win32gui.GetForegroundWindow() in (foreground,viewer)
    def valid():
        return (active() and unchanged() and win32gui.IsWindowVisible(viewer)
                and win32process.GetWindowThreadProcessId(viewer)==identity)
    try:
        report("等待微信图片查看器")
        pos=(point[1]<<16)|point[0]
        for down in (win32con.WM_LBUTTONDOWN,win32con.WM_LBUTTONDBLCLK):
            if not unchanged() or not active():
                return None
            dispatch(target.hwnd,down,win32con.MK_LBUTTON,pos)
            dispatch(target.hwnd,win32con.WM_LBUTTONUP,0,pos)
        deadline=time.monotonic()+3
        while time.monotonic()<deadline and same_input():
            new=_windows(thread)-before
            for hwnd in new:
                if win32gui.GetClassName(hwnd)!=capture.WEIXIN_CLASS:
                    continue
                available=_viewer(target,hwnd)
                if available is not None:
                    viewer=hwnd
                    break
            if viewer is not None:
                break
            time.sleep(.08)
        if viewer is None or not valid():
            report("微信查看器未就绪")
            return None
        report("核对微信原图下载状态")
        time.sleep(.32)
        if not valid():
            return None
        available=_viewer(target,viewer)
        if available==1 and valid():
            export_started=time.time()
            _viewer(target,viewer,download=True)
            deadline=time.monotonic()+10
            while valid() and time.monotonic()<deadline:
                time.sleep(.25)
                available=_viewer(target,viewer)
                if not available:
                    break
        if available!=0 or not valid():
            report("微信原图下载未完成")
            return None
        report("核对 RWTemp 原图与当前图片")
        direct=_recent_rwtemp_original(
            bound,thumb,export_started-5,valid,quoted=quoted
        )
        if direct:
            return direct
        if not valid():
            return None
        report("读取查看器复制的文件")
        try:
            path=_copy_file(target,viewer,valid)
        except ClipboardLeaseError as exc:
            report(_clipboard_failure_label(exc))
            return None
        if not path or not active():
            report("微信查看器没有返回文件")
            return None
        data=exported_original(bound,path,thumb,quoted=quoted)
        if not data:
            report("导出文件与当前图片未能匹配")
        return data
    finally:
        if (viewer is not None and win32gui.IsWindowVisible(viewer)
                and (win32gui.GetForegroundWindow()!=viewer or win32api.GetLastInputInfo()==tick)
                and win32process.GetWindowThreadProcessId(viewer)==identity
                and _viewer(target,viewer) is not None):
            win32gui.PostMessage(viewer,win32con.WM_CLOSE,0,0)
