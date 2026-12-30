"""Observe a posted text message in the original Weixin window."""
from __future__ import annotations

from difflib import SequenceMatcher
import time
import unicodedata

import cv2
import numpy as np

from relay_view import bubble_text, empty
from studio_send import Hold


def _canonical(value):
    return "".join(unicodedata.normalize("NFC",value).split())


def native_source(target,before,text):
    """Keep the pre-click row identities of an aligned native text tail."""
    if (len(before)<2 or before[-1][0]!="left" or not text or
            any(r[0]=="right" and r[1]==text for r in before)):
        return ()
    from studio_fields import read
    items=read(target)
    ids=tuple(item.get("id") for item in items)
    if (len(ids)<2 or not all(ids) or len(set(ids))!=len(ids)
            or any(item.get("file") or item.get("text")==text for item in items)
            or any(row[1]!=item["text"] for row,item in zip(before[-2:],items[-2:]))):
        return ()
    return ids


def _native_item_y(target,item,scale):
    """Map a native row to its visible transcript avatar/bubble anchor."""
    return round(911+(int(item["y"])-target.client_height)/scale)+8


def _new_left_rows_proven(target,frame,items,first,candidate,scale):
    """Prove every fresh non-candidate row is a left-side message."""
    fresh=[item for index,item in enumerate(items[first:],start=first)
           if index!=candidate]
    if not fresh:
        return True
    if target.kind!="group":
        return False
    from studio_visual_inbox import _left_avatar_rows
    left=tuple(_left_avatar_rows(frame))
    right=tuple(_left_avatar_rows(frame[:,::-1]))
    for item in fresh:
        try:
            y=_native_item_y(target,item,scale)
        except (KeyError,TypeError,ValueError,OverflowError):
            return False
        if sum(abs(y-anchor)<=3 for anchor in left)!=1:
            return False
        if any(abs(y-anchor)<=3 for anchor in right):
            return False
    return True


def _native_append(target,frame,ids,before,text):
    from studio_fields import read,editor
    from studio_capture import dpi_scale
    if not empty(frame):
        return
    rect=_last_bubble(frame)
    if not rect:
        return
    x,y,w,h=rect
    if y<=84 or y+h<565 or frame[y:y+h,max(0,x-35):x-5].max()>105:
        return
    items=read(target)
    if len(items)<3 or any(item.get("file") for item in items):
        return
    current_ids=tuple(item.get("id") for item in items)
    if (not all(current_ids) or len(set(current_ids))!=len(current_ids)
            or len(ids)<2 or len(set(ids))!=len(ids)):
        return
    candidates=[(index,item) for index,item in enumerate(items)
                if item["id"] not in ids and item.get("text")==text]
    if len(candidates)!=1:
        return
    candidate_index,candidate=candidates[0]
    if ids[-1] not in current_ids:
        return
    anchor_end=current_ids.index(ids[-1])+1
    if (anchor_end<2 or candidate_index<anchor_end or current_ids[:anchor_end]!=ids[-anchor_end:]
            or any(item["id"] in ids for item in items[anchor_end:])
            or any(row[1]!=item.get("text") for row,item in zip(before[-2:],items[anchor_end-2:anchor_end]))):
        return
    scale=dpi_scale(target.client_width)
    if not _new_left_rows_proven(target,frame,items,anchor_end,candidate_index,scale):
        return
    if (abs(_native_item_y(target,candidate,scale)-y)>5 or
            abs(candidate["h"]/scale-20-h)>5 or editor(target)!=""):
        return
    return candidate["id"]


def native_confirm(writer,before,text):
    """Read a single new native message and its right bubble in two fresh frames."""
    ids=getattr(writer,"native_before",())
    if (len(ids)<2 or len(before)<2 or writer.click_count!=1
            or writer.full_copies!=2 or writer.preview_count!=2):
        return False
    previous=None
    attempts=0
    deadline=time.monotonic()+1.25
    while attempts<12 and time.monotonic()<deadline:
        attempts+=1
        if not getattr(writer,"frame_source",None):
            time.sleep(.065)
        try:
            frame=writer.read_image_echo()
            try:
                key=_native_append(writer.target,frame,ids,before,text)
            finally:
                frame.fill(0)
        except (OSError,ValueError,StopIteration,RuntimeError,EOFError,Hold):
            return False
        if key is None:
            previous=None
            continue
        if previous and key!=previous:
            return False
        if previous==key:
            writer.echo_count=2
            writer.visible_echo_chars=len(text)
            writer.native_text_echo=True
            writer.native_echo_id=key
            return True
        previous=key
    return False


