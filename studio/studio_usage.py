"""Local per-window billing. One row per provider request, never prompts or media."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import date
from decimal import Decimal
import json
import math
from pathlib import Path
import threading
import time
from types import SimpleNamespace


TICKS = 10_000_000_000
SERVICES = ("grok", "openlux")
COUNTS = ("chatPerMinute", "imagesPerMinute", "imagesPerDay")
MONEY = ("dailyUsd", "grokDailyUsd", "openluxDailyUsd", "imageUnitUsd")
DEFAULTS = dict.fromkeys(COUNTS + MONEY, 0)
_CURRENT = ContextVar("studio_usage", default=None)


class UsageLimit(Exception):
    def __init__(self, label):
        super().__init__(label)
        self.label = label


def _ticks(value):
    return int(Decimal(str(value)) * TICKS)


def _number(value):
    return type(value) in (int, float) and 0 <= value <= 1_000_000_000


def _count(value):
    return value if type(value) is int and value >= 0 else 0


def _limits(values):
    if not isinstance(values, dict) or values.keys() - DEFAULTS.keys():
        raise ValueError("限额字段无效")
    result = DEFAULTS.copy()
    for key, value in values.items():
        if value in (None, ""):
            value = 0
        if not _number(value):
            raise ValueError("限额须为非负数")
        if key in COUNTS:
            if int(value) != value:
                raise ValueError("次数和张数须为整数")
            result[key] = int(value)
        else:
            if Decimal(str(value)) * TICKS != _ticks(value):
                raise ValueError("金额最多保留十位小数")
            result[key] = _ticks(value) / TICKS
    return result


def _day(now):
    return date.fromtimestamp(now).isoformat()


def _details(usage):
    if not isinstance(usage, dict):
        usage = {}
    out = {}
    for key in ("input_tokens", "output_tokens", "cached_tokens", "total_tokens"):
        value = usage.get(key)
        if type(value) is int and value >= 0:
            out[key] = value
    nested = usage.get("input_tokens_details")
    if isinstance(nested, dict) and "cached_tokens" in nested:
        out["cached_tokens"] = _count(nested["cached_tokens"])
    if "total_tokens" not in out and "input_tokens" in out and "output_tokens" in out:
        out["total_tokens"] = out["input_tokens"] + out["output_tokens"]
    out["unknown_tokens"] = "total_tokens" not in out
    out["tokens"] = out.pop("total_tokens", 0)
    amount = usage.get("cost_in_usd_ticks")
    if type(amount) is int and amount >= 0:
        out["ticks"] = amount
    elif _number(usage.get("cost_usd")):
        out["ticks"] = _ticks(usage["cost_usd"])
    else:
        out["ticks"] = None
    return out


def _summary(counts):
    keys = ("calls", "turns", "tokens", "unknownTokens", "inputTokens", "outputTokens",
            "cachedTokens", "unknownCost", "estimatedCalls", "images", "pending",
            "missingInput", "missingOutput", "missingCache")
    return dict({key: counts[key] for key in keys}, usd=counts["ticks"] / TICKS,
                estimatedUsd=counts["estimated"] / TICKS)


@contextmanager
def usage_turn(ledger, target=None, job=None, *, active=None):
    """Bind inside a worker thread. A job keeps its turn through retries and tools."""
    if ledger is None:
        yield
        return
    binding = (ledger, target, job if job is not None else SimpleNamespace(), active)
    token = _CURRENT.set(binding)
    try:
        yield
    finally:
        _CURRENT.reset(token)


class _Charge:
    def __init__(self, ledger=None, row=None, provider=None, unit=0):
        self.tracked = ledger is not None
        self.ledger = ledger
        self.row = row
        self.provider = provider
        self.unit = unit

    def finish(self, usage, *, images=0, ms=None, received=True):
        if self.ledger is None:
            return
        row = self.row
        row.update(_details(usage))
        row["ms"] = _count(ms) if ms is not None else max(0, round((self.ledger.clock() - row["at"]) * 1000))
        row["images"] = max(row["images"], _count(images))
        if received and self.unit and row["ticks"] is None:
            row["estimated_ticks"] = self.unit * row["images"]
        self.ledger._finish(self.provider, row, self.unit)
        self.ledger = None


@contextmanager
def billable(provider, model, kind):
    binding = _CURRENT.get()
    if binding is None:
        yield _Charge()
        return
    ledger, target, job, active = binding
    scope = target.id if target else ""
    # Cost is available only after Grok responds. Serialize paid turns in this
    # window only when the owner has enabled a monetary cap.
    with ledger.budget_lock(scope, provider):
        if active and not active():
            raise UsageLimit("本次请求已结束")
        charge = ledger._begin(target, job, provider, model, kind)
        try:
            yield charge
        finally:
            # A timeout can still be billable. Count the attempt, never invent a fee.
            if charge.ledger is not None:
                charge.finish({}, received=False)


class UsageLedger:
    def __init__(self, live, *, clock=time.time):
        self.live = Path(live)
        self.clock = clock
        self.settings = self.live / "studio-usage-settings.json"
        self.paths = {p: self.live / (p + "-api-usage.jsonl") for p in SERVICES}
        self.paths["codex"] = self.live / "codex-cli-usage.jsonl"
        self.lock = threading.RLock()
        self.grok_locks = defaultdict(threading.Lock)
        self.daily = defaultdict(Counter)
        self.windows = {}
        self.recent = defaultdict(list)
        self.reserved = Counter()
        self.next_expiry = math.inf
        self.started = self.today = None
        self.version = 0
        self.warning = ""

    def _load(self, now):
        self.today = self.started = _day(now)
        try:
            data = json.loads(self.settings.read_text(encoding="utf-8"))
            self.started = date.fromisoformat(data["startedOn"]).isoformat()
            for scope, info in data["windows"].items():
                self.windows[scope] = dict(title=info["title"], kind=info["kind"],
                                           limits=_limits(info["limits"]))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            self.warning = "本机限额文件读取失败，请检查设置"
        for provider, path in self.paths.items():
            try:
                with path.open("r", encoding="utf-8", errors="replace") as stream:
                    for line in stream:
                        try:
                            row = json.loads(line)
                            day = date.fromisoformat(row["date"]).isoformat()
                            scope = row.get("scope") or ""
                            if not isinstance(scope, str):
                                raise ValueError()
                        except (ValueError, TypeError, KeyError, AttributeError):
                            self.warning = "本地用量日志有不完整记录，已跳过"
                            continue
                        counts = self.daily[day, scope, provider]
                        counts["calls"] += 1
                        turn = int(row.get("turn") is True)
                        counts["turns"] += turn
                        images = _count(row.get("images", int(row.get("kind") == "image")))
                        counts["images"] += images
                        self._add_cost(counts, row)
                        at = row.get("at")
                        if scope:
                            if scope not in self.windows:
                                self.windows[scope] = dict(title=scope, kind="unknown", limits=DEFAULTS.copy())
                            if type(at) in (int, float) and now - 60 < at <= now and (turn or (provider == "openlux" and images)):
                                self._minute(scope, provider, at)
            except FileNotFoundError:
                pass
            except OSError:
                self.warning = "本地用量日志读取失败，部分记录不可用"
        self.version += 1

    def _sync(self):
        now = self.clock()
        today = _day(now)
        if self.today is None:
            self._load(now)
        if today != self.today:
            self.today = today
            self.version += 1
        if now >= self.next_expiry:
            self.next_expiry = math.inf
            for key, times in list(self.recent.items()):
                valid = [at for at in times if at > now - 60]
                if valid:
                    self.recent[key] = valid
                    self.next_expiry = min(self.next_expiry, min(valid) + 60)
                else:
                    del self.recent[key]
            self.version += 1
        return now

    def _minute(self, scope, provider, now):
        self.recent[scope, provider].append(now)
        self.next_expiry = min(self.next_expiry, now + 60)

    @staticmethod
    def _add_cost(counts, row):
        for name, key in (("tokens", "tokens"), ("inputTokens", "input_tokens"),
                          ("outputTokens", "output_tokens"), ("cachedTokens", "cached_tokens")):
            counts[name] += _count(row.get(key))
        for name, key in (("missingInput", "input_tokens"), ("missingOutput", "output_tokens"),
                          ("missingCache", "cached_tokens")):
            if type(row.get(key)) is not int:
                counts[name] += 1
        if row.get("unknown_tokens", not row.get("tokens")):
            counts["unknownTokens"] += 1
        actual = row.get("ticks")
        if type(actual) is int and actual >= 0:
            counts["ticks"] += actual
        elif _count(row.get("estimated_ticks")):
            counts["ticks"] += row["estimated_ticks"]
            counts["estimated"] += row["estimated_ticks"]
            counts["estimatedCalls"] += 1
        else:
            counts["unknownCost"] += 1

    def _save(self, scope, info):
        windows = {**self.windows, scope: info}
        temp = self.settings.with_suffix(".tmp")
        temp.write_text(json.dumps(dict(startedOn=self.started, windows=windows),
                                   ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        temp.replace(self.settings)
        self.windows = windows
        self.version += 1

    def set_limits(self, scope, values, windows=()):
        with self.lock:
            self._sync()
            if not isinstance(scope, str) or not scope:
                raise ValueError("请选择窗口")
            target = next((w for w in windows if w["id"] == scope), self.windows.get(scope))
            if not target:
                raise ValueError("请选择本机已记录的窗口")
            if not isinstance(values, dict):
                raise ValueError("请填写限额")
            limits = _limits({**self.windows.get(scope, {}).get("limits", {}), **values})
            info = dict(title=target["title"], kind=target["kind"], limits=limits)
            if self.windows.get(scope) != info:
                self._save(scope, info)
            return dict(limits)

    def budget_lock(self, scope, provider):
        with self.lock:
            self._sync()
            limits = self.windows.get(scope, {}).get("limits", DEFAULTS)
            if provider == "grok" and (limits["dailyUsd"] or limits["grokDailyUsd"]):
                return self.grok_locks[scope]
            return nullcontext()

    def _quota(self, scope, now):
        limits = self.windows.get(scope, {}).get("limits", DEFAULTS)
        grok = self.daily.get((self.today, scope, "grok"), Counter())
        lux = self.daily.get((self.today, scope, "openlux"), Counter())
        chat = (*self.recent.get((scope, "grok"), ()),
                *self.recent.get((scope, "codex"), ()))
        pics = self.recent.get((scope, "openlux"), ())
        costs = grok["ticks"] + lux["ticks"]
        reserved = self.reserved[self.today, scope]
        unit = _ticks(limits["imageUnitUsd"])
        total = _ticks(limits["dailyUsd"])
        gmax = _ticks(limits["grokDailyUsd"])
        imax = _ticks(limits["openluxDailyUsd"])
        reasons = {}
        resets = []
        if total and costs + reserved >= total:
            reasons["both"] = "今日合计金额已达上限"
        if gmax and grok["ticks"] >= gmax:
            reasons["grok"] = "Grok 今日金额已达上限"
        if imax and lux["ticks"] + reserved >= imax:
            reasons["openlux"] = "OpenLux 今日金额已达上限"
        elif (total or imax) and not unit:
            reasons["openlux"] = "请先设置 OpenLux 每张预算"
        elif (total and costs + reserved + unit > total) or (imax and lux["ticks"] + reserved + unit > imax):
            reasons["openlux"] = "剩余预算不足一张图"
        if limits["imagesPerDay"] and lux["images"] >= limits["imagesPerDay"]:
            reasons["images"] = "今日生图张数已达上限"
        for key, times, name, label in (("chat", chat, "chatPerMinute", "每分钟对话已达上限"),
                                         ("pics", pics, "imagesPerMinute", "每分钟生图已达上限")):
            if limits[name] and len(times) >= limits[name]:
                reasons[key] = label
                resets.append(sorted(times)[-limits[name]] + 60)
        return dict(chatMinute=len(chat), imagesMinute=len(pics), imagesDay=lux["images"],
                    spentUsd=costs / TICKS, reservedUsd=reserved / TICKS,
                    blocked=list(reasons.values()),
                    resetIn=max(0, math.ceil(min(resets) - now)) if resets else 0), reasons

    def _begin(self, target, job, provider, model, kind):
        with self.lock:
            now = self._sync()
            scope = target.id if target else ""
            if scope and scope not in self.windows:
                info = dict(title=target.title, kind=target.kind, limits=DEFAULTS.copy())
                try:
                    self._save(scope, info)
                except OSError:
                    self.windows[scope] = info
                    self.warning = "窗口名称暂未保存"
            first = provider in ("grok", "codex") and not getattr(job, "usage_started", False)
            images = int(provider == "openlux")
            limits = self.windows.get(scope, {}).get("limits", DEFAULTS)
            if scope and any(limits.values()):
                _, reasons = self._quota(scope, now)
                checks = ["both"]
                if provider in SERVICES:
                    checks.append(provider)
                if first and provider in ("grok", "codex"):
                    checks.append("chat")
                if images:
                    checks.extend(("images", "pics"))
                for key in checks:
                    if key in reasons:
                        raise UsageLimit(reasons[key])
            unit = _ticks(limits["imageUnitUsd"]) if images else 0
            if first:
                job.usage_started = True
            if scope and (first or images):
                self._minute(scope, provider, now)
            row = dict(date=self.today, at=now, scope=scope, kind=kind, model=model, turn=first, images=images)
            counts = self.daily[self.today, scope, provider]
            counts.update(calls=1, pending=1, turns=int(first), images=images)
            if unit:
                self.reserved[self.today, scope] += unit
            self.version += 1
            return _Charge(self, row, provider, unit)

    def _finish(self, provider, row, unit):
        with self.lock:
            key = row["date"], row["scope"]
            counts = self.daily[*key, provider]
            counts["pending"] -= 1
            if provider == "grok":
                counts["images"] += row["images"]
            if unit:
                self.reserved[key] -= unit
                if not self.reserved[key]:
                    del self.reserved[key]
            self._add_cost(counts, row)
            self.version += 1
            try:
                with self.paths[provider].open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row, separators=(",", ":")) + "\n")
            except OSError:
                self.warning = "用量写入失败，部分数据仅保存在内存中"

    def state(self):
        with self.lock:
            now = self._sync()
            quotas = {scope: self._quota(scope, now)[0] for scope, info in self.windows.items()
                      if any(info["limits"][k] for k in COUNTS + MONEY[:-1])}
            return self.today, self.version, quotas

    def report(self, day=None, windows=()):
        with self.lock:
            now = self._sync()
            if day is None:
                day = self.today
            if not isinstance(day, str) or len(day) != 10 or date.fromisoformat(day).isoformat() != day:
                raise ValueError("日期无效")
            seen = {w["id"]: w for w in windows}
            for scope, info in self.windows.items():
                seen.setdefault(scope, dict(id=scope, title=info["title"], kind=info["kind"], selected=False))
            totals = {p: Counter() for p in SERVICES}
            def breakdown(scope):
                out = {}
                for provider in SERVICES:
                    counts = self.daily.get((day, scope, provider), Counter())
                    totals[provider].update(counts)
                    out[provider] = _summary(counts)
                codex = self.daily.get((day, scope, "codex"), Counter())
                if codex.get("calls", 0):
                    totals.setdefault("codex", Counter()).update(codex)
                    out["codex"] = _summary(codex)
                return out
            unattributed = breakdown("")
            rows = []
            for scope, w in seen.items():
                limits = self.windows.get(scope, {}).get("limits", DEFAULTS)
                rows.append(dict(id=scope, title=w["title"], kind=w["kind"], selected=w["selected"],
                                 **breakdown(scope), limits=dict(limits), quota=self._quota(scope, now)[0]))
            return dict(date=day, today=self.today, startedOn=self.started, version=self.version,
                        windows=rows, totals={p: _summary(totals[p]) for p in totals},
                        unattributed=unattributed, warning=self.warning)
