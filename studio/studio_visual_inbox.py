"""In-memory visual-message detector for one verified Weixin conversation.

The caller supplies an already verified canonical 362 x 912 BGR frame.  This
module looks only in the left media column.  It uses left-avatar geometry only
as a row anchor; it does not OCR, inspect avatar content or titles, read a
filesystem, call a model, or perform any UI action.
"""
from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from typing import Optional

import cv2
import numpy as np
from PIL import Image
from studio_media import PHOTO_MAX_SIDE, photo_dimensions


FRAME_SHAPE = (912, 362, 3)
_BG = 30
_MEDIA_X0, _MEDIA_X1 = 73, 73 + PHOTO_MAX_SIDE + 5
_MEDIA_Y0, _MEDIA_Y1 = 101, 768
# In the canonical crops, group rows have a nickname line above the media
# card, while detached DM rows place the card's upper edge at the avatar row.
_ROW_TO_MEDIA = {"dm": 0, "group": 21}


@dataclass(frozen=True)
class VisualEvent:
    """A newly observed visual message or an update to an animated one.

    ``data`` is a PNG for a static image/sticker and a small animated GIF after
    a verified visual change.  ``box`` is the image crop in canonical frame
    coordinates.  ``y`` is the inferred left-message avatar row, used only as a
    local occurrence anchor.
    """

    event_id: str
    kind: str
    data: bytes
    y: int
    box: tuple[int, int, int, int]
    update: bool = False


@dataclass
class _Candidate:
    y: int
    box: tuple[int, int, int, int]
    crop: np.ndarray
    photo_id: str = ""
    sticker_id: str = ""

    @property
    def kind(self):
        return "sticker" if self.sticker_id else "image" if self.photo_id else _kind(self.crop)


@dataclass
class _Active:
    event_id: str
    candidate: _Candidate
    kind: str
    frames: list[np.ndarray]
    last_data: bytes
    announced: bool = True


def _png(crop: np.ndarray) -> bytes:
    ok, encoded = cv2.imencode(".png", crop)
    if not ok:
        raise ValueError("image encoding failed")
    return encoded.tobytes()


def _gif(frames: list[np.ndarray]) -> bytes:
    images = [Image.fromarray(x[:, :, ::-1], mode="RGB") for x in frames]
    out = BytesIO()
    try:
        images[0].save(
            out,
            format="GIF",
            save_all=True,
            append_images=images[1:],
            duration=120,
            loop=0,
            disposal=2,
        )
        return out.getvalue()
    finally:
        for image in images:
            image.close()
        out.close()


def _similar(a: _Candidate, b: _Candidate, scroll_delta: int = 0) -> bool:
    """Match one occurrence across a scroll or a changed animation frame."""
    if a.photo_id and b.photo_id:
        return a.photo_id==b.photo_id
    if a.sticker_id and b.sticker_id:
        return a.sticker_id==b.sticker_id
    ax, ay, aw, ah = a.box
    bx, by, bw, bh = b.box
    if abs(aw - bw) > 4 or abs(ah - bh) > 4:
        return False
    dy = abs((a.y + scroll_delta) - b.y)
    if dy <= 8:
        return True
    if dy > 255:
        return False
    aa = cv2.resize(a.crop, (32, 32), interpolation=cv2.INTER_AREA)
    bb = cv2.resize(b.crop, (32, 32), interpolation=cv2.INTER_AREA)
    try:
        return float(cv2.absdiff(aa, bb).mean()) < 42.0
    finally:
        aa.fill(0)
        bb.fill(0)


def _changed(a: np.ndarray, b: np.ndarray) -> bool:
    if a.shape != b.shape:
        return True
    if np.array_equal(a, b):
        return False
    aa = cv2.resize(a, (48, 48), interpolation=cv2.INTER_AREA)
    bb = cv2.resize(b, (48, 48), interpolation=cv2.INTER_AREA)
    try:
        return float(cv2.absdiff(aa, bb).mean()) >= 5.0
    finally:
        aa.fill(0)
        bb.fill(0)


def _kind(crop: np.ndarray) -> str:
    h, w = crop.shape[:2]
    return "sticker" if h<=37 or (max(w, h) <= 128 and abs(w - h) <= 18) else "image"


def _neutral_surface(crop: np.ndarray) -> bool:
    """Reject the low-information neutral fill used by text bubbles."""
    channels = crop.mean(axis=(0, 1))
    return float(channels.max() - channels.min()) < 10.0 and float(crop.std()) < 35.0


