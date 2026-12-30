"""Match native Weixin file items to their own incoming bubble, in memory."""
from __future__ import annotations

import re
from pathlib import PureWindowsPath

from studio_media import row_y


class FileCard(str):
    """A transcript label that cannot be produced just by typing a filename."""
    def __new__(cls, name, size=""):
        obj = super().__new__(cls, "[文件] " + name)
        obj.name = name
        obj.size = size
        return obj


_SIZE = re.compile(r"(?<![\w.])(\d+(?:[.]\d+)?)\s*(字节|[KMG]?i?B)(?![a-z])", re.I)
_PREFIX = re.compile(r"^(?:\[(?:文件|file)\]|【文件】|(?:文件名?|file)\s*[:：])\s*", re.I)


def valid_name(name):
    return (isinstance(name, str) and 1 <= len(name) <= 240
            and name == name.strip(" .") and not re.search(r'[\x00-\x1f:/\\*?"<>|]', name)
            and PureWindowsPath(name).suffix and PureWindowsPath(name).name == name
            and not PureWindowsPath(name).is_reserved())


def parse_card(item, nearby=()):
    """Use only file-item fields. A nearby OCR line can fill a generic file label."""
    if item.get("file") is not True:
        return None
    parts = [item.get("text", ""), *(item.get("parts") or ())]
    lines = [line.strip() for part in parts if isinstance(part, str)
             for line in part.splitlines() if line.strip()]
    def names(values):
        found = {}
        for line in values:
            name = _PREFIX.sub("", line.strip())
            if _SIZE.fullmatch(name):
                continue
            name = re.sub(r"\s+\d+(?:\.\d+)?\s*(?:字节|[KMG]?i?B)$", "", name, flags=re.I)
            if valid_name(name) and re.search(r"\.[a-z0-9]{1,12}$", name, re.I):
                found[name.casefold()] = name
        return list(found.values())
    filenames = names(lines)
    if not filenames and all(line.casefold() in ("文件", "[文件]", "file", "[file]") or
                             _SIZE.fullmatch(line) for line in lines):
        filenames = names(nearby)
    if len(filenames) != 1:
        return None
    name = filenames[0]
    size = next((m[0] for line in lines + list(nearby) if
                 (m := _SIZE.search(line.replace(name, "")))), "")
    return FileCard(name, size)


def match_file_rows(target, rows, items, frame, labels):
    """A native file class plus the left avatar establishes incoming direction."""
    from studio_visual_inbox import _left_avatar_rows
    left = _left_avatar_rows(frame)
    right = _left_avatar_rows(frame[:, ::-1])
    from studio_capture import dpi_scale
    scale = 1.25 / dpi_scale(target.client_width)
    height = round((target.client_height + 1) * scale)
    out = list(rows)
    for item in items:
        if not item.get("file"):
            continue
        top = item["y"] * scale - 100
        bottom = top + (item.get("h") or (108 if target.kind == "group" else 86)) * scale
        later = [r["y"] * scale - 100 for r in items if r["y"] > item["y"]]
        if later:
            bottom = min(bottom, min(later))
        def matches(avatar):
            return abs(row_y(avatar, height) - (top + 22.5)) <= 13
        avatars = [y for y in left if matches(y)]
        outgoing = [y for y in right if matches(y)]
        if not avatars and len(outgoing) == 1:
            # A gray outgoing document can look like inbound text to the OCR classifier.
            out = [("right", r[1], r[2], None, *r[4:]) if top <= r[2] < bottom and r[0] == "left"
                   else r for r in out]
            continue
        if len(avatars) != 1 or outgoing:
            continue
        avatar = avatars[0]
        band = [r for r in out if top <= r[2] < bottom]
        if any(r[0] == "right" for r in band):
            continue
        card = parse_card(item, [r[1] for r in band])
        if card is None:
            continue
        speaker = None
        if target.kind == "group":
            speakers = {s for y,s in labels or () if abs(y - row_y(avatar-8, height)) <= 9}
            speakers.update(r[3] for r in band if len(r)>3 and r[3])
            if len(speakers) != 1:
                continue
            speaker, = speakers
        stamp = next((r[4] for r in band if len(r)>4 and r[4]), None)
        y = row_y(avatar + (21 if target.kind == "group" else 0), height)
        out = [r for r in out if not top <= r[2] < bottom]
        out.append(("left", card, y, speaker, stamp))
    return sorted(out, key=lambda r:r[2])