def _last_bubble(frame):
    # Long messages extend beyond the top of the viewport. The lower edge
    # and the right edge must still be inside the transcript.
    b,g,r=cv2.split(frame[80:770].astype(np.int16))
    mask=((g-r>70)&(g-b>23)&(g>135)).astype(np.uint8)
    boxes=[]
    for x,y,w,h,area in cv2.connectedComponentsWithStats(mask)[2][1:]:
        x,y,w,h,area=map(int,(x,y+80,w,h,area))
        if not (31<=w<=241 and h>=31 and abs(x+w-293)<=4 and y+h<769 and area>=w*h*.52):
            continue
        if y>84 and frame[y:y+35,303:339].std()<12:
            continue
        boxes.append((x,y,w,h))
    return max(boxes,key=lambda box:box[1]+box[3],default=None)


def remember_posted_item(writer,frame,text):
    """Bind an already confirmed right bubble to its native list item."""
    from studio_fields import read
    from studio_capture import dpi_scale
    target=getattr(writer,"target",None)
    if getattr(target,"kind",None)!="group":
        return
    box=_last_bubble(frame)
    if not box or box[1]<=84:
        return
    scale=dpi_scale(target.client_width)
    previous=getattr(writer,"native_before",())
    matches=[item["id"] for item in read(target)
             if item.get("id") and item["id"] not in previous and item.get("text")==text
             and not item.get("file") and item.get("h") and item.get("y") is not None
             and abs(_native_item_y(target,item,scale)-box[1])<=5
             and abs(item["h"]/scale-20-box[3])<=5]
    if len(matches)==1:
        writer.native_echo_id=matches[0]


def _visible_text(frame,rect,ocr):
    x,y,w,h=rect
    if h<=320 and y>84:
        whole=bubble_text(ocr,frame,rect,"right")
        if whole:
            return _canonical(whole)
    patch=frame[y+3:y+h-3,x+5:x+w-9]
    view=cv2.resize(patch,None,fx=2,fy=2,interpolation=cv2.INTER_CUBIC)
    try:
        lines=ocr(view,use_cls=False)[0] or []
        return _canonical("".join(text for box,text,confidence in lines if confidence>=.82))
    finally:
        view.fill(0)


def _read(frame,source,expected,ocr):
    if not empty(frame):
        return 0,False
    rect=_last_bubble(frame)
    if not rect:
        return 0,False
    x,y,w,h=rect
    if y+h<565:
        return 0,False
    prior=_last_bubble(source)
    if prior and all(abs(a-b)<=5 for a,b in zip(rect,prior)):
        if _visible_text(source,prior,ocr)==_visible_text(frame,rect,ocr):
            return 0,False
    side=frame[y:y+h,max(x-35,0):x-5]
    if side.size and side.max()>105:
        return 0,False
    seen=_visible_text(frame,rect,ocr)
    if not seen:
        return 0,False
    if seen==expected and y>84:
        return len(seen),True
    # A clipped transcript can corroborate visible passages, never the
    # complete message. Only count literal matching runs of sufficient length.
    blocks=SequenceMatcher(None,expected,seen,autojunk=False).get_matching_blocks()
    matches=[block for block in blocks if block.size>=8]
    if not matches or sum(block.size for block in matches)<32:
        return 0,False
    return sum(block.size for block in matches),False


def confirm(writer,before,text):
    expected=_canonical(text)
    if (not expected or writer.full_copies!=2 or writer.preview_count!=2 or writer.click_count!=1
            or writer.echo_frame is None or any(row[0]=="right" and _canonical(row[1])==expected for row in before)):
        return False
    writer.clear_rows()
    writer.echo_count=writer.visible_echo_chars=writer.partial_frames=0
    end=time.monotonic()+9
    while writer.valid() and time.monotonic()<end:
        time.sleep(.18)
        try:
            frame=writer.read_image_echo()
        except (OSError,ValueError,StopIteration,RuntimeError,EOFError,Hold):
            writer.echo_count=writer.partial_frames=0
            continue
        try:
            visible,complete=_read(frame,writer.echo_frame,expected,writer.ocr)
            if not complete and empty(frame):
                from studio_fields import read
                box=_last_bubble(frame)
                if box:
                    x,y,w,h=box
                    from studio_capture import dpi_scale
                    scale=dpi_scale(writer.target.client_width)
                    hits=[item for item in read(writer.target) if not item["file"]
                          and _canonical(item["text"])==expected
                          and abs(max(80,912+(item["y"]-writer.target.client_height-1)/scale+8)-y)<=7]
                    if len(hits)==1 and y+h>=565 and frame[y:y+h,max(0,x-35):x-5].max()<=105:
                        visible,complete=len(expected),True
            writer.echo_count=writer.echo_count+1 if complete else 0
            writer.partial_frames=writer.partial_frames+1 if visible and not complete else 0
            writer.visible_echo_chars=max(writer.visible_echo_chars,visible)
            if writer.echo_count>=2:
                remember_posted_item(writer,frame,text)
                return True
            if writer.partial_frames>=2 and len(expected)>500:
                return False
        finally:
            frame.fill(0)
    return False
