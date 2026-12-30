"""Public, stateless semantic echo proof.

The module name is kept for compatibility with the optional WGC adapter. The
public version contains no grant, account, title, receipt or sender process.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from group_1859_once import boxes
from relay_view import empty, echo_text_status, unchanged


def _normal(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or "")).translate(
        str.maketrans("，。！？：；、", ",.!?:;,"))).strip()


def _match(a, b, minimum=12):
    left, right = _normal(a), _normal(b)
    if left == right:
        return True
    return (min(len(left), len(right)) >= minimum and abs(len(left) - len(right)) <= 3 and
            SequenceMatcher(None, left, right, autojunk=False).ratio() >= .94)


def _text_boxes(frame):
    result = []
    for side in ("left", "right"):
        for rect in boxes(frame, side == "right"):
            result.append((rect[1] - (21 if side == "left" else 0), side, rect))
    return sorted(result, key=lambda item: item[0])


def _text_signature(source, row, current, other):
    y, side, (x, ya, w, h) = row
    t, s, (X, yb, W, H) = other
    if side != s or abs(y - t) > 3 or abs(x - X) > 2 or abs(w - W) > 3 or abs(h - H) > 3:
        return False
    a = source[ya + 4:ya + h - 4, x + 5:x + w - 5]
    b = current[yb + 4:yb + H - 4, X + 5:X + W - 5]
    return bool(a.size and b.size and a.shape == b.shape and unchanged(a, b))


def _appended(source, current):
    old, new = _text_boxes(source), _text_boxes(current)
    if not old or not new:
        return None
    if len(old) == len(new) and all(_text_signature(source, a, current, b) for a, b in zip(old, new)):
        return []
    for count in range(1, min(len(old), len(new) - 1) + 1):
        prior, retained = old[-count:], new[:count]
        shift = prior[-1][0] - retained[-1][0]
        if shift < -2 or not all(abs(a[0] - b[0] - shift) <= 3 and
                                 _text_signature(source, a, current, b)
                                 for a, b in zip(prior, retained)):
            continue
        return [(item[0], item[1]) for item in new[count:]]
    return None


def semantic_echo_status(source, current, text, ocr):
    """Classify the newest outgoing bubble without approving ambiguity."""
    if not empty(current):
        return "EDITOR_BUSY"
    old, new = _text_boxes(source), _text_boxes(current)
    rights = [(index, row) for index, row in enumerate(new) if row[1] == "right"]
    if not old or not rights:
        return "DIRECTION"
    index, candidate = rights[-1]
    x, y, w, h = candidate[2]
    if current[y:y + h, max(0, x - 34):x - 5].max() > 105:
        return "STATUS_ICON"
    added = _appended(source, current)
    proven = bool(added and sum(side == "right" for _, side in added) == 1 and
                  any(side == "right" and abs(top - y) <= 4 for top, side in added))
    if not proven:
        anchor = old[-1]
        matches = [row for row in new[:index] if anchor[0] - row[0] >= -2 and
                   _text_signature(source, anchor, current, row)]
        if len(matches) != 1:
            return "ALIGNMENT"
    return echo_text_status(ocr, current, candidate[2], text)


def semantic_echo(source, current, text, ocr):
    return semantic_echo_status(source, current, text, ocr) == "MATCH"