def _left_avatar_rows(frame: np.ndarray) -> tuple[int, ...]:
    """Return left avatar row anchors using relay_view.avatars geometry only."""
    if not isinstance(frame, np.ndarray) or frame.shape != FRAME_SHAPE or frame.dtype != np.uint8:
        raise ValueError("canonical BGR frame required")
    roi = frame[80:770, 25:57].astype(np.int16)
    rows = (np.abs(roi - _BG).max(axis=2) > 15).sum(1) >= 8
    # At 96 DPI one or two dark scan lines can split a 36 px avatar.
    rows=cv2.morphologyEx(rows.astype(np.uint8)[:,None],cv2.MORPH_CLOSE,
                          np.ones((3,1),np.uint8))[:,0].astype(bool)
    bounds = np.flatnonzero(np.diff(np.r_[False, rows, False].astype(np.int8))).reshape(-1, 2)
    try:
        return tuple(80 + int(start) for start, end in bounds
                     if 31 <= end - start <= 39 and end < 688 and start > 1)
    finally:
        roi.fill(0)


def _emoji(frame, kind, avatar_rows):
    """One to four color glyphs without adjacent text in an incoming bubble."""
    from group_1859_once import boxes
    for x,y,w,h in boxes(frame,False):
        if not (34<=w<=126 and 30<=h<=43):
            continue
        anchors=[v for v in avatar_rows if abs(v+_ROW_TO_MEDIA[kind]-y)<=4]
        if len(anchors)!=1:
            continue
        tile=frame[y+3:y+h-3,x+5:x+w-4]
        colored=np.ptp(tile,axis=2)>=48
        glyphs=np.flatnonzero(np.diff(np.r_[False,colored.any(0),False].astype(np.int8))).reshape(-1,2)
        if not 1<=len(glyphs)<=4:
            continue
        if any(not 11<=b-a<=29 or colored[:,a:b].sum()<48 or
                not 10<=np.ptp(np.where(colored[:,a:b])[0])<=28 for a,b in glyphs):
            continue
        text=tile.min(axis=2)>135
        for a,b in glyphs:
            text[:,max(0,a-3):b+3]=False
        if text.any():
            continue
        left=max(int(glyphs[0][0])-3,0)
        right=min(int(glyphs[-1][1])+3,tile.shape[1])
        crop=tile[:,left:right].copy()
        yield _Candidate(anchors[0],(x,y,w,h),crop)


def _candidates(frame: np.ndarray, kind: str,
                avatar_rows: tuple[int, ...] | None = None) -> list[_Candidate]:
    if not isinstance(frame, np.ndarray) or frame.shape != FRAME_SHAPE or frame.dtype != np.uint8:
        raise ValueError("canonical BGR frame required")
    if kind not in {"dm", "group"}:
        raise ValueError("kind must be dm or group")
    if avatar_rows is None:
        avatar_rows = _left_avatar_rows(frame)
    area = frame[_MEDIA_Y0:_MEDIA_Y1, _MEDIA_X0:_MEDIA_X1]
    delta = np.abs(area.astype(np.int16) - _BG).max(axis=2)
    mask = (delta > 18).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    if kind=="group":
        # A short gap between the nickname and a picture can close at 96 DPI.
        # Separate the nickname band before measuring the attachment.
        for avatar in avatar_rows:
            start=max(0,avatar-_MEDIA_Y0)
            stop=max(0,avatar+_ROW_TO_MEDIA[kind]-1-_MEDIA_Y0)
            mask[start:stop]=0
    stats = cv2.connectedComponentsWithStats(mask, 8)[2][1:]
    found: list[_Candidate] = list(_emoji(frame,kind,avatar_rows))
    for x, y, w, h, pixels in stats:
        x, y, w, h, pixels = map(int, (x, y, w, h, pixels))
        top, left = y + _MEDIA_Y0, x + _MEDIA_X0
        # A full visual tile must align with one left-side message row.
        # Weixin sizes a photo by its long side in either orientation.
        if x >= 5 or not photo_dimensions(w,h):
            continue
        if pixels < int(w * h * 0.65) or left < _MEDIA_X0 or left + w > _MEDIA_X1:
            continue
        if not (_MEDIA_Y0 <= top <= _MEDIA_Y1 - h):
            continue
        # Long text bubbles start at x=67. Their dense white text can look
        # like a detailed grey photo inside the image column starting at 73.
        gutter=frame[top+6:top+h-6,68:72]
        if ((gutter.min(2)>=39)&(gutter.max(2)<=89)&(np.ptp(gutter,axis=2)<=7)).mean()>=.65:
            continue
        crop = frame[top + 3 : top + h - 3, left + 3 : left + w - 3].copy()
        if crop.size == 0 or crop.std() < 12 or _neutral_surface(crop):
            crop.fill(0)
            continue
        inferred = top - _ROW_TO_MEDIA[kind]
        anchors = [row for row in avatar_rows if abs(row - inferred) <= 5]
        if len(anchors) != 1:
            crop.fill(0)
            continue
        found.append(_Candidate(anchors[0], (left, top, w, h), crop))
    found.sort(key=lambda item: item.y)
    # A close operation can produce nested candidates around a bordered card.
    unique: list[_Candidate] = []
    for item in found:
        if any(abs(item.y - old.y) <= 5 and abs(item.box[0] - old.box[0]) <= 5 for old in unique):
            item.crop.fill(0)
            continue
        unique.append(item)
    return unique


