"""Weixin detached-window discovery, exact selected bindings and in-memory OCR."""
from __future__ import annotations

from dataclasses import dataclass,field,replace
import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import secrets
import re
import sys
import time
from typing import Iterable, Iterator
import threading
import win32gui
import win32process

from studio_profile import OWNER_TITLE, GROUP_TITLE, GROUP_AUDIENCES, WEIXIN_EXE

WEIXIN_CLASS = "Qt51514QWindowIcon"
MAX_TARGETS = 8
# The profile identifies logical scopes. Actual HWND and PID are always local.
AUTHORIZED = {
    "MARIO": (0, 0, 0, 0, OWNER_TITLE, "dm"),
    "FOOTBALL-GROUP": (0, 0, 0, 0, GROUP_TITLE, "group"),
}
SESSION = dict(AUTHORIZED)


@dataclass(frozen=True)
class Target:
    id: str
    title: str
    hwnd: int
    pid: int
    born_high: int
    born_low: int
    kind: str
    available: bool
    client_width: int = 0
    client_height: int = 0
    selected: bool = field(default=False,compare=False,repr=False)


@dataclass
class Packet:
    meta: dict
    pixels: bytearray
    received_at: float
    inbox: object = None
    visual: tuple = ()
    media_scan: tuple = ()
    source: object = None

    def clear(self):
        self.pixels[:] = b"\0" * len(self.pixels)
        self.meta.pop("quoted_photos",None)
        self.meta.pop("native_text_window",None)
        self.visual=()
        if self.media_scan:
            for candidate in self.media_scan[1]:
                candidate.crop.fill(0)
            self.media_scan=()
        self.inbox=None
        self.source=None


class FreshFrames:
    """One in-flight request on the existing, authenticated window stream."""
    def __init__(self,target,generation,request):
        self.target=target
        self.generation=generation
        self.request=request
        self.condition=threading.Condition()
        self.pending=None
        self.result=None
        self.line_cache={}

    def read(self,target,timeout=.24):
        with self.condition:
            if target!=self.target or not self.request or self.pending is not None:
                return None
            try:
                self.pending=self.request()
            except (ValueError,OSError):
                return None
            try:
                self.condition.wait_for(lambda:self.result is not None or not self.request,timeout)
                packet,self.result=self.result,None
                return packet
            finally:
                self.pending=None

    def offer(self,packet):
        meta=packet.meta
        if not meta.get("request"):
            return
        with self.condition:
            if (self.request and self.pending==meta["request"] and self.result is None
                    and meta["generation"]==self.generation and meta.get("valid") is True
                    and not meta.get("baseline")):
                self.result=Packet(meta.copy(),packet.pixels.copy(),packet.received_at)
                self.condition.notify()

    def close(self):
        with self.condition:
            self.request=None
            self.line_cache={}
            if self.result is not None:
                self.result.clear()
                self.result=None
            self.condition.notify_all()

class _FILETIME(ctypes.Structure):
    _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]


def _birth(pid):
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return None
    try:
        creation, ended, kernel, user = (_FILETIME(), _FILETIME(), _FILETIME(), _FILETIME())
        if not kernel32.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(ended),
                                        ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return int(creation.hi), int(creation.lo)
    finally:
        kernel32.CloseHandle(handle)


def _process_path(pid):
    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        path = ctypes.create_unicode_buffer(512)
        size = ctypes.c_ulong(len(path))
        if kernel.QueryFullProcessImageNameW(handle,0,path,ctypes.byref(size)):
            return path.value
    finally:
        kernel.CloseHandle(handle)


def _opaque_id(hwnd, pid, born_high, born_low, title, kind):
    # Classification is user-editable for unknown windows, so it must not
    # change the stable binding key.
    if not hwnd and not title:
        title = f"<unconfigured-{kind}>"
    value = f"{hwnd}|{pid}|{born_high}|{born_low}|{title}".encode("utf-8")
    return hashlib.blake2s(value, digest_size=16).hexdigest()


def _kind_for_title(title):
    if OWNER_TITLE and title == OWNER_TITLE:
        return "dm"
    if (GROUP_TITLE and title == GROUP_TITLE) or title in GROUP_AUDIENCES:
        return "group"
    return "unknown"


def _metadata(hwnd):
    try:
        if not win32gui.IsWindowVisible(hwnd) or win32gui.GetClassName(hwnd) != WEIXIN_CLASS:
            return
        _,pid = win32process.GetWindowThreadProcessId(hwnd)
        if not pid or (_process_path(pid) or "").casefold() != WEIXIN_EXE.casefold():
            return
        _,_,w,h=win32gui.GetClientRect(hwnd)
        if (w<260 or h<400) and not win32gui.IsIconic(hwnd):
            return
        title=win32gui.GetWindowText(hwnd)
        if not title or len(title)>200 or title in ("微信","Weixin","WeChat","设置","图片查看器"):
            return
        return int(hwnd),int(pid),title,not win32gui.IsIconic(hwnd)
    except Exception:
        return


