"""Window-scoped, verbatim conversation records backed by SQLite.

The context store keeps the text that was observed in a selected window. It
does not summarize, normalize, redact, deduplicate, or merge messages. Each
authorized window has a separate ``scope`` namespace.
"""
from __future__ import annotations

from contextlib import closing
import math
import re
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path


_SCOPE = re.compile(r"[^\x00-\x1f\x7f]{1,160}\Z")
_DIRECTIONS = frozenset({"left", "right"})
_TERMS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+/#-]{1,63}|[\u4e00-\u9fff]{2,}")


def _scope(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("context scope must be text")
    value = unicodedata.normalize("NFKC", value).strip()
    if value == "*" or not _SCOPE.fullmatch(value):
        raise ValueError("context scope must identify one window")
    return value


def _when(value: object | None) -> float:
    stamp = time.time() if value is None else float(value)
    if not math.isfinite(stamp) or stamp < 0:
        raise ValueError("at must be a finite timestamp")
    return stamp


def _limit(value: object, *, maximum: int = 500) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"limit must be between 1 and {maximum}")
    return value


def _speaker(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("speaker must be text")
    return value


def _terms(value: str) -> list[str]:
    out: list[str] = []
    for token in _TERMS.findall(value):
        token = token.casefold()
        out.append(token)
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", token):
            out.extend(token[i : i + 2] for i in range(len(token) - 1))
    return list(dict.fromkeys(out))[:64]


class ContextStore:
    """Thread-safe, scope-isolated storage for complete chat turns."""

    def __init__(self, db_path: str | Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(str(self.path), timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        return db

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS studio_context_transcript(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    direction TEXT NOT NULL CHECK(direction IN ('left','right')),
                    text TEXT NOT NULL,
                    speaker TEXT NOT NULL DEFAULT '',
                    at REAL NOT NULL
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_studio_context_transcript_scope_at_id "
                "ON studio_context_transcript(scope, at DESC, id DESC)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_studio_context_transcript_scope_id "
                "ON studio_context_transcript(scope, id DESC)"
            )

    @staticmethod
    def _row(row: sqlite3.Row) -> dict:
        return {
            "id": int(row[0]),
            "direction": str(row[1]),
            "text": str(row[2]),
            "speaker": str(row[3]),
            "at": float(row[4]),
        }

    def append(
        self,
        scope: str,
        direction: str,
        text: str,
        *,
        speaker: str = "",
        at: float | None = None,
    ) -> int:
        """Append one complete observed turn and return its durable row id."""
        scope = _scope(scope)
        if direction not in _DIRECTIONS:
            raise ValueError("direction must be left or right")
        if not isinstance(text, str):
            raise ValueError("text must be text")
        speaker = _speaker(speaker)
        stamp = _when(at)
        with self._lock, closing(self._connect()) as db, db:
            cursor = db.execute(
                "INSERT INTO studio_context_transcript(scope,direction,text,speaker,at) "
                "VALUES(?,?,?,?,?)",
                (scope, direction, text, speaker, stamp),
            )
            return int(cursor.lastrowid)

    def append_many(self, scope: str, rows, *, row_ids: list[int] | None = None) -> int:
        """Append a batch of complete turns in one transaction.

        ``rows`` contains ``(direction, text, speaker)`` tuples. The source
        strings are passed to SQLite unchanged and duplicate rows are kept.
        If requested, return the committed cursors in original bubble order.
        """
        scope = _scope(scope)
        batch = list(rows)
        values = []
        for row in batch:
            if not isinstance(row, (tuple, list)) or len(row) != 3:
                raise ValueError("each row must be (direction, text, speaker)")
            direction, text, speaker = row
            if direction not in _DIRECTIONS:
                raise ValueError("direction must be left or right")
            if not isinstance(text, str):
                raise ValueError("text must be text")
            values.append((scope, direction, text, _speaker(speaker), _when(None)))
        if not values:
            return 0
        sql = ("INSERT INTO studio_context_transcript(scope,direction,text,speaker,at) "
               "VALUES(?,?,?,?,?)")
        with self._lock, closing(self._connect()) as db, db:
            if row_ids is None:
                db.executemany(sql, values)
            else:
                inserted = [db.execute(sql, row).lastrowid for row in values]
        if row_ids is not None:
            row_ids.extend(inserted)
        return len(values)

    def recent(self, scope: str, *, limit: int = 80) -> list[dict]:
        """Return the newest rows in chronological order for model context."""
        scope = _scope(scope)
        limit = _limit(limit)
        with self._lock, closing(self._connect()) as db:
            rows = db.execute(
                """SELECT id,direction,text,speaker,at
                   FROM (
                       SELECT id,direction,text,speaker,at
                       FROM studio_context_transcript
                       WHERE scope=?
                       ORDER BY at DESC,id DESC
                       LIMIT ?
                   )
                   ORDER BY at ASC,id ASC""",
                (scope, limit),
            ).fetchall()
        return [self._row(row) for row in rows]

    def search(
        self,
        scope: str,
        query: str = "",
        *,
        limit: int = 6,
        before: int | None = None,
    ) -> list[dict]:
        """Find complete original turns, newest first, within one scope.

        ``query`` accepts an exact case-insensitive substring or the existing
        Chinese/ASCII token vocabulary. ``before`` is an exclusive row cursor.
        """
        scope = _scope(scope)
        if not isinstance(query, str):
            raise ValueError("query must be text")
        limit = _limit(limit)
        if before is not None and (type(before) is not int or before <= 0):
            raise ValueError("before must be a positive row id")
        needle = query.casefold()
        terms = _terms(query)
        clauses = ["scope=?"]
        params: list[object] = [scope]
        if before is not None:
            clauses.append("id<?")
            params.append(before)
        where = " AND ".join(clauses)
        order = " ORDER BY id DESC LIMIT ?" if not needle else " ORDER BY id DESC"
        if not needle:
            params.append(limit)
        with self._lock, closing(self._connect()) as db:
            if needle:
                exact = db.execute(
                    "SELECT id,direction,text,speaker,at FROM studio_context_transcript "
                    f"WHERE {where} AND instr(lower(text),lower(?))>0 ORDER BY id DESC LIMIT ?",
                    [*params, query, limit],
                ).fetchall()
                if exact:
                    return [self._row(row) for row in exact]
            cursor = db.execute(
                f"SELECT id,direction,text,speaker,at FROM studio_context_transcript "
                f"WHERE {where}{order}",
                params,
            )
            rows = []
            while len(rows) < limit:
                chunk = cursor.fetchmany(min(128, limit - len(rows) + 32))
                if not chunk:
                    break
                if not needle:
                    rows.extend(chunk)
                    break
                for row in chunk:
                    folded = str(row[2]).casefold()
                    if needle in folded or (terms and any(term in folded for term in terms)):
                        rows.append(row)
                        if len(rows) >= limit:
                            break
        return [self._row(row) for row in rows]

    def stats(self, scope: str) -> dict:
        scope = _scope(scope)
        with self._lock, closing(self._connect()) as db:
            row = db.execute(
                "SELECT count(*),max(at) FROM studio_context_transcript WHERE scope=?",
                (scope,),
            ).fetchone()
        return {
            "count": int(row[0] or 0),
            "openTasks": 0,
            "updatedAt": float(row[1]) if row[1] is not None else None,
        }

    def work_pair(self, scope: str, request_id: int, reply_id: int) -> dict:
        """Load just the two original turns of a saved manuscript."""
        with self._lock, closing(self._connect()) as db:
            return {row["id"]: self._row(row) for row in db.execute(
                "SELECT id,direction,text,speaker,at FROM studio_context_transcript "
                "WHERE scope=? AND id IN (?,?)", (_scope(scope), request_id, reply_id))}

    def delete(self, scope: str, item_id: int) -> bool:
        scope = _scope(scope)
        if type(item_id) is not int or item_id <= 0:
            return False
        with self._lock, closing(self._connect()) as db, db:
            return db.execute(
                "DELETE FROM studio_context_transcript WHERE scope=? AND id=?",
                (scope, item_id),
            ).rowcount == 1

    def forget(self, scope: str) -> int:
        scope = _scope(scope)
        with self._lock, closing(self._connect()) as db, db:
            return int(db.execute(
                "DELETE FROM studio_context_transcript WHERE scope=?", (scope,)
            ).rowcount)

    def close(self) -> None:
        return None


__all__ = ["ContextStore"]
