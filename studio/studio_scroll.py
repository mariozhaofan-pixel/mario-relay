"""Native bubble evidence for a single normalized chat window.

This module complements OCR only.  It stores small bubble/avatar crops from the
previous frame in memory, proves one vertical scroll from consecutive visual
bubbles, and returns the number of verified bottom additions.  It never writes
pixels, text, or identifiers to disk.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np



FRAME_SHAPE = (912, 362, 3)
MIN_OVERLAP = 2
MAX_Y_ERROR = 7.0
_AVATAR_X = {"left": 25, "right": 305}


@dataclass
class _Bubble:
    side: str
    y: float
    box: tuple[int, int, int, int]
    pixels: np.ndarray
    avatar: np.ndarray | None
    speaker: object = None
    stamp: object = None
    row_index: int | None = None
    row_ambiguous: bool = False


def _finite_height(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if np.isfinite(value) and value > 0 else None


def _canonical_from_physical(value: float, physical_height: float) -> float:
    """Invert studio_media.row_y without introducing a second scale constant."""
    # row_y(top, height) == (top + 10) * 1.25 + height - 1240.
    return (value - physical_height + 1240.0) / 1.25 - 10.0


def _row_candidates(row, kind: str, physical_height: float) -> tuple[float, ...]:
    if not isinstance(row, (tuple, list)) or len(row) < 3 or row[0] not in {"left", "right"}:
        return ()
    try:
        value = float(row[2])
    except (TypeError, ValueError, OverflowError):
        return ()
    if not np.isfinite(value):
        return ()
    return (_canonical_from_physical(value, physical_height),)


def _crop(frame: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray | None:
    x, y, w, h = box
    left, top = max(0, x - 2), max(0, y - 2)
    right, bottom = min(frame.shape[1], x + w + 2), min(frame.shape[0], y + h + 2)
    if right <= left or bottom <= top:
        return None
    return frame[top:bottom, left:right].copy()


def _avatar(frame: np.ndarray, side: str, y: float, kind: str) -> np.ndarray | None:
    # A group nickname sits above the left bubble.  Right bubbles have no
    # nickname band and use their own avatar row directly.
    avatar_y = int(round(y - (21 if kind == "group" and side == "left" else 0)))
    x = _AVATAR_X[side]
    if avatar_y < 1 or avatar_y + 34 > frame.shape[0] or x + 31 > frame.shape[1]:
        return None
    return frame[avatar_y + 1 : avatar_y + 34, x : x + 31].copy()


def _visual_boxes(frame: np.ndarray, kind: str) -> list[tuple[str, tuple[int, int, int, int], np.ndarray, np.ndarray | None]]:
    from group_1859_once import boxes

    found = []
    for side in ("left", "right"):
        for box in boxes(frame, side == "right"):
            x, y, w, h = map(int, box)
            pixels = _crop(frame, (x, y, w, h))
            if pixels is None:
                continue
            found.append((side, (x, y, w, h), pixels, _avatar(frame, side, y, kind)))
    found.sort(key=lambda item: item[1][1])
    return found


def _long_right_box(frame: np.ndarray) -> tuple[int, int, int, int] | None:
    """Find one unusually tall green text bubble omitted by ``boxes``.

    The normal detector intentionally caps a bubble at 180px.  A long local
    manuscript can fill most of the transcript, so keep one separate crop for
    scroll continuity.  This detector is deliberately narrower than a normal
    bubble detector and never treats a left or media region as a candidate.
    """
    b, g, r = cv2.split(frame[80:770].astype(np.int16))
    mask = ((g - r > 70) & (g - b > 23) & (g > 135)).astype(np.uint8)
    try:
        parts = cv2.connectedComponentsWithStats(mask)[2][1:]
        candidates = []
        for x, y, w, h, area in parts:
            x, y, w, h, area = map(int, (x, y + 80, w, h, area))
            if not (30 <= w <= 242 and 180 < h <= 690 and 80 <= y
                    and y + h < 770 and abs(x + w - 294) <= 4
                    and area >= w * h * .52):
                continue
            candidates.append((x, y, w, h, area))
        if len(candidates) != 1:
            return None
        return candidates[0][:4]
    finally:
        mask.fill(0)
        b.fill(0)
        g.fill(0)
        r.fill(0)


def _long_bubble(frame: np.ndarray, rows, physical_height: float) -> _Bubble | None:
    box = _long_right_box(frame)
    if box is None:
        return None
    x, y, w, h = box
    pixels = _crop(frame, box)
    if pixels is None:
        return None
    bubble = _Bubble("right", float(y), box, pixels, _avatar(frame, "right", float(y), "dm"))
    return bubble


def _patch_match(first: np.ndarray | None, second: np.ndarray | None, *, threshold: float) -> bool:
    if first is None or second is None or not first.size or not second.size:
        return first is None and second is None
    if first.shape == second.shape and np.array_equal(first, second):
        return True
    a = cv2.resize(first, (32, 32), interpolation=cv2.INTER_AREA)
    b = cv2.resize(second, (32, 32), interpolation=cv2.INTER_AREA)
    try:
        return float(cv2.absdiff(a, b).mean()) <= threshold
    finally:
        a.fill(0)
        b.fill(0)


def _metadata(row):
    if not isinstance(row, (tuple, list)):
        return None, None, ""
    return (
        row[3] if len(row) > 3 else None,
        row[4] if len(row) > 4 else None,
        str(row[1]) if len(row) > 1 and row[1] is not None else "",
    )


def _same_metadata(old: _Bubble, new: _Bubble) -> bool:
    if old.speaker is not None and new.speaker is not None and old.speaker != new.speaker:
        return False
    if old.stamp is not None and new.stamp is not None and old.stamp != new.stamp:
        return False
    return True


def _visual_match(old: _Bubble, new: _Bubble) -> bool:
    if old.side != new.side:
        return False
    _, _, old_w, old_h = old.box
    _, _, new_w, new_h = new.box
    if abs(old_w - new_w) > 5 or abs(old_h - new_h) > 5:
        return False
    if not _patch_match(old.pixels, new.pixels, threshold=18.0):
        return False
    if old.avatar is not None and new.avatar is not None and not _patch_match(
        old.avatar, new.avatar, threshold=18.0
    ):
        return False
    return _same_metadata(old, new)


def _sequence_match(old: list[_Bubble], new: list[_Bubble], shift: float) -> bool:
    return bool(
        old
        and len(old) == len(new)
        and all(
            _visual_match(a, b) and abs(a.y - b.y - shift) <= MAX_Y_ERROR
            for a, b in zip(old, new)
        )
    )


class ScrollEvidence:
    """Keep one window's minimal native evidence and prove bottom additions."""

    def __init__(self, kind: str):
        if kind not in {"dm", "group"}:
            raise ValueError("kind must be dm or group")
        self.kind = kind
        self._previous: list[_Bubble] | None = None
        self._physical_height: float | None = None
        self._previous_long: _Bubble | None = None
        self._previous_message_rows: tuple = ()

    def clear(self):
        previous = self._previous or []
        for bubble in previous:
            bubble.pixels.fill(0)
            if bubble.avatar is not None:
                bubble.avatar.fill(0)
        self._previous = None
        self._physical_height = None
        if self._previous_long is not None:
            self._previous_long.pixels.fill(0)
            if self._previous_long.avatar is not None:
                self._previous_long.avatar.fill(0)
        self._previous_long = None
        self._previous_message_rows = ()

    def _replace(self, bubbles: list[_Bubble], physical_height: float):
        self.clear()
        self._previous = bubbles
        self._physical_height = physical_height

    @staticmethod
    def _clear_long(bubble: _Bubble | None) -> None:
        if bubble is None:
            return
        bubble.pixels.fill(0)
        if bubble.avatar is not None:
            bubble.avatar.fill(0)

    @staticmethod
    def _long_match(previous: _Bubble, current: _Bubble) -> tuple[bool, float]:
        if previous.side != "right" or current.side != "right":
            return False, 0.0
        x, old_y, old_w, old_h = previous.box
        nx, new_y, new_w, new_h = current.box
        top_shift = float(old_y - new_y)
        bottom_shift = float((old_y + old_h) - (new_y + new_h))
        clipped = old_y <= 82 and new_y <= 82
        shift = bottom_shift if clipped else top_shift
        if shift <= 8 or abs(x - nx) > 4 or abs(old_w - new_w) > 5:
            return False, shift
        if clipped:
            if old_h - new_h <= 8:
                return False, shift
        elif abs(bottom_shift - top_shift) > 12:
            return False, shift
        overlap = min(old_h, new_h, 260)
        if overlap < 160:
            return False, shift
        old_crop = previous.pixels[-overlap:]
        new_crop = current.pixels[-overlap:]
        try:
            matched = _patch_match(old_crop, new_crop, threshold=22.0)
            if matched:
                old_inner = old_crop[3:-3, 3:-3]
                new_inner = new_crop[3:-3, 3:-3]
                old_gray = cv2.cvtColor(old_inner, cv2.COLOR_BGR2GRAY)
                new_gray = cv2.cvtColor(new_inner, cv2.COLOR_BGR2GRAY)
                old_edges = cv2.Canny(old_gray, 40, 120)
                new_edges = cv2.Canny(new_gray, 40, 120)
                try:
                    matched = (np.count_nonzero(old_edges) >= 12 and
                               np.count_nonzero(new_edges) >= 12)
                finally:
                    old_edges.fill(0)
                    new_edges.fill(0)
                    old_gray.fill(0)
                    new_gray.fill(0)
        finally:
            old_crop = new_crop = None
        return matched, shift

    @staticmethod
    def _new_bottom_row(previous_rows: tuple, current_rows: tuple,
                        shift: float, long_bottom: float,
                        physical_height: float) -> bool:
        if not current_rows or current_rows[-1][0] != "left":
            return False
        row = current_rows[-1]
        if len(row) < 3 or not isinstance(row[1], str) or not row[1].strip():
            return False
        try:
            row_y = _canonical_from_physical(float(row[2]), physical_height)
            if row_y <= long_bottom - 20:
                return False
        except (TypeError, ValueError):
            return False
        # A previously visible left row must remain matchable after the same
        # scroll.  If it is matchable, this is a reflow/history frame, not an
        # arrival at the bottom.
        for old in previous_rows:
            if not isinstance(old, (tuple, list)) or len(old) < 3:
                continue
            if old[0] != row[0] or old[1] != row[1]:
                continue
            if len(old) > 3 and len(row) > 3 and old[3] != row[3]:
                continue
            try:
                old_y = _canonical_from_physical(float(old[2]), physical_height)
                if abs(old_y - row_y - shift) <= 12:
                    return False
            except (TypeError, ValueError):
                continue
        return True

    def _prove_long(self, current: _Bubble | None, rows: tuple,
                    physical_height: float) -> int | None:
        previous = self._previous_long
        if previous is None or current is None:
            return None
        matched, shift = self._long_match(previous, current)
        if not matched or previous.box[1] + previous.box[3] < 700:
            return None
        if not self._new_bottom_row(self._previous_message_rows, rows, shift,
                                    current.box[1] + current.box[3],
                                    physical_height):
            return None
        return 1

    def _attach_rows(self, bubbles, rows, physical_height):
        clean_rows = [row for row in rows if isinstance(row, (tuple, list)) and len(row) >= 3]
        for bubble in bubbles:
            matches = []
            for index,row in enumerate(clean_rows):
                if row[0] != bubble.side:
                    continue
                options = _row_candidates(row, self.kind, physical_height)
                if not options:
                    continue
                distance = min(abs(option - bubble.y) for option in options)
                if distance <= MAX_Y_ERROR + 3:
                    matches.append((distance, row,index))
            if not matches:
                continue
            matches.sort(key=lambda item: item[0])
            if len(matches) > 1 and abs(matches[0][0] - matches[1][0]) <= 1.0:
                bubble.row_ambiguous = True
                continue
            bubble.speaker, bubble.stamp, text = _metadata(matches[0][1])
            if text and text!="\ufffc":
                bubble.row_index=matches[0][2]

    def _build(self, frame: np.ndarray, rows, physical_height: float) -> list[_Bubble]:
        bubbles = [
            _Bubble(side, float(box[1]), box, pixels, avatar)
            for side, box, pixels, avatar in _visual_boxes(frame, self.kind)
        ]
        self._attach_rows(bubbles, rows, physical_height)
        return bubbles

    @staticmethod
    def _new_rows_are_verified(rows: list[_Bubble], row_count: int) -> bool:
        # A bottom addition must have a direction-bearing OCR row.  Missing or
        # ambiguous OCR is safe to hold, never a reason to infer a send.
        return bool(rows) and [b.row_index for b in rows]==list(range(row_count-len(rows),row_count))

    def _unchanged(self, current: list[_Bubble]) -> bool:
        previous = self._previous or []
        return bool(
            previous
            and len(previous) == len(current)
            and _sequence_match(previous, current, 0.0)
        )

    def _prove(self, current: list[_Bubble], row_count: int) -> int | None:
        previous = self._previous or []
        if not previous or not current:
            return None
        if self._unchanged(current):
            return 0

        candidates = []
        max_size = min(len(previous), len(current) - 1)
        for size in range(max_size, MIN_OVERLAP - 1, -1):
            old_tail = previous[-size:]
            for start in range(0, len(current) - size + 1):
                retained = current[start : start + size]
                shift = old_tail[-1].y - retained[-1].y
                if shift <= 8 or not _sequence_match(old_tail, retained, shift):
                    continue
                added = current[start + size :]
                if not self._new_rows_are_verified(added,row_count):
                    continue
                # The same native run must not occur at another old/current
                # location.  This rejects repeated bubbles and old echoes.
                old_hits = 0
                for old_start in range(len(previous) - size + 1):
                    old_segment = previous[old_start : old_start + size]
                    old_shift = old_segment[-1].y - retained[-1].y
                    if _sequence_match(old_segment, retained, old_shift):
                        old_hits += 1
                new_hits = 0
                for new_start in range(len(current) - size + 1):
                    new_segment = current[new_start : new_start + size]
                    new_shift = old_tail[-1].y - new_segment[-1].y
                    if _sequence_match(old_tail, new_segment, new_shift):
                        new_hits += 1
                if old_hits == 1 and new_hits == 1:
                    candidates.append((size, start, len(added)))
            if candidates:
                break
        if not candidates:
            return None
        if len(candidates) != 1:
            return None
        return candidates[0][2]

    def feed(self, frame, rows, physical_height) -> int | None:
        """Consume one verified canonical frame and return a safe addition count."""
        height = _finite_height(physical_height)
        if not isinstance(frame, np.ndarray) or frame.shape != FRAME_SHAPE or frame.dtype != np.uint8:
            return None
        if height is None:
            return None
        current_rows = tuple(rows or ())
        current = self._build(frame, current_rows, height)
        current_long = _long_bubble(frame, current_rows, height)
        if self._previous is None or self._physical_height != height:
            self._replace(current, height)
            self._previous_long = current_long
            self._previous_message_rows = current_rows
            return None
        result = self._prove(current,len(rows or ()))
        long_result = self._prove_long(current_long, current_rows, height)
        if result is None and long_result is not None:
            result = long_result
        # Every frame becomes the new baseline.  An ambiguous or backward view
        # cannot be replayed on the next poll, while a later fresh append can be
        # proved against the current visual state.
        self._replace(current, height)
        self._previous_long = current_long
        self._previous_message_rows = current_rows
        return result


__all__ = ["ScrollEvidence"]