def _iter_window_metadata():
    result = []
    def visit(hwnd, _):
        row=_metadata(hwnd)
        if row:
            result.append(row)

    win32gui.EnumWindows(visit, None)
    return result


def _known_process(pid,born,title):
    return next((name for name,b in SESSION.items()
                 if (pid,*born,title)==b[1:5]),None)


def known_name(target):
    name=_known_process(target.pid,(target.born_high,target.born_low),target.title)
    if name and target.id==_opaque_id(*AUTHORIZED[name]) and target.kind==AUTHORIZED[name][-1]:
        return name
    return None


def has_binding(target):
    """Native access belongs to a saved grant or an explicitly selected physical window."""
    return bool(known_name(target) or (
        getattr(target,"selected",False) and target.kind in ("dm","group")
        and target.id==_opaque_id(target.hwnd,target.pid,target.born_high,target.born_low,
                                  target.title,target.kind)))


def _unique_chat(binding):
    # A detached chat can be re-created by the running Weixin client. Do
    # not match a name from a different client lifetime or choose duplicates.
    hwnd=0
    found=[]
    while True:
        hwnd=win32gui.FindWindowEx(0,hwnd,WEIXIN_CLASS,binding[4])
        if not hwnd:
            break
        row=_metadata(hwnd)
        if row and row[1:3]==(binding[1],binding[4]) and not win32gui.GetWindow(hwnd,4):
            found.append(row)
    return found[0] if len(found)==1 else None


def authorized_target(name):
    binding=SESSION[name]
    h,pid,high,low,title,kind=binding
    if pid and _birth(pid)==(high,low):
        row=_unique_chat(binding)
        if row:
            candidate=_make_target(*row)
            if candidate and known_name(candidate)==name and verify(candidate):
                return candidate
    return Target(_opaque_id(*AUTHORIZED[name]),title,h,pid,high,low,kind,False)


def restore_bindings(saved):
    """Restore only the exact physical bindings recorded by Studio."""
    for name,original in AUTHORIZED.items():
        sid=_opaque_id(*original)
        record=next((row for row in saved.get("windows",[]) if row.get("id")==sid),{})
        anchor=record.get("anchor")
        if isinstance(anchor,list) and len(anchor)==4 and all(type(n) is int and n>0 for n in anchor):
            SESSION[name]=(*anchor,*original[4:])


def replacement_pair():
    """Resolve the two exact detached titles on explicit resume after a restart."""
    pair={}
    for name,original in AUTHORIZED.items():
        if not original[4]:
            return None
        h=0
        hits=[]
        while True:
            h=win32gui.FindWindowEx(0,h,WEIXIN_CLASS,original[4])
            if not h:
                break
            row=_metadata(h)
            if row and row[2]==original[4] and not win32gui.GetWindow(h,4):
                hits.append(row)
        if len(hits)!=1:
            return {}
        t=_make_target(*hits[0])
        if not t or t.kind!=original[5] or not verify(t):
            return {}
        pair[name]=t
    if len({(t.pid,t.born_high,t.born_low) for t in pair.values()})!=1:
        return {}
    return pair


def dpi_scale(width):
    """Detached Weixin windows can be a few pixels wider than their minimum."""
    if 360<=width<=368:
        return 1
    if 450<=width<=460:
        return 1.25
    raise ValueError("client_geometry")


def _make_target(hwnd, pid, title, visible):
    born = _birth(pid)
    if born is None:
        return None
    kind = _kind_for_title(title)
    try:
        import win32gui
        rect = win32gui.GetClientRect(hwnd)
        width, height = int(rect[2] - rect[0]), int(rect[3] - rect[1])
    except Exception:
        width = height = 0
    dpi=ctypes.windll.user32.GetDpiForWindow(hwnd)
    available = bool(visible and ((dpi==96 and 360<=width<=368 and 680<=height<=1279)
                                  or (dpi==120 and 450<=width<=460 and 850<=height<=1599)))
    scope=_opaque_id(hwnd,pid,*born,title,kind)
    name=_known_process(pid,born,title)
    if name:
        binding=SESSION[name]
        scope=_opaque_id(*AUTHORIZED[name])
        if hwnd!=binding[0]:
            row=_unique_chat(binding)
            if not row or row[0]!=hwnd or win32gui.IsWindow(binding[0]):
                available=False
        elif win32gui.GetWindow(hwnd,4):
            available=False
    return Target(scope,title,hwnd,pid,*born,kind,available,width,height)


