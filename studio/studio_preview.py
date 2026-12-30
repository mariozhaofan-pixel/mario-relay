"""Strict, read-only OCR proofs for the studio sender.

The caller owns capture, focus and authorization. These helpers inspect only
frames supplied by the caller and return proof metadata or a short status. No
frame, OCR text, credential, UI input or send operation is persisted here.
"""
from __future__ import annotations

from dataclasses import dataclass
import time
import unicodedata

import cv2
import numpy as np
from relay_view import editor_top


@dataclass(frozen=True)
class PreviewRead:
    confidence: float
    bands: int


def _segmented(patch, expected, ocr, *, bright, margin):
    """Split tight wraps on blank scanlines. Pad from the observed background
    instead of taking ink from the neighbouring line into either crop."""
    if not patch.size:
        return
    ink=patch.min(2)>135 if bright else patch[:,:,1]<148
    rows=np.flatnonzero(ink.any(1))
    bands=np.split(rows,np.flatnonzero(np.diff(rows)>=3)+1)
    if not 2<=len(bands)<=16 or not np.any((np.diff(rows)>=3)&(np.diff(rows)<5)):
        return
    parts=[]
    confidence=1.
    for band in bands:
        if len(band)<4 or np.ptp(band)>23:
            return
        xs=np.flatnonzero(ink[band].any(0))
        tile=patch[band[0]:band[-1]+1,xs[0]:xs[-1]+1]
        bg=patch[band[0]:band[-1]+1][~ink[band[0]:band[-1]+1]]
        if not len(bg):
            return
        crop=cv2.copyMakeBorder(tile,margin,margin,margin,margin,cv2.BORDER_CONSTANT,
                                value=tuple(map(int,np.median(bg,axis=0))))
        try:
            result=ocr(crop,use_det=False,use_cls=False)[0]
        finally:
            crop.fill(0)
        if not result or len(result)!=1 or not result[0][0] or not float(result[0][1])>=.88:
            return
        parts.append(result[0][0])
        confidence=min(confidence,float(result[0][1]))
    if unicodedata.normalize("NFC","".join(parts))==unicodedata.normalize("NFC",expected):
        return PreviewRead(confidence,len(bands))


def _proof(patches,expected,ocr,bright):
    reads=[]
    for patch,margin in zip(patches,(3,4)):
        result=_segmented(patch,expected,ocr,bright=bright,margin=margin)
        if not result:
            return
        reads.append(result)
    if len(reads)==2 and reads[0].bands==reads[1].bands:
        return min(reads,key=lambda r:r.confidence)


def strict_preview(frame,expected,ocr):
    if frame.shape!=(912,362,3) or frame[873:888,300:336,1].max()<192:
        return
    top=editor_top(frame)+7
    return _proof((frame[top:862,21:340],frame[top-1:862,20:341]),expected,ocr,True)


def double_preview(read_frame,expected,ocr,*,guard,input_tick,tick,timeout=2.,sleep=time.sleep):
    end=time.monotonic()+timeout
    def active():
        return guard() and tick()==input_tick
    for _ in range(2):
        if time.monotonic()>=end or not active():
            return False
        frame=read_frame()
        try:
            if not strict_preview(frame,expected,ocr) or not active():
                return False
        finally:
            frame.fill(0)
        if _==0:
            sleep(.08)
    return active()


def strict_group_echo_status(source,current,expected,ocr,*,semantic_status=None):
    """All non-text gates and original matches belong to the deployed verifier."""
    if semantic_status is None:
        from wgc_group_reactor import semantic_echo_status as semantic_status
    status=semantic_status(source,current,expected,ocr)
    if status!="TEXT_UNVERIFIED":
        return status
    from group_1859_once import boxes
    rights=boxes(current,True)
    if not rights:
        return status
    x,y,w,h=max(rights,key=lambda r:r[1])
    if h<=42 or current[y:y+h,max(0,x-34):x-5].max()>105:
        return status
    patches=(current[y+4:y+h-4,x+5:x+w-9],current[y+3:y+h-3,x+4:x+w-8])
    return "MATCH" if _proof(patches,expected,ocr,False) else status

def exact_single_line(frame, expected, ocr):
    """Require two independent, complete OCR reads of one editor line.

    The first pixels immediately adjacent to a glyph are unstable after the
    125% Qt resize.  Margins 5 and 7 keep the crop inside the observed editor
    background while avoiding the blinking caret.  Each crop is sent through
    ``read_line`` once, which retains its 0.88 confidence gate.  A single
    matching crop is never enough to arm a send.
    """
    if (not expected or frame.shape!=(912,362,3)
            or frame[873:888,300:336,1].max()<192):
        return False
    from relay_view import read_line
    a=frame[editor_top(frame)+7:862,18:342]
    y,x=np.where(a.min(2)>135)
    if not len(y) or np.ptp(y)>22:
        return False
    # Use natural background around the same measured ink.  Smaller margins
    # can clip the last Han character or punctuation, while a large synthetic
    # border can make OCR pick up editor noise as an extra glyph.
    reads=[]
    for margin in (5,7):
        crop=a[max(0,int(y.min())-margin):int(y.max())+margin+1,
               max(0,int(x.min())-margin):int(x.max())+margin+1]
        # ``crop`` is a view into the caller-owned frame.  Do not clear it
        # between the two reads because the second independent margin must see
        # the same original pixels.  The caller clears the complete frame.
        reads.append(unicodedata.normalize("NFC",read_line(ocr,crop)))
    want=unicodedata.normalize("NFC",expected)
    if len(reads)==2 and all(read==want for read in reads):
        return True
    # URLs are the one supported case where the glyph renderer can merge the
    # final dot or slash with the crop edge.  Preserve the existing complete-
    # link proof with two padded reads, while keeping ordinary text to the two
    # natural-background OCR calls above.
    if "https://" not in expected:
        return False
    tile=a[y.min():y.max()+1,x.min():x.max()+1]
    background=tuple(map(int,np.median(a,axis=(0,1))))
    padded_reads=[]
    for margin in (5,8):
        padded=cv2.copyMakeBorder(tile,4,4,margin,margin,cv2.BORDER_CONSTANT,value=background)
        try:
            padded_reads.append(unicodedata.normalize("NFC",read_line(ocr,padded)))
        finally:
            padded.fill(0)
    return len(padded_reads)==2 and all(read==want for read in padded_reads)
