"""Exact source and receipt checks shared by Studio window writers."""
from __future__ import annotations
import ctypes
from functools import lru_cache
import time
from types import SimpleNamespace

import win32api as api
import win32con as con
import win32gui as gui

import private_exact_preview as clip
import studio_capture as capture
import studio_preview


@lru_cache(maxsize=1)
def primitives():
    """Import the editor-only dependencies without starting a coordinator."""
    import studio_editor_core
    return studio_editor_core


def content(rows):
    return tuple((r[0],r[1]) for r in rows)


def anchors(rows):
    return tuple((r[0],r[1],*r[3:]) for r in rows)


def _overlap(old, new):
    """Allow only a viewport's leading inherited timestamps to scroll away."""
    if old == new:
        return True
    if len(old)<3 or not all(len(r)==4 for r in old+new):
        return False
    lost=False
    visible=False
    for a,b in zip(old,new):
        if a[:3]!=b[:3]:
            return False
        if b[3] is None:
            if visible:
                return False
            lost |= a[3] is not None
        elif a[3]!=b[3]:
            return False
        else:
            visible=True
    return lost and visible


def delta(before, after):
    """Only a unique, aligned append can be an arrival or outgoing echo."""
    a,b=anchors(before),anchors(after)
    if a==b:
        return []
    for n in range(min(len(a),len(b)),1,-1):
        pattern=b[:n]
        if not _overlap(a[-n:],pattern):
            continue
        if any(sum(_overlap(seq[i:i+n],pattern) for i in range(len(seq)-n+1))!=1
               for seq in (a,b)):
            return None
        shift=before[-1][2]-after[n-1][2]
        if shift < -6 or any(abs(x[2]-y[2]-shift)>8 for x,y in zip(before[-n:],after[:n])):
            return None
        if a[-n:]!=pattern and shift<=8:
            return None
        if any(y[2] <= x[2] for x,y in zip(after[n-1:],after[n:])):
            return None
        return after[n:]
    return None


def _group_row_match(
    old,
    new,
    index,
    *,
    all_new_stamps_missing=False,
    lost_stamp_prefix_end=0,
):
    """Match one retained group row while tolerating a clipped leading label.

    The OCR reader carries a group nickname and a visible timestamp through the
    following bubbles.  When the viewport moves up, the first retained bubble
    can lose that leading context. Direction and text stay exact. A missing
    nickname cannot establish the sender of a new message. It can only be
    tolerated on an older row in a uniquely aligned run.
    """
    if len(old) < 2 or len(new) < 2 or old[0] != new[0] or old[1] != new[1]:
        return False

    old_speaker = old[3] if len(old) > 3 else None
    new_speaker = new[3] if len(new) > 3 else None
    if old_speaker is not None and new_speaker is not None and old_speaker != new_speaker:
        return False

    old_stamp = old[4] if len(old) > 4 else None
    new_stamp = new[4] if len(new) > 4 else None
    if old_stamp is not None and new_stamp is not None and old_stamp != new_stamp:
        return False
    if old_stamp is not None and new_stamp is None and index != 0:
        if not all_new_stamps_missing and index >= lost_stamp_prefix_end:
            return False
    return True


def _group_sequence_match(old_rows, new_rows):
    """Return whether two equally-sized group sequences can be the same rows."""
    if len(old_rows) != len(new_rows) or not old_rows:
        return False
    old_stamps = {
        row[4] for row in old_rows
        if len(row) > 4 and row[4] is not None
    }
    known_new = [
        index for index, row in enumerate(new_rows)
        if len(row) > 4 and row[4] is not None
    ]
    new_has_stamp = bool(known_new)
    # A timestamp inherited by every old row can disappear with the clipped
    # leading timestamp.  Multiple old timestamps cannot disappear as one crop.
    all_new_stamps_missing = not new_has_stamp and len(old_stamps) <= 1
    lost_stamp_prefix_end = known_new[0] if known_new else len(new_rows)
    prefix_old_stamps = {
        old[4]
        for index, old in enumerate(old_rows[:lost_stamp_prefix_end])
        if len(old) > 4 and old[4] is not None
    }
    # A single inherited old timestamp may be absent until the first timestamp
    # visible in the new frame.  A changed value inside that prefix is a real
    # conflict and must not be treated as scroll loss.
    if len(prefix_old_stamps) > 1:
        return False
    return all(
        _group_row_match(
            old,
            new,
            index,
            all_new_stamps_missing=all_new_stamps_missing,
            lost_stamp_prefix_end=lost_stamp_prefix_end,
        )
        for index, (old, new) in enumerate(zip(old_rows, new_rows))
    )