def _estimate_scroll(previous: tuple[int, ...] | None, current: tuple[int, ...]) -> int:
    """Estimate a shared vertical scroll only when two anchors agree."""
    if not previous or not current:
        return 0
    deltas = []
    for old in previous:
        nearest = min(current, key=lambda row: abs(row - old))
        if abs(nearest - old) <= 255:
            deltas.append(nearest - old)
    if len(deltas) < 2:
        return 0
    best = max(deltas, key=lambda delta: sum(abs(other - delta) <= 3 for other in deltas))
    cluster = [delta for delta in deltas if abs(delta - best) <= 3]
    return int(round(float(np.median(cluster)))) if len(cluster) >= 2 else 0


def native_photos(frame,target,candidates,photos,*,shift=0):
    """Complete dark photo edges from the matching native ChatImageItemView."""
    from studio_capture import dpi_scale
    scale=dpi_scale(target.client_width)
    inset=30 if target.kind=="group" else 10
    for candidate in candidates:
        x,y,w,h=candidate.box
        if not photo_dimensions(w,h):
            continue
        top=target.client_height-(911-y+shift)*scale
        rows=[p for p in photos if abs((top-p["y"])/scale-inset)<=5]
        if len(rows)!=1:
            continue
        row=rows[0]
        candidate.photo_id=row.get("id","")
        height=round(row["h"]/scale)-(41 if target.kind=="group" else 20)
        start=round(911+(row["y"]-target.client_height)/scale)+inset+shift
        if height>h+3 and photo_dimensions(w,height) and _MEDIA_Y0<=start<=_MEDIA_Y1-height:
            candidate.crop.fill(0)
            candidate.box=(x,start,w,height)
            candidate.crop=frame[start+3:start+height-3,x+3:x+w-3].copy()


def _native_stickers(frame,target,avatars,candidates,items,shift=0):
    """Use the stable row of a native sticker, including its transparent margins."""
    from studio_capture import dpi_scale
    scale=dpi_scale(target.client_width)
    inset=30 if target.kind=="group" else 10
    for item in items:
        top=round(911+(item["y"]-target.client_height)/scale)+inset+shift
        height=round(item["h"]/scale)-inset-(11 if target.kind=="group" else 10)
        if not (16<=height<=PHOTO_MAX_SIDE and _MEDIA_Y0<=top<=_MEDIA_Y1-height):
            continue
        match=[a for a in avatars if abs(a+_ROW_TO_MEDIA[target.kind]-top)<=4]
        if len(match)!=1 or not item.get("id"):
            continue
        anchor=match[0]
        if sum(abs(row["y"]-item["y"])<=4*scale for row in items)!=1:
            continue
        existing=next((p for p in candidates if p.y==anchor),None)
        if existing:
            if existing.photo_id:
                continue
            existing.crop.fill(0)
            candidates.remove(existing)
        # The visible ink of a moving sticker changes width on every frame.
        # Keep a fixed rectangle within the native item and out of the name band.
        box=(_MEDIA_X0,top,PHOTO_MAX_SIDE,height)
        crop=frame[top:top+height,_MEDIA_X0:_MEDIA_X0+PHOTO_MAX_SIDE].copy()
        candidates.append(_Candidate(anchor,box,crop,sticker_id=item["id"]))
    candidates.sort(key=lambda p:p.y)


