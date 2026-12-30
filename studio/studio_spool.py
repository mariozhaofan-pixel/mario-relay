"""Local, file-backed staging for Studio attachments.

Payloads live in per-scope, per-ticket directories. SQLite stores only
location and lifecycle metadata, never a second copy of chat text.
"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import os
import re
import sqlite3
import threading
import time
import uuid


_SEGMENT = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,159}$")
_COMPLETE_PHASES = frozenset({
    "CONFIRMED", "CONFIRMED_LATE", "CANCELLED", "FAILED",
    "EXPIRED", "DONE",
})
_RETENTION_SECONDS = 7 * 24 * 60 * 60


def _segment(value: object, label: str) -> str:
    if not isinstance(value, str) or not _SEGMENT.fullmatch(value):
        raise ValueError(f"invalid {label}")
    return value


def _filename(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 255:
        raise ValueError("invalid filename")
    if value in {".", ".."} or any(ch in value for ch in ("/", "\\", "\x00")):
        raise ValueError("invalid filename")
    if value[-1] in {" ", "."}:
        raise ValueError("invalid filename")
    if any(ch in value for ch in '<>:"|?*'):
        raise ValueError("invalid filename")
    return value


def _payload(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, (bytearray, memoryview)):
        return bytes(value)
    raise TypeError("data must be bytes-like")


class Spool:
    """Persistent local staging with one immutable payload per ticket."""

    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "studio-spool.sqlite3"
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
                """CREATE TABLE IF NOT EXISTS studio_spool(
                    scope TEXT NOT NULL,
                    ticket TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    path TEXT NOT NULL,
                    bytes INTEGER NOT NULL,
                    at REAL NOT NULL,
                    phase TEXT NOT NULL DEFAULT 'QUEUED',
                    finished_at REAL,
                    PRIMARY KEY(scope,ticket)
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_studio_spool_scope_at "
                "ON studio_spool(scope,at DESC)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_studio_spool_phase_finished "
                "ON studio_spool(phase,finished_at)"
            )

    def _ticket_dir(self, scope: str, ticket: str) -> Path:
        return self.root / scope / ticket

    def stage(
        self,
        scope: str,
        ticket: str,
        data: bytes | bytearray | memoryview,
        *,
        filename: str = "Mario.png",
    ) -> Path:
        """Write one ticket atomically and return its local path.

        Repeating a ticket with identical bytes reuses the existing path.
        A different payload cannot replace an existing ticket.
        """
        scope = _segment(scope, "scope")
        ticket = _segment(ticket, "ticket")
        filename = _filename(filename)
        body = _payload(data)
        with self._lock, closing(self._connect()) as db:
            row = db.execute(
                "SELECT filename,path FROM studio_spool "
                "WHERE scope=? AND ticket=?",
                (scope, ticket),
            ).fetchone()
            if row is not None:
                existing = Path(row["path"])
                if existing.is_file() and existing.read_bytes() == body:
                    return existing
                if existing.exists():
                    raise FileExistsError("ticket already has different content")
                filename = str(row["filename"])
                target = existing
            else:
                target = self._ticket_dir(scope, ticket) / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f".{uuid.uuid4().hex}.tmp")
            try:
                with temporary.open("xb") as stream:
                    stream.write(body)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, target)
                now = time.time()
                if row is None:
                    db.execute(
                        "INSERT INTO studio_spool"
                        "(scope,ticket,filename,path,bytes,at,phase,finished_at)"
                        "VALUES(?,?,?,?,?,?,?,NULL)",
                        (scope, ticket, filename, str(target), len(body), now, "QUEUED"),
                    )
                else:
                    db.execute(
                        "UPDATE studio_spool SET filename=?,path=?,bytes=?,at=? "
                        "WHERE scope=? AND ticket=?",
                        (filename, str(target), len(body), now, scope, ticket),
                    )
                db.commit()
            finally:
                if temporary.exists():
                    temporary.unlink()
            return target

    def get(self, scope: str, ticket: str) -> Path | None:
        scope = _segment(scope, "scope")
        ticket = _segment(ticket, "ticket")
        with self._lock, closing(self._connect()) as db:
            row = db.execute(
                "SELECT path FROM studio_spool WHERE scope=? AND ticket=?",
                (scope, ticket),
            ).fetchone()
        if row is None:
            return None
        path = Path(row["path"])
        return path if path.is_file() else None

    def delivered_markdown(self, scope: str, filename: str) -> Path | None:
        """Match a quoted file by the original window and confirmed send."""
        with self._lock, closing(self._connect()) as db:
            rows=db.execute(
                "SELECT path FROM studio_spool WHERE scope=? AND filename=? "
                "AND ticket LIKE 'markdown-%' AND phase IN ('CONFIRMED','CONFIRMED_LATE') LIMIT 2",
                (scope,filename),
            ).fetchall()
        if len(rows)==1:
            return Path(rows[0]["path"])

    def items(self, scope: str, limit: int = 30) -> list[dict]:
        scope = _segment(scope, "scope")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("invalid limit")
        with self._lock, closing(self._connect()) as db:
            rows = db.execute(
                "SELECT ticket,filename,path,bytes,at,phase,finished_at "
                "FROM studio_spool WHERE scope=? ORDER BY at DESC LIMIT ?",
                (scope, limit),
            ).fetchall()
        return [
            {
                "scope": scope,
                "ticket": row["ticket"],
                "filename": row["filename"],
                "path": row["path"],
                "bytes": int(row["bytes"]),
                "at": float(row["at"]),
                "phase": row["phase"],
                "finished_at": (
                    float(row["finished_at"]) if row["finished_at"] is not None else None
                ),
            }
            for row in rows
            if Path(row["path"]).is_file()
        ]

    def finish(self, scope: str, ticket: str, phase: str) -> bool:
        """Record a lifecycle phase without deleting the staged payload."""
        scope = _segment(scope, "scope")
        ticket = _segment(ticket, "ticket")
        if not isinstance(phase, str) or not 1 <= len(phase) <= 40:
            raise ValueError("invalid phase")
        with self._lock, closing(self._connect()) as db, db:
            changed = db.execute(
                "UPDATE studio_spool SET phase=?,finished_at=? "
                "WHERE scope=? AND ticket=?",
                (phase, time.time() if phase != "QUEUED" else None, scope, ticket),
            ).rowcount
        return changed == 1

    def reconcile(self, receipts: Path):
        """The click ledger is authoritative after restart or late confirmation."""
        with self._lock, closing(self._connect()) as db, db:
            db.execute("ATTACH DATABASE ? AS ledger", (str(receipts),))
            db.execute("""UPDATE studio_spool AS s
                SET phase=r.phase, finished_at=CASE WHEN r.phase='QUEUED' THEN NULL ELSE r.at END
                FROM ledger.studio_receipts AS r
                WHERE r.ticket=s.ticket AND r.scope=s.scope AND s.phase!=r.phase""")

    def prune(self) -> int:
        """Remove explicitly completed payloads older than seven days."""
        cutoff = time.time() - _RETENTION_SECONDS
        removed = 0
        with self._lock, closing(self._connect()) as db:
            rows = db.execute(
                "SELECT scope,ticket,path FROM studio_spool "
                "WHERE phase IN ({}) AND finished_at IS NOT NULL AND finished_at<?"
                .format(",".join("?" for _ in _COMPLETE_PHASES)),
                (*sorted(_COMPLETE_PHASES), cutoff),
            ).fetchall()
            for row in rows:
                path = Path(row["path"])
                try:
                    path.relative_to(self.root)
                    if path.exists():
                        path.unlink()
                    parent = path.parent
                    if parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
                        scope_dir = parent.parent
                        if scope_dir.is_dir() and not any(scope_dir.iterdir()):
                            scope_dir.rmdir()
                    db.execute(
                        "DELETE FROM studio_spool WHERE scope=? AND ticket=?",
                        (row["scope"], row["ticket"]),
                    )
                    removed += 1
                except (OSError, ValueError):
                    continue
            db.commit()
        return removed