def discover() -> list[Target]:
    """Discover Weixin window metadata only, without reading chat bodies."""
    out, seen = [], set()
    rows = _iter_window_metadata()
    for name, original in AUTHORIZED.items():
        if SESSION[name][0] or not original[4]:
            continue
        matches = [row for row in rows if row[2] == original[4]]
        if len(matches) != 1:
            continue
        hwnd, pid, title, _ = matches[0]
        born = _birth(pid)
        if born and not win32gui.GetWindow(hwnd, 4):
            SESSION[name] = (hwnd, pid, *born, title, original[5])
    for hwnd, pid, title, visible in rows:
        target = _make_target(hwnd, pid, title, visible)
        if target is not None and target.id not in seen:
            out.append(target)
            seen.add(target.id)
    return out


def refresh_geometry(target: Target) -> Target | None:
    """Rebind supported dimensions only on the original verified Weixin HWND."""
    if not isinstance(target,Target):
        return None
    row=_metadata(target.hwnd)
    if row!=(target.hwnd,target.pid,target.title,True):
        return None
    current=_make_target(*row)
    if (not current or not current.available or current.id!=target.id
            or (current.born_high,current.born_low)!=(target.born_high,target.born_low)
            or current.kind not in ("unknown",target.kind)):
        return None
    return replace(current,kind=target.kind,selected=target.selected) if (
        current.kind!=target.kind or target.selected) else current


def verify(target: Target) -> bool:
    # Send operations always stay bound to their exact starting geometry.
    return isinstance(target,Target) and target.available and refresh_geometry(target)==target


def _layout(target, raw, *, client):
    """WGC includes one pixel on either side and one bottom border."""
    import cv2
    w,h=target.client_width,target.client_height
    scale=dpi_scale(w)
    if raw.ndim!=3 or raw.shape[2]!=3:
        raise ValueError("client_geometry")
    if client:
        if raw.shape[:2]!=(h,w):
            raise ValueError("client_geometry")
        raw=cv2.copyMakeBorder(raw,0,1,1,1,cv2.BORDER_REPLICATE)
    elif raw.shape[:2]!=(h+1,w+2):
        raise ValueError("wgc_geometry")
    try:
        if scale==1:
            return cv2.resize(raw,(452,round(raw.shape[0]*1.25)),interpolation=cv2.INTER_NEAREST)
        if w!=450:
            return cv2.resize(raw,(452,raw.shape[0]),interpolation=cv2.INTER_AREA)
        return raw.copy()
    finally:
        if client:
            raw.fill(0)


def _canvas(physical):
    import cv2
    import numpy as np
    canvas=np.full((1140,452,3),30,dtype=physical.dtype)
    try:
        canvas[:100]=physical[:100]
        n=min(1040,physical.shape[0]-100)
        canvas[-n:]=physical[-n:]
        return cv2.resize(canvas,(362,912),interpolation=cv2.INTER_AREA)
    finally:
        canvas.fill(0)


def upper_view(physical):
    if physical.shape[0]<=1140:
        return None,0
    return _canvas(physical[:1140]),round((physical.shape[0]-1140)/1.25)


def _native_header(target,raw,frame,*,client):
    # Keep the title at source resolution through the 96 -> 120 -> 96 DPI body conversion.
    if target.kind=="group" and target.client_width==360:
        frame[35:80,1:-1]=raw[35:80,:] if client else raw[35:80,1:-1]


def canonical(target,client_bgr):
    physical=_layout(target,client_bgr,client=True)
    try:
        frame=_canvas(physical)
        _native_header(target,client_bgr,frame,client=True)
        return frame
    finally:
        physical.fill(0)


def action_point(target: Target,x: int,y: int) -> tuple[int,int]:
    if type(x) is not int or type(y) is not int or not (0<=x<362 and 0<=y<912):
        raise ValueError("canonical_point")
    w,h=target.client_width,target.client_height
    ratio=dpi_scale(w)
    px=round(x*w/360)-1
    py=round(y*ratio) if y<80 else h-round((911-y)*ratio)
    if not (0<=px<w and 0<=py<h):
        raise ValueError("outside_client")
    return px,py