def group_delta(before, after, *, media_top=101):
    """Align a unique, named group tail when top media scrolls out of view."""
    ordinary=delta(before,after)
    if ordinary is not None:
        return ordinary
    if min(len(before),len(after))<3 or any(b[2]<=a[2] for a,b in zip(after,after[1:])):
        return None
    # Tall windows have an OCR-only strip above the visual detector. A sticker
    # entering that strip may disappear or yield several lines of lettering.
    for size in range(min(len(before),len(after)),2,-1):
        old=before[-size:]
        for start in range(len(after)-size+1):
            if start and after[start-1][2]>=media_top:
                break
            retained=after[start:start+size]
            if not _group_sequence_match(old,retained):
                continue
            shift=old[-1][2]-retained[-1][2]
            if shift<=8 or any(abs(a[2]-b[2]-shift)>8 for a,b in zip(old,retained)):
                continue
            if start and len(before)>size and before[-size-1][2]-shift>=media_top:
                continue
            named=sum(len(a)>3 and len(b)>3 and bool(a[3]) and a[3]==b[3]
                      for a,b in zip(old,retained))
            missing=sum(len(a)>3 and len(b)>3 and a[3] is not None and b[3] is None
                        for a,b in zip(old[1:],retained[1:]))
            if named<2 or (missing and (named<3 or size<5 or missing>1)):
                continue
            old_hits=sum(_group_sequence_match(before[i:i+size],retained)
                         for i in range(len(before)-size+1))
            new_hits=sum(_group_sequence_match(old,after[i:i+size])
                         for i in range(len(after)-size+1))
            if old_hits!=1 or new_hits!=1:
                return None
            return after[start+size:]
    return None


def native_append(before,after,old_ids,new_ids):
    """Recover a group append when only the last native text item survived scrolling."""
    if not before or len(after)<2:
        return
    last=before[-1]
    key=old_ids.get(last[2])
    if not key or list(old_ids.values()).count(key)!=1:
        return
    matches=[i for i,r in enumerate(after) if new_ids.get(r[2])==key]
    if len(matches)!=1 or matches[0]==len(after)-1:
        return
    index=matches[0]
    row=after[index]
    if (last[:2]!=row[:2] or row[2]>last[2]+6 or
            (len(last)>3 and len(row)>3 and last[3] and row[3] and last[3]!=row[3])):
        return
    newer=after[index+1:]
    if (any(b[2]<=a[2] for a,b in zip(after[index:],newer))
            or any(new_ids.get(r[2]) in old_ids.values() for r in newer)):
        return
    return newer


def group_text_append(cursor,items,rows,ids):
    """Track a native text anchor across a right-hand photo or transient OCR gap."""
    if not items:
        return cursor,()
    if any(not item.get("id") or item.get("file") for item in items):
        return None,()
    keys=[item["id"] for item in items]
    if len(set(keys))!=len(keys) or any(a["y"]>=b["y"] for a,b in zip(items,items[1:])):
        return None,()
    tail=items[-1]
    current=(tail["id"],tail["text"],tail["y"])
    if not cursor or cursor[0] not in keys:
        return current,()
    anchor=keys.index(cursor[0])
    if items[anchor]["text"]!=cursor[1] or items[anchor]["y"]>cursor[2]+6 or anchor==len(items)-1:
        return current,()
    # UIA can be one frame ahead. Do not consume its tail until the matching
    # left bubbles and speaker labels have reached this same window's frame.
    suffix=items[anchor+1:]
    candidates=rows[-len(suffix):]
    if len(candidates)!=len(suffix) or any(
            ids.get(row[2])!=item["id"] or row[1]!=item["text"] for row,item in zip(candidates,suffix)):
        return cursor,()
    if any(row[0]!="left" or len(row)<4 or not row[3] for row in candidates):
        return current,()
    return current,candidates