def _unboxed_row(frame,kind,avatars):
    if not avatars:
        return False
    from group_1859_once import boxes
    tops=[rect[1] for rect in boxes(frame,False)]
    return any(not any(abs(a+_ROW_TO_MEDIA[kind]-y)<=4 for y in tops) for a in avatars)


def scan_media(frame,kind,*,upper=None,shift=0,target=None,photos=None):
    """Keep one set of image occurrences across the full height of a detached chat."""
    rows=_left_avatar_rows(frame)
    current=_candidates(frame,kind,rows)
    extra=[]
    extra_rows=()
    if upper is not None:
        above=_left_avatar_rows(upper)
        # The lower view begins at its own y=80. Include the avatar crossing
        # that seam once, even when the photo extends into the lower view.
        extra_rows=tuple(y for y in above if y-shift<105 and
                         not any(abs(y-shift-r)<=5 for r in rows))
        if extra_rows:
            extra=_candidates(upper,kind,extra_rows)
    if target and photos and (current or extra or _unboxed_row(frame,kind,rows)
                              or _unboxed_row(upper,kind,extra_rows)):
        native=photos(target) if callable(photos) else photos
        pictures=[row for row in native if not row.get("sticker") and not row.get("video")]
        stickers=[row for row in native if row.get("sticker")]
        if pictures:
            native_photos(frame,target,current,pictures)
            if extra:
                native_photos(upper,target,extra,pictures,shift=shift)
        if stickers:
            _native_stickers(frame,target,rows,current,stickers)
            if extra_rows:
                _native_stickers(upper,target,extra_rows,extra,stickers,shift)
    rows=tuple(y-shift for y in extra_rows)+rows
    for candidate in extra:
        x,y,w,h=candidate.box
        candidate.y-=shift
        candidate.box=(x,y-shift,w,h)
    return rows,extra+current


def visible_tiles(frame: np.ndarray, kind: str, *, target=None, photos=None) -> tuple[tuple[int, tuple[int, int, int, int]], ...]:
    """Return verified left media anchors without exposing or retaining pixels."""
    _,candidates=scan_media(frame,kind,target=target,photos=photos)
    try:
        return tuple((candidate.y, candidate.box) for candidate in candidates)
    finally:
        for candidate in candidates:
            candidate.crop.fill(0)


