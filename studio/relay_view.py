"""Pure frame and OCR geometry helpers for an optional Weixin editor bridge.

The functions accept caller-owned frames and never persist pixels or OCR text.
Windows capture and window identity remain outside this public helper module.
"""
from __future__ import annotations

import unicodedata

try:
    import cv2
    import numpy as np
except ImportError:  # pragma: no cover
    cv2 = None
    np = None


class Halt(Exception):
    """A local proof did not hold."""


def _need_image():
    if cv2 is None or np is None:
        raise RuntimeError("install numpy and opencv-python for frame inspection")


def empty(frame):
    _need_image()
    return (np.median(frame[769:774, 125:340], axis=(1, 2)).max() >= 37 and
            np.median(frame[899:904, 125:340], axis=(1, 2)).max() >= 42 and
            frame[780:861, 24:342].max() < 122 and
            frame[873:888, 300:336, 1].max() < 188)


def unchanged(a, b):
    _need_image()
    if a.shape != b.shape:
        return False
    return int(np.count_nonzero(cv2.absdiff(a, b) > 26)) < 36


def bubbles(frame, right):
    _need_image()
    b, g, r = cv2.split(frame[80:770].astype(np.int16))
    if right:
        mask = (g - r > 70) & (g - b > 23) & (g > 135)
    else:
        mask = ((g >= 39) & (g <= 89) & (abs(g - b) <= 7) & (abs(g - r) <= 7))
    stats = cv2.connectedComponentsWithStats(mask.astype(np.uint8))[2][1:]
    found = []
    for x, y, w, h, area in stats:
        x, y, w, h, area = map(int, (x, y + 80, w, h, area))
        if not (31 <= w <= 239 and 31 <= h <= 320 and area >= w * h * .55 and
                y > 81 and y + h < 769):
            continue
        anchor = x + w if right else x
        if abs(anchor - (293 if right else 69)) > 3:
            continue
        start = 303 if right else 23
        if frame[y:y + 36, start:start + 36].std() < 12:
            continue
        found.append((x, y, w, h))
    return tuple(found)


def avatars(frame, side):
    _need_image()
    x = 23 if side == "left" else 303
    roi = frame[80:770, x + 2:x + 34].astype(np.int16)
    rows = (np.abs(roi - 30).max(2) > 15).sum(1) >= 8
    bounds = np.flatnonzero(np.diff(np.r_[False, rows, False].astype(int))).reshape(-1, 2)
    return [int(80 + y) for y, end in bounds if 31 <= end - y <= 39 and end < 688 and y > 1]


def latest(frame):
    rows = [(y, side) for side in ("left", "right") for y in avatars(frame, side)]
    return max(rows) if rows else None


def row_positions(frame):
    return sorted((y, side) for side in ("left", "right") for y in avatars(frame, side))


def aligned_row(before, old, after, current):
    _need_image()
    height = min(old - 82, current - 82, 100)
    if height < 25:
        return False
    a = before[old - height:old + 36, 13:346]
    b = after[current - height:current + 36, 13:346]
    if unchanged(a, b):
        return True
    if old == current or a.std() < 8 or b.std() < 8:
        return False
    la, lb = cv2.GaussianBlur(a, (5, 5), 1), cv2.GaussianBlur(b, (5, 5), 1)
    return (cv2.matchTemplate(la, lb, cv2.TM_CCOEFF_NORMED)[0, 0] >= .985 and
            cv2.matchTemplate(la[-36:, 55:281], lb[-36:, 55:281], cv2.TM_CCOEFF_NORMED)[0, 0] >= .985)


def added_rows(before, after):
    """Return a unique appended geometry or ``None`` for ambiguity."""
    _need_image()
    if unchanged(before[81:768, 12:347], after[81:768, 12:347]):
        return []
    prior = latest(before)
    if not prior:
        return None
    old, side = prior
    rows = row_positions(after)
    matches = [(index, y, current_side) for index, (y, current_side) in enumerate(rows)
               if current_side == side and y <= old + 1 and aligned_row(before, old, after, y)]
    if len(matches) != 1:
        return None
    index, _, _ = matches[0]
    if index + 1 == len(rows):
        return []
    for (previous, _), (y, current_side) in zip(rows[index:], rows[index + 1:]):
        if not 137 <= y <= 726 or y - previous < 47:
            return None
    return rows[index + 1:]


