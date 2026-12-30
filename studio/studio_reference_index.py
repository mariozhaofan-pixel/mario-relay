"""Persistent, scope-isolated index for matched Weixin original media.

Reference payloads live below the supplied :class:`studio_spool.Spool` root,
while their metadata lives in an independent SQLite table.  Keeping the table
separate leaves the delivery spool and its workbench list unchanged.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import uuid


_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,159}$")
_MAX_TEXT = 255
_RETENTION_SECONDS = 7 * 24 * 60 * 60


def matched_input(root,scope,thumbnail):
    """Match a reused photo against recent, scoped input files only."""
    from studio_reference_files import match_rwtemp
    root=Path(root)
    db_path=root/"studio-spool.sqlite3"
    if not db_path.is_file():
        return
    cutoff=time.time()-1800
    with closing(sqlite3.connect(db_path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        files=db.execute("""SELECT path FROM studio_spool WHERE scope=? AND phase='DONE'
                        AND ticket LIKE 'reference-generated-image-%' AND at>=? ORDER BY at DESC LIMIT 6""",
                         (scope,cutoff)).fetchall()
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='studio_reference_index'").fetchone():
            files+=db.execute("""SELECT path FROM studio_reference_index WHERE scope=? AND at>=?
                                ORDER BY at DESC LIMIT 6""",(scope,cutoff)).fetchall()
    found=None
    for (path,) in files:
        f=Path(path)
        try:
            s=f.stat()
        except OSError:
            continue
        data=match_rwtemp(((f,s.st_mtime_ns,s.st_size),),thumbnail)
        if data:
            if found is not None and found!=data:
                return
            found=data
    return found


@dataclass(frozen=True)
class Reference:
    """One matched original image and its non-chat metadata."""

    key: str
    at: float
    source: str
    data: bytes
    speaker: str


def _segment(value: object, label: str) -> str:
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise ValueError(f"invalid {label}")
    return value


def _text(value: object, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > _MAX_TEXT or (not allow_empty and not value):
        raise ValueError(f"invalid {label}")
    if "\x00" in value:
        raise ValueError(f"invalid {label}")
    return value


def _when(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"invalid {label}")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"invalid {label}")
    return value


def _bytes(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, (bytearray, memoryview)):
        return bytes(value)
    raise TypeError("data must be bytes-like")


class ReferenceIndex:
    """Store matched originals without exposing them as delivery tickets."""

    def __init__(self, spool):
        path = getattr(spool, "path", None)
        root = getattr(spool, "root", None)
        if not isinstance(path, (str, os.PathLike)) or not isinstance(root, (str, os.PathLike)):
            raise TypeError("spool must be a studio_spool.Spool")
        self.spool = spool
        self.root = Path(root).expanduser().resolve()
        self.path = Path(path).expanduser().resolve()
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(str(self.path), timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        return db

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as db, db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS studio_reference_index(
                    scope TEXT NOT NULL,
                    key TEXT NOT NULL,
                    speaker TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL,
                    path TEXT NOT NULL,
                    bytes INTEGER NOT NULL,
                    at REAL NOT NULL,
                    phase TEXT NOT NULL DEFAULT 'DONE',
                    finished_at REAL,
                    PRIMARY KEY(scope,key)
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_studio_reference_scope_speaker_at "
                "ON studio_reference_index(scope,speaker,at DESC)"
            )

    def _path(self, scope: str, key: str) -> Path:
        return self.root / scope / "reference-index" / key / "original.bin"

    @staticmethod
    def _row_reference(row: sqlite3.Row, data: bytes) -> Reference:
        return Reference(
            key=str(row["key"]),
            at=float(row["at"]),
            source=str(row["source"]),
            data=bytes(data),
            speaker=str(row["speaker"]),
        )

    def _read_row(self, row: sqlite3.Row) -> Reference | None:
        path = Path(row["path"])
        try:
            path.resolve().relative_to(self.root)
            data = path.read_bytes()
        except (OSError, ValueError):
            return None
        if len(data) != int(row["bytes"]):
            return None
        return self._row_reference(row, data)

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()

    def save(self, scope, event_id, speaker, data, at, source) -> Reference:
        """Persist one already-matched original, idempotently by scope and key."""
        scope = _segment(scope, "scope")
        key = _segment(event_id, "event_id")
        speaker = _text(speaker, "speaker", allow_empty=True)
        source = _text(source, "source")
        at = _when(at, "at")
        body = _bytes(data)
        target = self._path(scope, key)
        with self._lock, closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT scope,key,speaker,source,path,bytes,at,phase,finished_at "
                "FROM studio_reference_index WHERE scope=? AND key=?",
                (scope, key),
            ).fetchone()
            if row is not None:
                existing = self._read_row(row)
                if existing is not None:
                    if existing.data != body:
                        db.rollback()
                        raise FileExistsError("reference key already has different content")
                    db.commit()
                    return existing
                target = Path(row["path"])
                self._atomic_write(target, body)
                db.execute(
                    "UPDATE studio_reference_index SET speaker=?,source=?,bytes=?,at=?,phase='DONE',finished_at=? "
                    "WHERE scope=? AND key=?",
                    (speaker or row["speaker"], source, len(body), at, at, scope, key),
                )
            else:
                self._atomic_write(target, body)
                db.execute(
                    "INSERT INTO studio_reference_index"
                    "(scope,key,speaker,source,path,bytes,at,phase,finished_at)"
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (scope, key, speaker, source, str(target), len(body), at, "DONE", at),
                )
            db.commit()
            row = db.execute(
                "SELECT scope,key,speaker,source,path,bytes,at,phase,finished_at "
                "FROM studio_reference_index WHERE scope=? AND key=?",
                (scope, key),
            ).fetchone()
            result = self._read_row(row)
            if result is None:
                raise OSError("reference payload unavailable after save")
            return result

    def load(self, scope, key) -> Reference | None:
        scope = _segment(scope, "scope")
        key = _segment(key, "key")
        with self._lock, closing(self._connect()) as db:
            row = db.execute(
                "SELECT scope,key,speaker,source,path,bytes,at,phase,finished_at "
                "FROM studio_reference_index WHERE scope=? AND key=?",
                (scope, key),
            ).fetchone()
            return self._read_row(row) if row is not None else None

    def latest(self, scope, speaker, since) -> Reference | None:
        scope = _segment(scope, "scope")
        speaker = _text(speaker, "speaker")
        since = _when(since, "since")
        with self._lock, closing(self._connect()) as db:
            row = db.execute(
                "SELECT scope,key,speaker,source,path,bytes,at,phase,finished_at "
                "FROM studio_reference_index WHERE scope=? AND speaker=? AND at>=? "
                "ORDER BY at DESC,rowid DESC LIMIT 1",
                (scope, speaker, since),
            ).fetchone()
            return self._read_row(row) if row is not None else None

    def bind(self, scope, key, speaker) -> Reference | None:
        scope = _segment(scope, "scope")
        key = _segment(key, "key")
        speaker = _text(speaker, "speaker")
        with self._lock, closing(self._connect()) as db, db:
            row = db.execute(
                "SELECT scope,key,speaker,source,path,bytes,at,phase,finished_at "
                "FROM studio_reference_index WHERE scope=? AND key=?",
                (scope, key),
            ).fetchone()
            if row is None:
                return None
            current = str(row["speaker"])
            if not current:
                db.execute(
                    "UPDATE studio_reference_index SET speaker=? WHERE scope=? AND key=?",
                    (speaker, scope, key),
                )
                row = db.execute(
                    "SELECT scope,key,speaker,source,path,bytes,at,phase,finished_at "
                    "FROM studio_reference_index WHERE scope=? AND key=?",
                    (scope, key),
                ).fetchone()
            return self._read_row(row)

    def prune(self, *, now=None, retention_seconds=_RETENTION_SECONDS, scope=None) -> int:
        """Remove old DONE references using the same retention window as Spool."""
        now = _when(time.time() if now is None else now, "now")
        if isinstance(retention_seconds, bool) or not isinstance(retention_seconds, (int, float)):
            raise ValueError("invalid retention_seconds")
        cutoff = now - float(retention_seconds)
        if scope is not None:
            scope=_segment(scope,"scope")
        removed = 0
        with self._lock, closing(self._connect()) as db, db:
            rows = db.execute(
                "SELECT scope,key,path FROM studio_reference_index "
                "WHERE phase='DONE' AND finished_at IS NOT NULL AND finished_at<=? AND (? IS NULL OR scope=?)",
                (cutoff,scope,scope),
            ).fetchall()
            for row in rows:
                path = Path(row["path"])
                try:
                    if path.resolve()!=self._path(row["scope"],row["key"]).resolve():
                        continue
                    path.resolve().relative_to(self.root)
                    if path.exists():
                        path.unlink()
                    for parent in (path.parent, path.parent.parent):
                        if parent.is_dir() and not any(parent.iterdir()):
                            parent.rmdir()
                    db.execute(
                        "DELETE FROM studio_reference_index WHERE scope=? AND key=?",
                        (row["scope"], row["key"]),
                    )
                    removed += 1
                except (OSError, ValueError):
                    continue
        return removed