def private_delta(before, after):
    """Align a private scroll when the detector omitted one older bubble."""
    added = delta(before, after)
    if added is not None or len(before)<7 or len(after)<7:
        return added
    old, new = anchors(before), anchors(after)
    tail = old[-5:]
    def starts(seq):
        return [i for i in range(len(seq)-4) if seq[i:i+5]==tail]
    found = starts(new)
    if len(found)!=1 or len(starts(old))!=1:
        return None
    end = found[0]+5
    if end==len(new) or end==5:
        return None
    shift = before[-1][2]-after[end-1][2]
    if shift<=8 or any(y[2]<=x[2] for x,y in zip(after,after[1:])):
        return None
    indices = []
    for j,row in enumerate(after[:end]):
        matches = [i for i,r in enumerate(before) if abs(r[2]-row[2]-shift)<=8]
        if len(matches)!=1 or old[matches[0]]!=new[j]:
            return None
        indices.append(matches[0])
    gaps = [b-a for a,b in zip(indices,indices[1:])]
    if indices[-1]!=len(old)-1 or gaps.count(2)!=1 or any(n not in (1,2) for n in gaps):
        return None
    return after[end:]


def _request_index(rows, request, *, queued=False):
    """Locate a unique named question, including one already queued for this window."""
    if queued and rows and request and len(request)>=5 and request[0]=="left" and request[3] is None:
        indices=[i for i,r in enumerate(rows) if r[:2]==request[:2] and r[3:]==request[3:]]
        return indices[0] if len(indices)==1 else None
    if (not rows or not request or len(request)<5 or request[0]!="left" or not request[1]
            or not isinstance(request[3],str) or not request[3].strip()):
        return None
    _,text,_,speaker,stamp=request[:5]
    matches=[]
    for i,row in enumerate(rows):
        if len(row)<4 or row[:2]!=("left",text) or row[3]!=speaker:
            continue
        displayed=row[4] if len(row)>4 else None
        if stamp is None or displayed is None or displayed==stamp:
            matches.append(i)
    if len(matches)!=1:
        return None
    index=matches[0]
    if queued:
        return index
    for later in rows[index+1:]:
        if later[0]=="left" and (len(later)<4 or not later[3] or later[3]==speaker):
            return None
    return index


def request_visible(rows, request):
    return _request_index(rows,request) is not None


def queued_visible(rows,request):
    return _request_index(rows,request,queued=True) is not None


def exact_source(before, now, request=None):
    if not before or not now:
        return False
    if request is None:
        if before[-1][0]!="left":
            return False
    else:
        # A prior confirmed reply can be at the end of both transcripts.
        # Check the original request even when it lies above the last five rows.
        i,j=_request_index(before,request,queued=True),_request_index(now,request,queued=True)
        if i is None or j is None or abs(before[i][2]-now[j][2])>8:
            return False
    n = min(len(before), len(now), 5)
    if len(before) != len(now) and n < 3:
        return False
    return (anchors(before[-n:]) == anchors(now[-n:]) and
            all(abs(a[2]-b[2]) <= 8 for a,b in zip(before[-n:], now[-n:])))


def image_scroll(before,now):
    """Candidate upward shift for a composer expansion. Pixel proof is still required."""
    if min(len(before),len(now))<3:
        return None
    prior,current=before[-3:],now[-3:]
    shift=prior[-1][2]-current[-1][2]
    if not 8<shift<390:
        return None
    for a,b in zip(prior,current):
        if a[:2]!=b[:2] or abs(a[2]-b[2]-shift)>8:
            return None
        if a[3:]!=b[3:]:
            if not (a[1]=="\ufffc" and len(a)==len(b)==5 and
                    a[4]==b[4] and (a[3] is None or b[3] is None)):
                return None
    return round(shift/1.25)


def echo_proof(before, after, text):
    if len(before)<2 or not text or before[-1][0]!="left":
        return False
    rows = delta(before, after)
    if not rows or len(after)-len(rows)<2:
        return False
    rights = [r[1] for r in rows if r[0] == "right"]
    return len(rights) == 1 and rights[0] == text