def stream(targets: Iterable[Target], stop_event: threading.Event) -> Iterator[tuple[Target, Packet]]:
    chosen = list(targets)
    if not chosen:
        return
    if len(chosen) > MAX_TARGETS or not callable(getattr(stop_event, "is_set", None)):
        raise ValueError("targets")
    by_scope = {}
    for target in chosen:
        if target.kind not in ("dm","group") or not verify(target):
            raise ValueError("target_unverified")
        # The child receives an opaque per-run scope. It never derives scope
        # identity from title text and it starts with an empty monitor set.
        scope = secrets.token_hex(16)
        by_scope[scope] = target
    binary = Path(__file__).resolve().parent / "build" / "wgc-probe" / "StudioDynamic.exe"
    if not binary.is_file():
        raise RuntimeError("StudioDynamic.exe missing")
    process_identity = (chosen[0].pid, chosen[0].born_high, chosen[0].born_low)
    if any((x.pid, x.born_high, x.born_low) != process_identity for x in chosen):
        raise ValueError("multiple_weixin_processes")
    nonce = secrets.token_hex(16)
    child_env = dict(
        os.environ,
        WGC_PRIVATE_NONCE=nonce,
        WGC_TARGET_PID=str(process_identity[0]),
        WGC_TARGET_BORN_HIGH=str(process_identity[1]),
        WGC_TARGET_BORN_LOW=str(process_identity[2]),
    )
    proc = subprocess.Popen(
        [str(binary), "--private-dynamic-continuous", "86400"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=child_env,
    )
    proc.stdin.write((nonce + "\n").encode("ascii"))
    serial = 0
    for scope, target in by_scope.items():
        serial += 1
        title = base64.b64encode(target.title.encode("utf-8")).decode("ascii")
        proc.stdin.write(f"{serial}|bind|{scope}|{target.hwnd}|{title}\n".encode("ascii"))
    proc.stdin.flush()
    # The child authenticates the nonce first, then consumes the typed bind
    # commands. No monitor exists before these selected bindings arrive.
    def stop_child():
        while proc.poll() is None:
            if stop_event.wait(.1):
                if proc.poll() is None:
                    proc.kill()
                return
    stop_thread = threading.Thread(target=stop_child,daemon=True)
    stop_thread.start()
    generations = {}
    watermarks = {}
    sources = {}
    commands = threading.Lock()

    def request_frame(scope):
        nonlocal serial
        with commands:
            serial+=1
            proc.stdin.write(f"{serial}|fresh|{scope}\n".encode("ascii"))
            proc.stdin.flush()
            return serial

    def exact(count):
        data = bytearray(count)
        view=memoryview(data)
        while view:
            n=proc.stdout.readinto(view)
            if not n:
                return None
            view=view[n:]
        return data

    try:
        while not stop_event.is_set():
            head = exact(8)
            if head is None:
                break
            meta_len, pixel_len = struct.unpack("<II", head)
            if not 2 <= meta_len <= 8192 or pixel_len > 900 * 1700 * 3:
                raise ValueError("wire_bounds")
            raw_meta = exact(meta_len)
            if raw_meta is None:
                raise EOFError("wire_meta")
            meta = json.loads(raw_meta)
            kind = meta.get("kind")
            if kind == "bound":
                scope = meta.get("scope")
                if scope not in by_scope:
                    continue
                generations[scope] = str(meta.get("generation", ""))
                if scope in sources:
                    sources.pop(scope).close()
                if meta.get("fresh") is True:
                    sources[scope]=FreshFrames(by_scope[scope],generations[scope],
                                               lambda scope=scope:request_frame(scope))
                continue
            if kind == "frame":
                scope = meta.get("scope")
                target = by_scope.get(scope)
                payload = exact(pixel_len)
                if payload is None:
                    raise EOFError("wire_pixels")
                if target is None:
                    continue
                generation = generations.get(scope)
                actual = tuple(meta.get(k) for k in ("hwnd", "pid", "born_high", "born_low"))
                if (generation is None or meta.get("generation") != generation or
                        actual != (target.hwnd, target.pid, target.born_high, target.born_low) or
                        meta.get("valid") is not True):
                    continue
                seq, tick = meta.get("seq"), meta.get("frame_ticks")
                previous = watermarks.get(scope)
                if (type(seq) is not int or type(tick) is not int or
                        seq < 1 or tick < 0 or
                        (previous and (seq <= previous[0] or tick <= previous[1]))):
                    continue
                if not previous and meta.get("baseline") is not True:
                    continue
                watermarks[scope] = (seq, tick)
                packet=Packet(meta,payload,time.monotonic(),source=sources.get(scope))
                if packet.source:
                    packet.source.offer(packet)
                yield target,packet
                del payload
                continue
            if pixel_len:
                payload = exact(pixel_len)
                if payload is not None:
                    payload = bytearray(payload)
                    payload[:] = b"\0" * len(payload)
                raise ValueError("unexpected_payload")
            if kind in ("invalidated", "unavailable"):
                raise RuntimeError("capture_invalidated")
            if kind in ("error", "end"):
                break
    finally:
        for source in sources.values():
            source.close()
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
        try:
            proc.stdin.close()
            proc.stdout.close()
        except Exception:
            pass


def _header_rois(target, frame):
    """Return only the title pixels used by the selected header verifier."""
    if target.kind=="group" and target.client_width==360:
        # The detached title ends before the call and menu icons at 96 DPI.
        return (frame[38:71,6:228], frame[40:70,8:228])
    if target.kind in ("group", "dm"):
        return (frame[35:75,0:278], frame[45:80,5:278])
    return ()


def _cached_header(cache, target, generation, rois):
    """Reuse only a successful title check for one verified capture instance."""
    if cache is None or not rois:
        return False
    import numpy as np
    key=(target.id,target.hwnd,target.pid,target.born_high,target.born_low,generation)
    state=getattr(cache,"_studio_header_cache",None)
    if not isinstance(state,dict) or state.get("key")!=key:
        return False
    previous=state.get("rois",())
    return (len(previous)==len(rois)
            and all(old.shape==new.shape and np.array_equal(old,new)
                    for old,new in zip(previous,rois)))


def _remember_header(cache, target, generation, rois):
    if cache is None or not rois:
        return
    previous=getattr(cache,"_studio_header_cache",None)
    for old in (previous.get("rois",()) if isinstance(previous,dict) else ()):
        old.fill(0)
    cache._studio_header_cache={
        "key":(target.id,target.hwnd,target.pid,target.born_high,target.born_low,generation),
        "rois":tuple(roi.copy() for roi in rois),
    }


def check_header(target, frame, ocr, *, cache=None, generation=None):
    if not verify(target) or frame.shape!=(912,362,3):
        return False
    from relay_view import read_line
    rois=_header_rois(target,frame)
    if _cached_header(cache,target,generation,rois):
        return True
    if target.kind not in ("group","dm"):
        return False
    # Ordinary detached chats must match the complete title in both crops.
    # A group may additionally show a member count, never a free-form suffix.
    import unicodedata

    expected = "".join(
        ch for ch in unicodedata.normalize("NFKC", target.title)
        if not ch.isspace()
    ).casefold()

    def read_header(crop):
        value = read_line(ocr, crop)
        if value:
            return value
        # Chinese titles in the detached group header can be an exact OCR hit
        # below relay_view.read_line's general-purpose confidence threshold.
        rows = ocr(crop, use_det=False, use_cls=False)[0] or ()
        if len(rows) != 1 or float(rows[0][1]) < .80:
            return ""
        return str(rows[0][0]).strip()

    def matches(value):
        observed = "".join(
            ch for ch in unicodedata.normalize("NFKC", value)
            if not ch.isspace()
        ).casefold()
        if observed == expected:
            return True
        if target.kind != "group" or not observed.startswith(expected):
            return False
        return bool(re.fullmatch(r"\(\d+\)", observed[len(expected):]))

    for crop in rois:
        if not matches(read_header(crop)):
            return False
    _remember_header(cache,target,generation,rois)
    return True


def _rows(physical,ocr,labels=None):
    """Match message direction, sender and visible timestamp in this viewport."""
    import numpy as np
    from jev_reader.ocr import Reader
    # Reader.read only needs the OCR engine and line-height estimate. Never use
    # new_lines() here, since a view with no overlap must be a fresh baseline.
    reader=Reader.__new__(Reader)
    def recognize(pixels,**options):
        result=ocr(pixels,**options)
        for box,text,score in result[0] or ():
            if (81<=box[0][0]<=95 and score>=.88 and 0<len(text)<=16
                    and not re.search("[:：]",text)):
                labels.append((float(box[0][1]),text))
        return result
    reader.ocr=ocr if labels is None else recognize
    reader.lh=None
    h=physical.shape[0]
    rgb=physical[100:h-180,:,::-1].copy()
    try:
        vals,count=np.unique(rgb[:,5:15].reshape(-1,3),axis=0,return_counts=True)
        rows=reader.read(rgb,vals[count.argmax()].astype(int))
        return [("right" if who=="me" else "left", text, float(y), speaker, stamp)
                for who,speaker,text,y,stamp in rows if text and text.strip()]
    finally:
        rgb.fill(0)


def _short_line(patch,ocr):
    """Read small, isolated inbound text at native resolution with two margins."""
    import cv2
    import numpy as np
    from relay_view import read_line
    if not patch.size:
        return ""
    y,x=np.where(patch.min(2)>135)
    if not len(y) or not 5<=np.ptp(y)<=22 or np.ptp(x)<2:
        return ""
    tile=patch[y.min():y.max()+1,x.min():x.max()+1]
    background=tuple(map(int,np.median(patch,axis=(0,1))))
    readings=[]
    margins=((4,1),(8,1)) if tile.shape[1]<=6 else ((6,3),(6,5))
    for side,vertical in margins:
        crop=cv2.copyMakeBorder(tile,vertical,vertical,side,side,cv2.BORDER_CONSTANT,value=background)
        try:
            readings.append(read_line(ocr,crop))
        finally:
            crop.fill(0)
    return readings[0] if readings[0] and readings[0]==readings[1] else ""


def _private_rows(rows,frame,raw,physical_height,ocr,*,client):
    """The full-page detector can miss a one-character bubble altogether."""
    from relay_view import bubbles, avatars
    width=raw.shape[1]-(0 if client else 2)
    scale=dpi_scale(width)
    top=raw.shape[0]+int(client)-round(912*scale)
    lefts=avatars(frame,"left")
    merged=list(rows)
    for x,y,w,h in sorted(bubbles(frame,False),key=lambda rect:rect[1]):
        if not 30<=h<=42 or w>96 or not any(abs(v-y)<5 for v in lefts):
            continue
        patch=raw[top+round((y+4)*scale):top+round((y+h-4)*scale),
                  round((x+8)*width/360)-int(client):round((x+w-5)*width/360)-int(client)]
        text=_short_line(patch,ocr)
        if not text:
            continue
        row_y=(y+10)*1.25+physical_height-1240
        matches=[i for i,r in enumerate(merged) if abs(r[2]-row_y)<=10]
        if len(matches)==1:
            i=matches[0]
            r=merged[i]
            if r[0]=="left" and len(text)>=len(r[1]):
                merged[i]=(r[0],text,*r[2:])
        elif not matches:
            prior=max((r for r in merged if r[2]<row_y),key=lambda r:r[2],default=None)
            stamp=prior[4] if prior and row_y-prior[2]<90 else None
            merged.append(("left",text,row_y,None,stamp))
    return sorted(merged,key=lambda r:r[2]) if lefts else merged


def _group_mentions(rows,frame,raw,physical_height,ocr,*,client):
    """Retry a configured mention only when two independent crops agree."""
    import numpy as np
    from studio_media import _ADDRESS_NAMES, addressed, normalized, row_y
    from studio_visual_inbox import _left_avatar_rows
    from relay_view import read_line
    from group_1859_once import boxes

    candidates=None
    width=raw.shape[1]-(0 if client else 2)
    scale=dpi_scale(width)
    top=raw.shape[0]+int(client)-round(912*scale)
    result=list(rows)
    for i,row in enumerate(rows):
        if row[0]!="left":
            continue
        text="".join(normalized(row[1]).split())
        if not text.startswith("@") or addressed(row[1]):
            continue
        alias=next((n for n in _ADDRESS_NAMES if text.casefold().startswith("@"+n.casefold())),None)
        if not alias:
            continue
        if candidates is None:
            avatars=_left_avatar_rows(frame)
            candidates=[box for box in boxes(frame,False) if 31<=box[3]<=48 and
                        any(abs(y+21-box[1])<=4 for y in avatars)]
        matched=[box for box in candidates if abs(row_y(box[1],physical_height)-row[2])<=6]
        if len(matched)!=1:
            continue
        x,y,w,_=matched[0]
        # A close following nickname can extend a 36-pixel bubble mask.
        h=36
        values=[]
        for margin in (3,5):
            crop=raw[top+round((y+margin)*scale):top+round((y+h-margin)*scale),
                     round((x+7)*width/360)-int(client):round((x+w-4)*width/360)-int(client)]
            values.append(normalized(read_line(ocr,crop)))
        if not values[0] or "".join(values[0].split())!="".join(values[1].split()):
            continue
        fixed="".join(values[0].split())
        if fixed!=text:
            continue
        if addressed(values[0]) and addressed(values[1]):
            result[i]=(row[0],values[0],*row[2:])
            continue
    return result


def _media_fields(target,physical,inbox,generation,read_media):
    """Reuse native geometry only when motion stays inside known stickers."""
    from studio_media import PHOTO_MAX_SIDE
    scale=1.25/dpi_scale(target.client_width)
    inset=30 if target.kind=="group" else 10
    def layout(stickers):
        body=physical[100:-180].copy()
        try:
            for y,h in stickers:
                top=round(y*scale+inset*1.25)-100
                bottom=round((y+h)*scale-12.5)-100
                if bottom>max(0,top):
                    body[max(0,top):bottom,90:round((73+PHOTO_MAX_SIDE)*1.25)+2]=30
            return hashlib.blake2s(body,digest_size=16).digest()
        finally:
            body.fill(0)
    now=time.monotonic()
    saved=inbox.media_fields
    if saved:
        binding,until,stickers,key,rows=saved
        if binding==(target,generation) and now<until and layout(stickers)==key:
            return rows
    rows=read_media(target,include_stickers=True)
    stickers=[(r["y"],r["h"]) for r in rows if r.get("sticker") and r.get("id")]
    inbox.media_fields=((target,generation),now+2,stickers,layout(stickers),rows) if stickers else None
    return rows


def inspect_frame(target,raw,ocr,*,client,with_rows=True,row_cache=None,packet=None,line_owner=None,upper_out=None):
    a=_layout(target,raw,client=client)
    frame=_canvas(a)
    try:
        _native_header(target,raw,frame,client=client)
        owner=packet.inbox if packet is not None else None
        generation=packet.meta.get("generation") if packet is not None else None
        if not check_header(target,frame,ocr,cache=owner,generation=generation):
            raise ValueError("header")
        editing=frame[873:888,300:336,1].max()>=192
        if packet is not None:
            packet.meta["editor_occupied"]=bool(editing)
        if editing:
            from relay_view import editor_top
            border=editor_top(frame)
            if packet is not None:
                packet.meta["expanded_edit"]=border<767
            if border<767:
                a[max(100,round(border*1.25)+a.shape[0]-1140):-180]=30
        if target.client_width==360 and editing:
            # Keep the original 96-DPI text pixels. The body classifier works
            # at 120 DPI, but a round trip can lose strokes in a URL or comma.
            start=border+7
            offset=target.client_height-911
            frame[start:862,1:-1]=raw[start+offset:862+offset,0:360] if client else raw[start+offset:862+offset,1:-1]
        if not with_rows:
            if upper_out is not None and a.shape[0]>1140:
                upper_out.append(upper_view(a))
            return frame,None
        # Same write attempt only. Reuse the OCR result only when every
        # message-region pixel is identical. Title and editor stay live.
        import numpy as np
        region=a[100:-180]
        from studio_visual_inbox import scan_media
        from studio_media import media_rows
        from studio_fields import photos
        upper,shift=upper_view(a)
        media_items=None
        def media_source(t):
            nonlocal media_items
            if media_items is None:
                if owner is not None and not client and not editing and row_cache is None:
                    media_items=_media_fields(t,a,owner,generation,photos)
                else:
                    media_items=photos(t,include_stickers=True)
            return media_items
        try:
            media_provider=media_source if has_binding(target) else None
            anchors,candidates=scan_media(frame,target.kind,upper=upper,shift=shift,
                    target=target,photos=media_provider)
        finally:
            if upper is not None:
                upper.fill(0)
        if editing:
            for candidate in candidates[:]:
                if candidate.box[1]+candidate.box[3]>border:
                    candidate.crop.fill(0)
                    candidates.remove(candidate)
        tiles=tuple((p.y,p.box) for p in candidates)
        if packet is not None and packet.inbox is not None:
            # Mask video artwork for OCR, but never treat the cover as a reference photo.
            videos=[item for item in media_items or () if item.get("video") and item.get("id")]
            if videos:
                from studio_media import row_y
                scale=dpi_scale(target.client_width)
                for candidate in candidates[:]:
                    if candidate.photo_id or candidate.sticker_id:
                        continue
                    _,top,_,height=candidate.box
                    y=target.client_height+(top-911)*scale
                    owners=[v for v in videos if v["y"]<=y and y+height*scale<=v["y"]+v["h"]+2]
                    if len(owners)==1:
                        packet.meta.setdefault("video_ids",{})[row_y(top,a.shape[0])]="video:"+owners[0]["id"]
                        candidate.crop.fill(0)
                        candidates.remove(candidate)
                media_items=[item for item in media_items if not item.get("video")]
            packet.media_scan=(anchors,candidates)
        else:
            for candidate in candidates:
                candidate.crop.fill(0)
        # Keep animated artwork out of the text detector. The OCR cache holds
        # only the current masked layout digest and rows, never a screenshot.
        cache=packet.inbox.text_cache if packet and packet.inbox else None
        if tiles:
            for avatar,(x,y,w,h) in tiles:
                top=round(y*1.25)+a.shape[0]-1140
                a[top-1:top+round(h*1.25)+2,round(x*1.25)-2:round((x+w)*1.25)+2]=30
        if row_cache and row_cache[2]==tiles and np.array_equal(row_cache[0],region):
            return frame,row_cache[1]
        if row_cache:
            row_cache[0].fill(0)
            row_cache.clear()
        items=None
        if cache is not None:
            # An old animation above the active 912 px viewport can still
            # change in a tall window. A new turn always changes its bottom.
            viewport=a[max(100,a.shape[0]-1040):-180]
            key=(tiles,hashlib.blake2s(viewport,digest_size=16).digest())
            if cache and cache[0]==key:
                packet.meta["row_cache_hit"]=True
                packet.meta["native_ids"]=dict(cache[2] or {})
                packet.meta["native_pairs"]=packet.inbox.native_pairs
                return frame,cache[1]
            if len(cache)==4 and cache[2] and not editing and not client and has_binding(target):
                from studio_fields import read as read_items,text_append
                items=read_items(target)
                appended=text_append(target,cache[1],cache[2],items,frame,raw,cache[3],tiles)
                if appended:
                    rows,ids=appended
                    from studio_quoted_photo import collect
                    packet.meta["quoted_photos"]=collect(target,raw,items)
                    if target.kind=="group":
                        packet.meta["native_text_window"]=items
                    packet.meta.update(native_fields=len(ids),native_ids=ids,native_append=True)
                    cache[:3]=[key,rows,ids]
                    packet.inbox.native_pairs=()
                    return frame,rows
        if items is None and cache is not None and not client and has_binding(target):
            from studio_fields import read as read_items
            items=read_items(target)
        if packet is not None and items and not client:
            from studio_quoted_photo import collect
            packet.meta["quoted_photos"]=collect(target,raw,items)
            if target.kind=="group":
                packet.meta["native_text_window"]=items
        labels=[] if target.kind=="group" else None
        from studio_line_ocr import cached_reader
        owner=getattr(packet,"source",None) if packet is not None else line_owner
        rows=_rows(a,cached_reader(ocr,owner),labels)
        if target.kind=="dm":
            rows=_private_rows(rows,frame,raw,a.shape[0],ocr,client=client)
        rows=media_rows(rows,tiles,target.kind,a.shape[0],labels)
        if target.kind=="group":
            rows=_group_mentions(rows,frame,raw,a.shape[0],ocr,client=client)
        if has_binding(target):
            from studio_fields import align
            rows=align(target,rows,packet,frame=frame,labels=labels,items=items,
                       media_items=media_items or (),
                       raw=raw,ocr=ocr)
        if cache is not None:
            from studio_fields import speaker_cache
            ids=packet.meta.get("native_ids",{})
            packet.inbox.native_pairs=packet.meta.get("native_pairs",())
            cache[:]=[key,rows,ids,speaker_cache(target,raw,items or (),rows,ids)]
        if row_cache is None:
            return frame,rows
        row_cache.extend((region.copy(),rows,tiles))
        return frame,rows
    except Exception:
        frame.fill(0)
        raise
    finally:
        a.fill(0)


def read(target: Target,packet: Packet,ocr):
    import numpy as np
    expected=(target.hwnd,target.pid,target.born_high,target.born_low)
    if not isinstance(packet,Packet) or tuple(packet.meta.get(k) for k in
            ("hwnd","pid","born_high","born_low"))!=expected or packet.meta.get("valid") is not True:
        raise ValueError("packet_binding")
    m=packet.meta
    raw=np.frombuffer(packet.pixels,np.uint8).reshape(m["height"],m["width"],3)
    frame,rows=inspect_frame(target,raw,ocr,client=False,packet=packet)
    try:
        if packet.inbox is not None:
            from studio_media import row_y
            height=round(raw.shape[0]*1.25/dpi_scale(target.client_width))
            media_candidates=packet.media_scan[1] if packet.media_scan else ()
            events=packet.inbox.accept(*packet.media_scan)
            packet.media_scan=()
            packet.meta["native_ids"]=_media_native_ids(
                rows,media_candidates,height,packet.meta.get("native_ids",{}))
            packet.meta["native_ids"].update(packet.meta.get("video_ids",{}))
            packet.visual=tuple((row_y(e.box[1],height),e) for e in events)
            if not m.get("row_cache_hit"):
                m["scroll_added"]=packet.inbox.scroll.feed(frame,rows,height)
        return rows
    finally:
        frame.fill(0)


def _media_native_ids(rows,candidates,physical_height,ids=None):
    from studio_media import MEDIA,row_y
    result=dict(ids or {})
    matched={}
    for candidate in candidates or ():
        sticker_id=getattr(candidate,"sticker_id","")
        photo_id=getattr(candidate,"photo_id","")
        if sticker_id and photo_id:
            continue
        native_id=sticker_id or photo_id
        prefix="sticker:" if sticker_id else "photo:"
        box=getattr(candidate,"box",None)
        if (not isinstance(native_id,str) or not native_id
                or not isinstance(box,tuple) or len(box)<2):
            continue
        try:
            expected=row_y(float(box[1]),physical_height)
        except (TypeError,ValueError,OverflowError):
            continue
        matches=[
            row for row in rows or ()
            if isinstance(row,(tuple,list)) and len(row)>=3
            and row[0]=="left" and row[1]==MEDIA
            and abs(float(row[2])-expected)<=4
        ]
        if len(matches)!=1:
            continue
        key=matches[0][2]
        matched.setdefault(key,[]).append(prefix+native_id)
    for y,keys in matched.items():
        if len(keys)==1 and sum(keys[0] in group for group in matched.values())==1:
            result.setdefault(y,keys[0])
    return result
