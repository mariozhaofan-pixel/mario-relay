"""Resolve verified incoming Weixin document cards for one model turn."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
import sqlite3
import time

from knowledge.privacy import redact
from studio_attachment_text import MAX_RAW_BYTES, SUPPORTED_SUFFIXES, extract_document
from studio_file_cards import FileCard, valid_name


@dataclass(frozen=True, repr=False)
class Receipt:
    card: FileCard
    at: float
    stamp: float | None


class FileInbox:
    """Only card metadata survives a turn. Each Channel owns its own inbox."""
    def __init__(self):
        self.clear()

    def clear(self):
        self.recent = {}

    def select(self, kind, rows, request, *, now=None):
        now = time.time() if now is None else now
        speaker = "dm" if kind == "dm" else (request[3] if len(request) > 3 else None)
        if not speaker or request[0] != "left":
            return ()
        end = next((i for i in range(len(rows)-1, -1, -1) if rows[i] is request), None)
        if end is None:
            return ()
        self.recent = {s: (refs, turns) for s, (refs, turns) in self.recent.items()
                       if now - refs[-1].at < 3600 and turns < 4}
        previous, turns = self.recent.get(speaker, ((), 0))
        refs = [r for r in previous if now - (r.stamp or r.at) < 3600]
        fresh = False
        own = [r for r in rows[:end+1] if r[0] == "left" and
               (kind == "dm" or (len(r) > 3 and r[3] == speaker))]
        for row in own[-5:]:
            card = row[1]
            if not isinstance(card, FileCard):
                continue
            stamp = row[4].timestamp() if len(row)>4 and isinstance(row[4], datetime) else None
            if stamp is not None and not -60 <= now - stamp < 3600:
                continue
            old = next((r for r in refs if r.card.name == card.name), None)
            if old and row is not request and (stamp is None or old.stamp == stamp):
                continue
            if old:
                refs.remove(old)
            refs.append(Receipt(card, now, stamp))
            fresh = True
        if not refs:
            return ()
        refs = tuple(refs[-3:])
        self.recent[speaker] = (refs, 0 if fresh else turns+1)
        return refs


def _size_matches(display, size):
    if not display:
        return True
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(字节|[KMG]?i?B)", display, re.I)
    if not match:
        return False
    number, unit = match.groups()
    power = {"K": 1, "M": 2, "G": 3}.get(unit[0].upper(), 0)
    if not power:
        return size == float(number)
    step = 10 ** -len(number.partition(".")[2])
    # Weixin displays whole KB by truncation, including for .skill bundles.
    lower = float(number) - (step/2 if step < 1 else 0)
    return lower <= size / 1024**power < float(number) + step


def _candidates(folder, ref):
    name = ref.card.name
    months = {datetime.fromtimestamp(t).strftime("%Y-%m") for t in
              (ref.stamp or ref.at, ref.at - 90, ref.at, time.time())}
    profile, bucket = folder.profile, folder.bucket
    pattern = re.compile(re.escape(Path(name).stem) + r"(?: ?\(\d+\))?" +
                         re.escape(Path(name).suffix) + r"\Z", re.I)
    for month in sorted(months):
        for directory, scoped in (
            (profile/"cache"/month/"Message"/bucket/"FileTemp", True),
            (profile/"msg"/"attach"/bucket/month/"File", True),
            (profile/"msg"/"file"/month, False),
        ):
            if not directory.is_dir() or not directory.resolve().is_relative_to(profile.resolve()):
                continue
            # Only inspect metadata of this exact name and Weixin's duplicate suffixes.
            for path in directory.glob(Path(name).stem.replace("[", "[[]") + "*" + Path(name).suffix):
                if not pattern.fullmatch(path.name) or path.is_symlink() or not path.is_file():
                    continue
                stat = path.stat()
                if not _size_matches(ref.card.size, stat.st_size):
                    continue
                created = getattr(stat, "st_birthtime", stat.st_ctime)
                near = ref.at - 90 <= created <= ref.at + 600
                timed = ref.stamp is not None and ref.stamp - 5 <= created <= ref.stamp + 600
                if not (near if ref.stamp is None else timed):
                    continue
                if not scoped and not ref.card.size and not (ref.at - 30 <= created <= ref.at + 90):
                    continue
                yield scoped, path, stat


def _read_one(folder, ref):
    name = ref.card.name
    if not valid_name(name) or Path(name).suffix.lower() not in SUPPORTED_SUFFIXES:
        return {"status": "unsupported"}
    if not folder:
        return {"status": "unbound"}
    try:
        found = list(_candidates(folder, ref))
        scoped = [item for item in found if item[0]]
        choices = scoped or found
        if not choices:
            return {"status": "missing"}
        if len(choices) != 1:
            return {"status": "ambiguous"}
        _, path, before = choices[0]
        if before.st_size > MAX_RAW_BYTES:
            return {"status": "too_large"}
        with path.open("rb") as stream:
            data = stream.read(MAX_RAW_BYTES+1)
        if len(data) != before.st_size or before.st_mtime_ns != path.stat().st_mtime_ns:
            return {"status": "missing"}
        return extract_document(name, data, limit=240_000)
    except (OSError, ValueError, RuntimeError):
        return {"status": "unreadable"}


def read_documents(folder, refs, active=lambda: True, *, wait=1.6):
    """Run on the model worker, never the capture loop or the sender."""
    deadline = time.monotonic() + wait
    results = {}
    pending = list(enumerate(refs))
    while pending and active():
        retry = []
        for index, ref in pending:
            result = _read_one(folder, ref)
            results[index] = {"name": redact(ref.card.name), **result}
            if result["status"] == "missing" and time.time()-ref.at < 10:
                retry.append((index, ref))
        if not retry or time.monotonic() >= deadline:
            break
        time.sleep(.2)
        pending = retry
    return list(results.values()) if active() else []


def quoted_manuscript(spool,scope,text):
    """Read an explicitly quoted Studio delivery from this conversation only."""
    if not spool or "\n" not in text:
        return
    body,_,line=text.strip().rpartition("\n")
    match=re.fullmatch(r"[^:：\n]+[:：]\s*(?:\[文件\]\s*)?(Mario-\d{6}\.md)",line)
    if not match or not body.strip():
        return
    name=match.group(1)
    try:
        path=spool.delivered_markdown(scope,name)
        if not path or path.stat().st_size>MAX_RAW_BYTES:
            return
        doc=extract_document(name,path.read_bytes(),limit=240_000)
    except (sqlite3.Error,OSError,ValueError):
        return
    return body.rstrip(),{"name":name,"quoted":True,**doc}


def evidence(documents):
    return dict(attachmentCount=len(documents),
                attachmentsRead=sum(d["status"] in ("read", "partial") for d in documents),
                attachmentChars=sum(len(d.get("text", "")) for d in documents),
                attachmentStatus=[d["status"] for d in documents])