def _group_echo_delta(before, after, text):
    """Prove one new group echo after strict row alignment lost its prefix."""
    if any(row[0] == "right" and row[1] == text for row in before):
        return None
    rows = group_delta(before, after)
    if rows is None or len(rows) != 1:
        return None
    row = rows[0]
    if row != after[-1] or row[0] != "right" or row[1] != text:
        return None
    return rows


def group_echo(source, current, before, after, text, ocr, semantic_status):
    """After fractional scrolling, confirm alignment from the full speaker/time rows."""
    status=studio_preview.strict_group_echo_status(source,current,text,ocr,
                                                    semantic_status=semantic_status)
    if status!="ALIGNMENT":
        return status=="MATCH"
    return group_echo_alignment(current,before,after,text,ocr)


def group_echo_alignment(current,before,after,text,ocr):
    """Prove a unique right-hand addition when fractional scrolling broke alignment."""
    if (not before or not after or before[-1][0]!="left"
            or after[-1][:2]!=("right",text)):
        return False
    if not echo_proof(before,after,text):
        # The strict path failed.  A group-only scroll proof may recover one
        # unique new right row, while retaining every sender/time conflict
        # check in group_delta.  Never use this fallback for a strict delta.
        if delta(before,after) is not None or _group_echo_delta(before,after,text) is None:
            return False
    from group_1859_once import boxes
    from relay_view import echo_text_status, empty
    rights=boxes(current,True)
    if not rights or not empty(current):
        return False
    x,y,w,h=rect=max(rights,key=lambda r:r[1])
    if current[y:y+h,max(0,x-34):x-5].max()>105:
        return False
    return echo_text_status(ocr,current,rect,text)=="MATCH"


def private_echo(source,current,before,after,text,ocr,*,physical_height=None):
    """Require one new right bubble, even if a left reply has already arrived."""
    from relay_view import added_rows,bubbles,bubble_text,empty
    if not before or before[-1][0]!="left" or not text or not empty(current):
        return False
    rights=bubbles(current,True)
    if not rights:
        return False
    rect=max(rights,key=lambda r:r[1])
    x,y,w,h=rect
    if current[y:y+h,max(0,x-35):x-5].max()>105:
        return False
    rows=private_delta(before,after)
    outgoing=[r for r in rows or () if r[0]=="right"]
    if rows is not None:
        if len(outgoing)!=1:
            return False
        observed=outgoing[0][1]
        if observed==text:
            return True
        top=outgoing[0][2]
        if physical_height:
            top=(top-physical_height+1240)/1.25-10
        if abs(top-y)>10:
            return False
    else:
        if source is None or len(before)<2:
            return False
        appended=added_rows(source,current)
        tops=[top for top,side in appended or () if side=="right"]
        if len(tops)!=1 or abs(tops[0]-y)>=5:
            return False
        observed=next((r[1] for r in reversed(after) if r[0]=="right"),None)
        if not observed:
            return False
    if h>42:
        patches=(current[y+4:y+h-4,x+5:x+w-9],current[y+3:y+h-3,x+4:x+w-8])
        if studio_preview._proof(patches,text,ocr,False):
            return True
    crop=bubble_text(ocr,current,rect,"right")
    if crop==text:
        return True
    head,sep,url=text.rpartition(" ")
    return bool(sep and head and url.startswith("https://") and clip.approved(text)
                and observed==crop==head+url)


class Hold(Exception):
    """A fixed local status label. Never include chat, draft or exception text."""


