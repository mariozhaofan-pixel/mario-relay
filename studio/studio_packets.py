"""Native Weixin red packet cards in a selected detached chat."""
from __future__ import annotations

from contextlib import closing
import sqlite3
import time

import numpy as np
import win32gui
import win32process

import studio_capture as cap
import studio_fields as fields


def cards(target):
    result = fields._query(target, b"packets")
    return result.get("cards") if isinstance(result, dict) else None


def orange(bgr):
    b, g, r = bgr.transpose(2, 0, 1)
    return (r >= 195) & (g >= 79) & (g <= 202) & (r > g) & (r-g >= 38) & (g > b) & (g-b >= 43)


def frame_view(target, packet):
    m = packet.meta
    if (not m.get("valid") or (m["hwnd"], m["pid"], m["born_high"], m["born_low"]) !=
            (target.hwnd, target.pid, target.born_high, target.born_low) or
            (m["width"], m["height"]) != (target.client_width + 2, target.client_height + 1)):
        return None
    return np.frombuffer(packet.pixels, np.uint8).reshape(m["height"], m["width"], 3)[:-1, 1:-1]


def incoming(target, frame, card):
    """A native row spans the full chat. Verify which side holds the active envelope."""
    if card["done"] or card["mobile"] or frame is None:
        return None
    scale = cap.dpi_scale(target.client_width)
    y, h = card["y"], card["h"]
    if not (80*scale <= h <= 175*scale and y >= 73*scale and y+h <= target.client_height-90*scale):
        return None
    mask = orange(frame[y:y+h])
    width = target.client_width
    # Only the peer's bubble reaches the right-hand gutter. Our own ends before it.
    columns = np.flatnonzero(mask.sum(axis=0) >= round(36*scale))
    if len(columns) < width*.5 or columns[0] < width*.16 or columns[-1] < width*.84:
        return None
    stripes = np.flatnonzero(mask.sum(axis=1) > width*.46)
    if len(stripes) < round(45*scale):
        return None
    return int((columns[-1]+columns[0])//2), int(y+stripes[len(stripes)//2])


def thread_windows(thread):
    handles = set()
    def visit(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            handles.add(hwnd)
        return True
    win32gui.EnumThreadWindows(thread, visit, None)
    return handles


def click(hwnd, point):
    from studio_window_writer import dispatch
    import win32con
    x, y = point
    pos = (y << 16) | x
    dispatch(hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, pos)
    dispatch(hwnd, win32con.WM_LBUTTONUP, 0, pos)


def open_card(target, card, frame, active):
    point = incoming(target, frame, card)
    if not point or not active() or not cap.verify(target):
        return False
    if card not in (cards(target) or ()) or not active() or not cap.verify(target):
        return False
    click(target.hwnd, point)
    return True


def panel(target):
    result = fields._query(target, b"packet-panel")
    return result if isinstance(result, dict) and "visible" in result else None


def press(target, cover, action, active):
    """Only the verified packet's own native button can be acted on."""
    if action not in ("open", "close") or not active() or not cap.verify(target):
        return False
    current = panel(target)
    if not current or not current.get("visible") or current.get("id") != cover.get("id"):
        return False
    point = current.get(action)
    if not point or point != cover.get(action) or not active() or not cap.verify(target):
        return False
    click(target.hwnd, (point["x"], point["y"]))
    return True


def detail_window(target, hwnd):
    if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
        return False
    if win32process.GetWindowThreadProcessId(hwnd) != win32process.GetWindowThreadProcessId(target.hwnd):
        return False
    if win32gui.GetClassName(hwnd) != cap.WEIXIN_CLASS:
        return False
    result = fields._query(target, f"packet-detail {hwnd}".encode("ascii"))
    return isinstance(result, dict) and result.get("detail") is True


def close_detail(target, hwnd):
    import win32con
    if hwnd == target.hwnd or not cap.verify(target) or not detail_window(target, hwnd):
        return False
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    end = time.monotonic()+.9
    while time.monotonic()<end:
        if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
            return True
        time.sleep(.03)
    return False


def likely(frame):
    """Sparse in-memory check on changed WGC frames, before any native query."""
    if frame is None:
        return False
    width = frame.shape[1]
    sample = frame[74:-90:6, width//4:int(width*.88):8]
    return np.count_nonzero(orange(sample).sum(axis=1) > sample.shape[1]*.64) >= 5


def receipt(target, native):
    for row in cards(target) or ():
        if row["id"] == native:
            if row["claimed"]:
                return "claimed"
            if row["done"]:
                return "ended"
            if row["mobile"]:
                return "mobile"
    return ""


def settle(target, native, cover, thread, before, result):
    """Close only a cover we opened or a verified new detail in the same UI thread."""
    deadline = time.monotonic() + 5.5
    dismiss_at = time.monotonic() + (2.6 if result["pressed"] else 0)
    checked = set()
    current = None
    while time.monotonic() < deadline and cap.verify(target):
        for hwnd in thread_windows(thread) - before - checked:
            if not win32gui.IsWindow(hwnd) or win32gui.GetClassName(hwnd) != cap.WEIXIN_CLASS:
                continue
            if detail_window(target, hwnd):
                result["detail"] = True
                result["closed"] = close_detail(target, hwnd)
                checked.add(hwnd)
        current = panel(target)
        outcome = receipt(target, native)
        if outcome:
            result["outcome"] = outcome
        if current and not current["visible"]:
            if result["detail"] and result["outcome"]:
                break
            if not result["pressed"] or time.monotonic() >= dismiss_at:
                break
        if (current and current.get("id") == cover.get("id") and current.get("close")
                and time.monotonic() >= dismiss_at and not result.get("dismissed")):
            result["dismissed"] = press(target, current, "close", lambda: cap.verify(target))
        time.sleep(.07)
    result["coverClosed"] = bool(current and not current["visible"])
    if not result["outcome"]:
        result["outcome"] = "unconfirmed" if result["pressed"] else "unavailable"


def process(target, card, frame, active, result):
    """Open one exact incoming envelope. Never retry the claim button."""
    initial = panel(target)
    if not initial or initial["visible"] or not active():
        return
    thread, pid = win32process.GetWindowThreadProcessId(target.hwnd)
    if pid != target.pid:
        return
    before = thread_windows(thread)
    if not open_card(target, card, frame, active):
        return
    end = time.monotonic() + 2.5
    cover = None
    while time.monotonic()<end and cap.verify(target):
        current = panel(target)
        if current and current.get("cover"):
            cover = current
            result["opened"] = True
            if cover.get("open") or not active():
                break
        if not cover and receipt(target, card["id"]):
            break
        time.sleep(.045)
    try:
        if cover and cover.get("open") and active():
            result["pressed"] = press(target, cover, "open", active)
    finally:
        settle(target, card["id"], cover or {}, thread, before, result)


def ticket(target, native):
    return f"{target.born_high}.{target.born_low}.{native}"


def reserve(path, target, native, *, fresh=False):
    """Keep each occurrence of a recycled Weixin row in a separate receipt."""
    with closing(sqlite3.connect(path, timeout=.5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS studio_red_packets(
            scope TEXT NOT NULL, card TEXT NOT NULL, at REAL NOT NULL, opened INTEGER NOT NULL,
            pressed INTEGER NOT NULL, outcome TEXT NOT NULL, closed INTEGER NOT NULL,
            PRIMARY KEY(scope,card))""")
        base = ticket(target, native)
        last = db.execute("""SELECT card,outcome FROM studio_red_packets
            WHERE scope=? AND (card=? OR card GLOB ?) ORDER BY rowid DESC LIMIT 1""",
            (target.id, base, base+"#*")).fetchone()
        if last:
            if not fresh or last[1] not in ("claimed", "ended"):
                return None
            occurrence = int(last[0].partition("#")[2] or "1") + 1
            native = f"{native}#{occurrence}"
        db.execute("INSERT INTO studio_red_packets VALUES(?,?,?,0,0,'pending',0)",
                   (target.id, ticket(target,native), time.time()))
        return native


def finish(path, target, native, result):
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("""UPDATE studio_red_packets SET at=?,opened=?,pressed=?,outcome=?,closed=?
            WHERE scope=? AND card=? AND outcome='pending'""",
            (time.time(),int(result["opened"]),int(result["pressed"]),result["outcome"] or "unconfirmed",
             int(result["coverClosed"] and (not result["detail"] or result["closed"])),
             target.id,ticket(target,native)))


def summary(outcome, closed):
    status = {"claimed":"已领取","ended":"已领完或过期","mobile":"需在手机查看",
              "unavailable":"红包未能拆开","pending":"上次操作未确认"}.get(outcome,"领取未确认，不重试")
    if closed:
        return status + " · 已关窗"
    return status


def stats(path, scope):
    if not path:
        return {}
    with closing(sqlite3.connect(path, timeout=.5)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_red_packets'").fetchone():
            return {}
        last = db.execute("SELECT at,outcome,closed FROM studio_red_packets WHERE scope=? ORDER BY at DESC LIMIT 1",
                          (scope,)).fetchone()
        if not last:
            return {}
        total,opened,claimed = db.execute("""SELECT count(*),sum(opened),sum(outcome='claimed')
            FROM studio_red_packets WHERE scope=?""", (scope,)).fetchone()
    return dict(seen=total,opened=opened,claimed=claimed,missed=total-claimed,pending=0,
                at=last[0],lastStatus=summary(last[1],last[2]))


class Watch:
    """Frame-local evidence is discarded as soon as the card has been handled."""
    def __init__(self):
        self.known = set()
        self.ready = False
        self.counts = {}
        self.active = False

    def prime(self, target):
        found = cards(target)
        if found is not None:
            self.known = {row["id"] for row in found if not row["done"]}
            self.ready = True

    def candidates(self, target, packet, live):
        frame = frame_view(target, packet)
        if not self.ready or not live:
            if not self.ready:
                self.prime(target)
            return ()
        if frame is None:
            return ()
        # RecyclerListView assigns the same RuntimeId to different messages.
        # A baseline or handled card occupies a slot only while still present.
        if not likely(frame):
            self.known.clear()
            return ()
        found = cards(target)
        if found is None:
            return ()
        if self.known:
            self.known.intersection_update(row["id"] for row in found if not row["done"])
        fresh = []
        for card in found:
            if card["done"] or card["id"] in self.known:
                continue
            if incoming(target, frame, card):
                fresh.append(card)
        return fresh

    def run(self, target, packet, card, path, active):
        if not active() or card["done"] or card["id"] in self.known:
            return False
        receipt_id = reserve(path, target, card["id"], fresh=self.ready)
        self.known.add(card["id"])
        if receipt_id is None:
            return False
        self.active = True
        self.counts = dict(self.counts, pending=1, lastStatus="正在拆红包", at=time.time())
        result = dict(opened=False, pressed=False, outcome="", detail=False, closed=False, coverClosed=False)
        try:
            process(target, card, frame_view(target, packet), active, result)
        finally:
            self.active = False
            finish(path, target, receipt_id, result)
            self.counts = stats(path, target.id)
            if result["opened"] and (not result["coverClosed"] or (result["detail"] and not result["closed"])):
                self.counts["lastStatus"] += " · 关窗未确认"
        return True
