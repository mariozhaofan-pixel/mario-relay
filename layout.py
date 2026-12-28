"""Pure geometry preview and short-lived in-memory contexts. No OS or transport.

Caller supplies independently verified UI anchors every time. An empty/ambiguous
observation is represented by None. Times are seconds on one monotonic clock.
No window is moved and no conversation is opened by this module.
"""
from collections import deque
from dataclasses import dataclass, field
from math import isfinite
from threading import RLock
from time import monotonic
from uuid import UUID


def plan(area, dpi, count, *, min_width=300, min_height=560, max_width=460, gap=8):
    """Return centered portrait (x,y,width,height) tuples, one horizontal row.

    The monitor work area and output are physical pixels. The other dimensions
    are configurable layout assumptions in 96-DPI units, not measured app limits.
    """
    if type(count) is not int or not 3 <= count <= 6:
        raise ValueError("預覽只支援 3 至 6 個獨立視窗")
    if not isinstance(area, (tuple, list)) or len(area) != 4 or any(type(v) is not int for v in area):
        raise ValueError("工作區須為整數 x, y, width, height")
    x, y, width, height = area
    if any(type(v) is not int or v <= 0 for v in (dpi, width, height, min_width, min_height, max_width)):
        raise ValueError("工作區尺寸、DPI 和視窗尺寸須為正整數")
    if type(gap) is not int or gap < 0 or max_width < min_width:
        raise ValueError("視窗間距或寬度限制不相容")

    def px(v):
        return (v * dpi + 95) // 96

    low, high, gutter = px(min_width), px(max_width), px(gap)
    need_w = count * low + (count - 1) * gutter
    need_h = max(px(min_height), low + 1)
    errors = []
    if width < need_w:
        errors.append(f"工作區寬度不足，至少 {need_w} px，實有 {width} px")
    if height < need_h:
        errors.append(f"直向視窗高度不足，至少 {need_h} px，實有 {height} px")
    if errors:
        raise ValueError("。".join(errors))
    free = width - (count - 1) * gutter
    tile = min(free // count, high, height - 1)
    left = x + (free - count * tile) // 2
    return tuple((left + i * (tile + gutter), y, tile, height) for i in range(count))


class Rejected(ValueError):
    """No event or context should be used after this operation fails."""


@dataclass(frozen=True, repr=False)
class Binding:
    account: str
    scope: str
    session: str
    hwnd: int
    pid: int
    runtime_id: tuple
    desktop: UUID

    def __post_init__(self):
        for value in (self.account, self.scope, self.session):
            if type(value) is not str or not value or value.strip() != value:
                raise Rejected("missing identity")
        if any(type(v) is not int or v <= 0 for v in (self.hwnd, self.pid)):
            raise Rejected("missing process or window")
        rid = self.runtime_id
        if type(rid) is not tuple or not rid or any(type(v) is not int for v in rid):
            raise Rejected("missing runtime ID")
        if type(self.desktop) is str:
            try:
                object.__setattr__(self, "desktop", UUID(self.desktop))
            except ValueError:
                raise Rejected("unknown desktop") from None
        if type(self.desktop) is not UUID or self.desktop.int == 0:
            raise Rejected("unknown desktop")

    def overlaps(self, other):
        # A window or a session cannot belong to two lanes. One PID may
        # legitimately host several different independently verified windows.
        return (self.hwnd == other.hwnd or self.runtime_id == other.runtime_id or
                (self.account, self.scope, self.session) ==
                (other.account, other.scope, other.session))


@dataclass(frozen=True)
class Event:
    key: str = field(repr=False)
    at: float
    text: str = field(repr=False)
    direction: str = "incoming"


@dataclass(frozen=True, eq=False, repr=False)
class Ticket:
    slot: int
    binding: Binding
    since: float


class _Lane:
    def __init__(self, ticket, capacity):
        self.ticket = ticket
        self.events = deque(maxlen=capacity)
        self.seen = {}
        self.watermark = ticket.since


def _time(value):
    return type(value) in (int, float) and isfinite(value)


class ContextRing:
    """At most six independent, revocable contexts. Never a send authority.

    Push verified incoming messages or confirmed outgoing echoes only.
    Direction must be proved by the caller. Recheck anchors before any action.
    Call expire() on idle ticks to discard expired data even when silent.
    """
    def __init__(self, *, capacity=12, limit=3, window=600, fresh=15, clock=monotonic):
        if (type(capacity) is not int or type(limit) is not int or not 1 <= limit <= capacity <= 64
                or not _time(fresh) or not _time(window) or not 0 < fresh <= window <= 3600):
            raise Rejected("invalid limits")
        self._capacity, self._limit = capacity, limit
        self._window, self._fresh, self._clock = window, fresh, clock
        self._lanes = {}
        self._lock = RLock()
        self._stopped = False
        self._last = float("-inf")

    def expire(self):
        with self._lock:
            now = self._clock()
            if self._stopped or not _time(now) or now < self._last:
                self.stop()
                raise Rejected("stopped or clock invalid")
            self._last = now
            for lane in self._lanes.values():
                while lane.events and lane.events[0].at < now - self._window:
                    lane.events.popleft()
                while lane.seen:
                    first = next(iter(lane.seen))
                    if lane.seen[first] >= now - self._window:
                        break
                    del lane.seen[first]
            return now

    def bind(self, slot, observed):
        with self._lock:
            now = self.expire()
            if type(slot) is not int or not 0 <= slot < 6:
                raise Rejected("invalid slot")
            if type(observed) is not Binding:
                self._lanes.pop(slot, None)
                raise Rejected("unknown identity")
            conflicts = [i for i, lane in self._lanes.items()
                         if i == slot or observed.overlaps(lane.ticket.binding)]
            if conflicts:
                for i in conflicts:
                    del self._lanes[i]
                raise Rejected("duplicate or replaced binding revoked")
            ticket = Ticket(slot, observed, now)
            self._lanes[slot] = _Lane(ticket, self._capacity)
            return ticket

    def _verify(self, ticket, observed):
        now = self.expire()
        lane = self._lanes.get(ticket.slot) if type(ticket) is Ticket else None
        if lane is None or lane.ticket is not ticket:
            raise Rejected("stale ticket")
        if type(observed) is not Binding or observed != ticket.binding:
            del self._lanes[ticket.slot]
            raise Rejected("identity changed, binding revoked")
        return lane, now

    def push(self, ticket, observed, event):
        with self._lock:
            lane, now = self._verify(ticket, observed)
            if (type(event) is not Event or type(event.key) is not str or not event.key.strip()
                    or len(event.key) > 256 or type(event.text) is not str or not event.text.strip()
                    or len(event.text) > 512 or event.direction not in ("incoming", "outgoing")):
                raise Rejected("invalid event or direction")
            if (not _time(event.at) or not lane.watermark < event.at <= now
                    or now - event.at > self._fresh or event.key in lane.seen):
                raise Rejected("old, duplicate, unordered or future event")
            if len(lane.seen) >= 4096:
                del self._lanes[ticket.slot]
                raise Rejected("deduplication full, binding revoked")
            lane.events.append(event)
            lane.seen[event.key] = lane.watermark = event.at

    def before(self, ticket, observed, cutoff):
        with self._lock:
            lane, now = self._verify(ticket, observed)
            if not _time(cutoff) or not ticket.since < cutoff <= now or now - cutoff > self._fresh:
                raise Rejected("invalid or stale cutoff")
            return tuple(e for e in lane.events if e.at < cutoff)[-self._limit:]

    def revoke(self, ticket):
        with self._lock:
            lane = self._lanes.get(ticket.slot) if type(ticket) is Ticket else None
            if lane is not None and lane.ticket is ticket:
                del self._lanes[ticket.slot]

    def stop(self):
        with self._lock:
            self._stopped = True
            self._lanes.clear()