def read_line(ocr, patch):
    if patch is None or not getattr(patch, "size", 0):
        return ""
    rows = ocr(patch, use_det=False, use_cls=False)[0]
    if not rows or len(rows) != 1 or float(rows[0][1]) < .88:
        return ""
    return str(rows[0][0]).strip()


def lines(ocr, patch, bright, margin):
    _need_image()
    ink = patch.min(2) > 135 if bright else patch[:, :, 1] < 148
    rows = np.flatnonzero(ink.any(1))
    if not len(rows):
        return ""
    groups = np.split(rows, np.flatnonzero(np.diff(rows) >= 5) + 1)
    if len(groups) > 16:
        return ""
    result = []
    for band in groups:
        if len(band) < 4 or np.ptp(band) > 23:
            return ""
        cols = np.flatnonzero(ink[band].any(0))
        piece = patch[max(0, band[0] - margin):band[-1] + 1 + margin,
                      max(0, cols[0] - margin):cols[-1] + 1 + margin]
        line = read_line(ocr, piece)
        if not line:
            return ""
        result.append(line)
    return "".join(result)


def bubble_text(ocr, frame, rect, side):
    x, y, w, h = rect
    if not 31 <= h <= 320:
        return ""
    texts = []
    for margin in (7, 8):
        a = x + margin + (4 if side == "left" else 0)
        b = x + w - margin - (4 if side == "right" else 0)
        if h <= 42:
            texts.append(read_line(ocr, frame[y + margin:y + h - margin, a:b]))
        else:
            texts.append(lines(ocr, frame[y + 4:y + h - 4, a:b], side == "left", margin - 4))
    return texts[0] if texts[0] and texts[0].replace(" ", "") == texts[1].replace(" ", "") else ""


def echo_text_status(ocr, frame, rect, expected):
    def normalize(value):
        return unicodedata.normalize("NFC", value).translate(
            str.maketrans("，！？：；（）", ",!?:;()") ).replace(" ", "")
    want = normalize(expected)
    if not want:
        return "TEXT_UNVERIFIED"
    x, y, w, h = rect
    if h > 42:
        return "MATCH" if normalize(bubble_text(ocr, frame, rect, "right")) == want else "TEXT_UNVERIFIED"
    seen = []
    for margin in (7, 8, 5, 6):
        observed = normalize(read_line(ocr, frame[y + margin:y + h - margin,
                                                  x + margin:x + w - 4 - margin]))
        if observed:
            seen.append(observed)
        if seen.count(want) >= 2:
            return "MATCH"
    glyphs = str.maketrans({"I": "l", "1": "l", "|": "l"})
    if any(item != want and item.translate(glyphs) == want.translate(glyphs) for item in seen):
        return "TEXT_GLYPH_AMBIGUOUS"
    if want in seen:
        return "TEXT_SINGLE_CROP"
    return "TEXT_UNVERIFIED" if seen else "TEXT_LOW_CONFIDENCE"


def echo_matches(ocr, frame, rect, expected):
    return echo_text_status(ocr, frame, rect, expected) == "MATCH"


def editor_top(frame):
    _need_image()
    band = frame[475:776, 24:338, :].astype(np.int16)
    border = ((band.min(2) >= 36) & (band.max(2) <= 75) & (np.ptp(band, axis=2) < 8)).mean(1)
    hits = np.flatnonzero(border > .95)
    return 475 + int(hits[-1]) if len(hits) else 771


def preview(frame, draft, ocr):
    _need_image()
    if frame[873:888, 300:336, 1].max() < 192 or getattr(draft, "kind", None) != "text":
        return False
    region = frame[editor_top(frame) + 7:862, 21:340]
    y, x = np.where(region.min(2) > 137)
    if not len(x):
        return False
    if np.ptp(y) > 22:
        return lines(ocr, region, True, 4).replace(" ", "") == draft.text.replace(" ", "")
    patch = region[max(0, y.min() - 4):y.max() + 5, :min(319, x.max() + 5)]
    return read_line(ocr, patch).replace(" ", "") == draft.text.replace(" ", "")