class VisualInbox:
    """Stateful visual inbox for exactly one already-authorized window kind."""

    def __init__(self, kind: str):
        if kind not in {"dm", "group"}:
            raise ValueError("kind must be dm or group")
        self.kind = kind
        self._previous: list[_Candidate] | None = None
        self._previous_rows: tuple[int, ...] | None = None
        self._active: dict[str, _Active] = {}
        self._serial = 0
        from studio_scroll import ScrollEvidence
        self.scroll = ScrollEvidence(kind)
        self.text_cache = []
        self.native_pairs = ()
        self.media_fields = None

    @staticmethod
    def _clear_candidates(candidates: Optional[list[_Candidate]]) -> None:
        for candidate in candidates or ():
            candidate.crop.fill(0)

    def _new_event(self, candidate: _Candidate) -> tuple[VisualEvent, _Active]:
        self._serial += 1
        event_id = f"visual-{self._serial}"
        data = _png(candidate.crop)
        active = _Active(event_id, candidate, candidate.kind, [candidate.crop.copy()], data)
        return VisualEvent(event_id, active.kind, data, candidate.y, candidate.box), active

    def _baseline_active(self, candidate: _Candidate) -> _Active:
        """Track a pre-existing tile without making it an inbound event."""
        self._serial += 1
        event_id = f"visual-{self._serial}"
        return _Active(
            event_id,
            candidate,
            candidate.kind,
            [candidate.crop.copy()],
            b"",
            False,
        )

    def _update(self, active: _Active, candidate: _Candidate) -> VisualEvent | None:
        changed=_changed(active.candidate.crop,candidate.crop)
        if candidate.photo_id and (active.kind!="image" or changed):
            # A higher-quality decode or a scroll can redraw the same static photo.
            active.candidate.crop.fill(0)
            active.candidate=candidate
            active.kind="image"
            if active.announced:
                active.last_data=_png(candidate.crop)
                return VisualEvent(active.event_id,"image",active.last_data,candidate.y,candidate.box,True)
            return None
        if not changed:
            active.candidate.crop.fill(0)
            active.candidate = candidate
            return None
        active.frames.append(candidate.crop.copy())
        if len(active.frames) > 3:
            old = active.frames.pop(0)
            old.fill(0)
        active.candidate.crop.fill(0)
        active.candidate = candidate
        active.kind = "animated"
        if not active.announced:
            # The occurrence was already visible in the baseline frame.  A
            # later visual change alone cannot prove that a new inbound media
            # message arrived, so keep tracking it without emitting/replaying.
            return None
        active.last_data = _gif(active.frames)
        return VisualEvent(active.event_id, "animated", active.last_data, candidate.y, candidate.box, True)

    def feed(self, frame: np.ndarray, *, target=None, photos=()) -> tuple[VisualEvent, ...]:
        return self.accept(*scan_media(frame,self.kind,target=target,photos=photos))

    def accept(self,current_rows,current):
        if self._previous is None:
            self._previous = current
            self._previous_rows = current_rows
            self._active = {}
            for candidate in current:
                active = self._baseline_active(candidate)
                self._active[active.event_id] = active
            return ()
        previous = self._previous
        scroll_delta = _estimate_scroll(self._previous_rows, current_rows)
        used: set[int] = set()
        mapping: dict[int, int] = {}
        for ci, candidate in enumerate(current):
            options = [pi for pi, old in enumerate(previous)
                       if pi not in used and _similar(old, candidate, scroll_delta)]
            if len(options) == 1:
                mapping[ci] = options[0]
                used.add(options[0])

        result: list[VisualEvent] = []
        next_active: dict[str, _Active] = {}
        previous_index = {id(old): pi for pi, old in enumerate(previous)}
        active_by_previous = {
            previous_index[id(active.candidate)]: active
            for active in self._active.values()
            if id(active.candidate) in previous_index
        }
        for ci, candidate in enumerate(current):
            pi = mapping.get(ci)
            active = active_by_previous.get(pi) if pi is not None else None
            if active is None:
                event, active = self._new_event(candidate)
                result.append(event)
            else:
                changed = self._update(active, candidate)
                if changed is not None:
                    result.append(changed)
            next_active[active.event_id] = active
        self._clear_candidates(previous)
        for active in self._active.values():
            if active.event_id not in next_active:
                for image in active.frames:
                    image.fill(0)
        self._previous = current
        self._previous_rows = current_rows
        self._active = next_active
        return tuple(result)

    def refresh(self, event_id: str, frame: np.ndarray) -> VisualEvent | None:
        """Return one verified update for a still-visible event, if present."""
        if not isinstance(event_id, str) or event_id not in self._active:
            return None
        return next((event for event in self.feed(frame) if event.event_id == event_id), None)

    def quoted_tile(self, ids, thumbnail):
        """Find the larger visible photo for an inline quote without consuming a new event."""
        from studio_quoted_photo import matches
        result=None
        for active in tuple(self._active.values()):
            candidate=active.candidate
            if active.kind!="image" or not candidate.photo_id:
                continue
            key="photo:"+candidate.photo_id
            if key not in ids:
                continue
            data=active.last_data or _png(candidate.crop)
            if matches(data,thumbnail):
                if result is not None:
                    return None
                result=(key,active.event_id,data)
        return result

    def take_baseline(self, top: float, *, native_id: str = "") -> VisualEvent | None:
        """Resolve a new, explicit question about the immediately preceding tile."""
        found=[a for a in self._active.values()
               if abs(a.candidate.box[1]-top)<3 and
               (not a.announced if not native_id else
                native_id==("photo:"+a.candidate.photo_id if a.candidate.photo_id else
                            "sticker:"+a.candidate.sticker_id if a.candidate.sticker_id else ""))]
        if len(found)!=1:
            return None
        active=found[0]
        candidate=active.candidate
        data=_gif(active.frames) if active.kind=="animated" else _png(candidate.crop)
        active.announced=True
        active.last_data=data
        return VisualEvent(active.event_id,active.kind,data,candidate.y,candidate.box)

    def tracked_top(self,event_id):
        active=self._active.get(event_id)
        return active.candidate.box[1] if active else None

    def clear(self) -> None:
        self.scroll.clear()
        self.text_cache.clear()
        self.media_fields=None
        self.native_pairs=()
        self._clear_candidates(self._previous)
        self._previous = None
        self._previous_rows = None
        for active in self._active.values():
            self._clear_candidates([active.candidate])
            self._clear_candidates([_Candidate(0, (0, 0, 0, 0), image) for image in active.frames])
        self._active.clear()