class Desktop:
    def __init__(self, target, valid, ocr):
        self.target, self.valid, self.ocr = target, valid, ocr
        self.h = target.hwnd
        self.m = primitives()
        self.position = None
        self.lease = None
        self.echo_frame = None
        self.row_cache = []

    def guard(self):
        return (self.valid() and gui.GetForegroundWindow() == self.h
                and capture.verify(self.target) and
                (self.position is None or self.position == gui.ClientToScreen(self.h,(0,0))))

    def verify(self):
        if not self.guard():
            raise Hold("窗口或授权已变化")
        return True

    def point(self, x, y):
        p = gui.ClientToScreen(self.h, capture.action_point(self.target,x,y))
        hit = gui.WindowFromPoint(p)
        if not hit or gui.GetAncestor(hit,2) != self.h:
            raise Hold("目标被遮挡")
        return p

    def focus(self, idle_switch):
        if not self.valid() or not capture.verify(self.target):
            raise Hold("授权已失效")
        if gui.GetForegroundWindow() != self.h:
            # Sending must never activate or steal a window.  ``idle_switch``
            # remains in the call signature for the runtime contract, but an
            # idle desktop does not grant permission to change the foreground.
            raise Hold("等待前台空闲")
        self.verify()
        self.position = gui.ClientToScreen(self.h,(0,0))

    def _wait_editor_focus(self, tick, *, timeout=.8):
        """Wait for the clicked editor to settle without producing input.

        The input-generation tick is captured immediately after our click.  A
        later user event invalidates the operation and is never absorbed by a
        fresh tick.  Focus is observed only through the existing exact Win32
        proof, with a short bound for Qt's focus propagation.
        """
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.verify()
            if api.GetLastInputInfo() != tick or any(
                api.GetAsyncKeyState(k) & 0x8000
                for k in (1, 2, 13, 16, 17, 18, 91, 92)
            ):
                raise Hold("检测到人工操作")
            if self.m.exact_group_keyboard_focus(self.h, tick):
                return True
            time.sleep(.03)
        raise Hold("编辑焦点未确认")

    def read(self, *, check=False, with_rows=False):
        self.verify()
        w,h = gui.GetClientRect(self.h)[2:]
        x,y = self.position
        z = gui.GetWindow(self.h, con.GW_HWNDPREV)
        while z:
            if gui.IsWindowVisible(z) and not gui.IsIconic(z):
                a,b,c,d = gui.GetWindowRect(z)
                if min(c,x+w)>max(a,x) and min(d,y+h)>max(b,y):
                    cloak=ctypes.c_uint()
                    ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(z),14,ctypes.byref(cloak),4)
                    if not cloak.value:
                        raise Hold("目标被遮挡")
            z = gui.GetWindow(z, con.GW_HWNDPREV)
        for pt in ((80,49),(90,822),(313,880)):
            self.point(*pt)
        raw = self.m.Window._pixels(self,0,0,w,h)
        try:
            self.verify()
            if not check:
                return capture.canonical(self.target,raw)
            frame,rows=capture.inspect_frame(self.target,raw,self.ocr,client=True,with_rows=with_rows,
                                            row_cache=self.row_cache)
            try:
                self.verify()
            except Exception:
                frame.fill(0)
                raise
            return frame,rows
        finally:
            raw.fill(0)

    def checked(self):
        return self.read(check=True)[0]

    def source(self, before, *, empty):
        frame,current = self.read(check=True,with_rows=True)
        try:
            if empty and not self.m.empty(frame):
                raise Hold("保留现有草稿")
            if not empty and (self.m.empty(frame) or frame[873:888,300:336,1].max()<192):
                raise Hold("编辑区未就绪")
            if not exact_source(before,current,getattr(self,"request_row",None)):
                raise Hold("对话已变化")
            if empty and self.target.kind=="group":
                if self.echo_frame is not None:
                    self.echo_frame.fill(0)
                self.echo_frame=frame.copy()
        finally:
            frame.fill(0)

    def click(self, x, y, tick):
        self.verify()
        if api.GetLastInputInfo()!=tick or any(api.GetAsyncKeyState(k)&0x8000 for k in (1,2,13,16,17,18,91,92)):
            raise Hold("检测到人工操作")
        pt = self.point(x,y)
        api.SetCursorPos(pt)
        self.verify()
        if self.point(x,y)!=pt or gui.GetCursorPos()!=pt:
            raise Hold("窗口已移动")
        api.mouse_event(con.MOUSEEVENTF_LEFTDOWN,0,0,0,0)
        api.mouse_event(con.MOUSEEVENTF_LEFTUP,0,0,0,0)

    def stage(self, before, text):
        tick=api.GetLastInputInfo()
        self.source(before,empty=True)
        self.click(90,822,tick)
        # Capture the click's input generation before any settling delay.  Do
        # not refresh it after sleeping, otherwise a human event can disappear
        # behind a newly sampled tick.
        focus_tick=api.GetLastInputInfo()
        self._wait_editor_focus(focus_tick)
        time.sleep(.12)
        if api.GetLastInputInfo()!=focus_tick:
            raise Hold("检测到人工操作")
        self.source(before,empty=True)
        self._wait_editor_focus(focus_tick)
        draft=SimpleNamespace(kind="text",text=text)
        def focused():
            return self.guard() and self.m.exact_group_keyboard_focus(self.h,api.GetLastInputInfo())
        mode,self.lease=self.m.safe_text_entry(self,draft,focused,self.ocr)
        if mode not in ("clipboard","unicode"):
            raise Hold("输入未核实，保留草稿")
        tick=api.GetLastInputInfo()
        time.sleep(.15)
        self.source(before,empty=False)
        if not self.m.exact_group_keyboard_focus(self.h,tick):
            raise Hold("检测到人工操作")
        if self.lease is not None:
            if clip.exact_readback(text,self.lease,focused)!="exact":
                raise Hold("复制核对失败，保留草稿")
            tick=api.GetLastInputInfo()
        else:
            ok=self.m.wait_exact_unicode_preview(self,draft,self.ocr,
                lambda:self.checked().fill(0),focused,tick)
            if not ok and focused() and api.GetLastInputInfo()==tick:
                ok=studio_preview.double_preview(self.checked,text,self.ocr,guard=focused,
                    tick=api.GetLastInputInfo,input_tick=tick)
            if not ok:
                raise Hold("双帧预览失败，保留草稿")
        self.source(before,empty=False)
        if not self.m.exact_group_keyboard_focus(self.h,tick):
            raise Hold("检测到人工操作")
        return tick

    def clear_rows(self):
        if self.row_cache:
            self.row_cache[0].fill(0)
            self.row_cache.clear()
        self.row_cache=None

    def confirm(self, before, text):
        # Each echo must be read independently.
        self.clear_rows()
        good=0
        end=time.monotonic()+6
        while self.valid() and time.monotonic()<end:
            time.sleep(.16)
            group=self.target.kind=="group"
            f,current=self.read(check=True,with_rows=not group)
            try:
                if group:
                    match=studio_preview.strict_group_echo_status(self.echo_frame,f,text,self.ocr,
                        semantic_status=self.m.group_module.semantic_echo_status)=="MATCH"
                else:
                    match=self.m.empty(f) and echo_proof(before,current,text)
                good=good+1 if match else 0
                if good==2:
                    return True
            finally:
                f.fill(0)
        return False

    def close(self):
        self.clear_rows()
        if self.echo_frame is not None:
            self.echo_frame.fill(0)
            self.echo_frame=None
        if self.lease is not None:
            self.lease.restore()


def idle(*,background=False):
    return ((background or (api.GetTickCount()-api.GetLastInputInfo()) % 2**32 >= 2500) and
            not any(api.GetAsyncKeyState(k)&0x8000 for k in (1,2,13,16,17,18,91,92)))


def deliver(desktop, rows, answer, idle_switch, arm):
    """No mutation or retry after the click boundary, including a lost echo."""
    armed=False
    try:
        desktop.focus(idle_switch)
        tick=desktop.stage(rows,answer)
        answer=getattr(desktop,"final_text",answer)
        if not arm():
            return "CANCELLED","已撤销，保留草稿"
        armed=True
        desktop.click(313,880,tick)
        if desktop.confirm(rows,answer):
            return "CONFIRMED","本机回显已确认"
    except Hold as e:
        if not armed:
            return "HELD",str(e)
    except Exception:
        if not armed:
            return "HELD","发送前核验中断"
    finally:
        try:
            if not armed and getattr(desktop,"owned_text","") and not getattr(desktop,"persisted_text",False):
                from studio_text_outbox import release_own_text
                release_own_text(desktop)
        except Exception:
            pass
        try:
            desktop.close()
        except Exception:
            pass
    return "UNKNOWN","回显未确认，不重发"
