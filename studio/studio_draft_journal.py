"""SQLite journal for a verified, not-yet-sent native editor draft."""
from __future__ import annotations

from contextlib import closing
import sqlite3


_CLAIMABLE = ("QUEUED", "HELD", "CANCELLED")


def ensure(db):
    """Create the draft journal in an existing receipts connection."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS studio_editor_drafts(
            scope TEXT PRIMARY KEY,
            ticket TEXT UNIQUE,
            hwnd,
            pid,
            born_high,
            born_low,
            text TEXT
        )"""
    )


def _identity(target):
    return (target.id, target.hwnd, target.pid,
            target.born_high, target.born_low)


def _open(path):
    db = sqlite3.connect(path)
    ensure(db)
    return db


def remember(path, target, ticket, text, *, verified_empty=False):
    """Remember or update a draft owned by the same queued receipt.

    The receipt and editor journal are checked in one transaction.  A draft
    belonging to another ticket can only be retired after two empty-editor
    checks in the exact same window and a terminal unclicked receipt.
    """
    if not isinstance(ticket, str) or not ticket or not isinstance(text, str):
        return False
    scope, hwnd, pid, born_high, born_low = _identity(target)
    with closing(_open(path)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            receipt = db.execute(
                "SELECT phase FROM studio_receipts WHERE ticket=? AND scope=?",
                (ticket, scope),
            ).fetchone()
            if receipt is None or receipt[0] != "QUEUED":
                return False
            current = db.execute(
                """SELECT ticket,hwnd,pid,born_high,born_low
                   FROM studio_editor_drafts WHERE scope=?""",
                (scope,),
            ).fetchone()
            identity = (hwnd, pid, born_high, born_low)
            if current is not None:
                if tuple(current[1:]) != identity:
                    return False
                if current[0] != ticket:
                    if not verified_empty:
                        return False
                    return db.execute(
                        """UPDATE studio_editor_drafts SET ticket=?, text=?
                           WHERE scope=? AND ticket=? AND EXISTS (
                               SELECT 1 FROM studio_receipts
                               WHERE scope=? AND ticket=? AND phase IN ('HELD','CANCELLED')
                           )""",
                        (ticket, text, scope, current[0], scope, current[0]),
                    ).rowcount == 1
                db.execute(
                    "UPDATE studio_editor_drafts SET text=? WHERE scope=? AND ticket=?",
                    (text, scope, ticket),
                )
                return True
            try:
                db.execute(
                    """INSERT INTO studio_editor_drafts
                       (scope,ticket,hwnd,pid,born_high,born_low,text)
                       VALUES (?,?,?,?,?,?,?)""",
                    (scope, ticket, hwnd, pid, born_high, born_low, text),
                )
            except sqlite3.IntegrityError:
                # A concurrent ticket won the scope or ticket race.  Never
                # replace its journal entry.
                return False
            return True


def lookup(path, target):
    """Return the current claimable draft for this exact window identity."""
    scope, hwnd, pid, born_high, born_low = _identity(target)
    with closing(_open(path)) as db:
        row = db.execute(
            """SELECT d.ticket,r.phase,d.text
               FROM studio_editor_drafts AS d
               JOIN studio_receipts AS r
                 ON r.ticket=d.ticket AND r.scope=d.scope
               WHERE d.scope=? AND d.hwnd=? AND d.pid=?
                 AND d.born_high=? AND d.born_low=?
                 AND r.phase IN (?,?,?)""",
            (scope, hwnd, pid, born_high, born_low, *_CLAIMABLE),
        ).fetchone()
    return tuple(row) if row is not None else None


def forget(path, ticket):
    """Forget one ticket's unsent editor draft."""
    if not isinstance(ticket, str) or not ticket:
        return False
    with closing(_open(path)) as db:
        with db:
            return db.execute(
                "DELETE FROM studio_editor_drafts WHERE ticket=?", (ticket,)
            ).rowcount == 1


def drop_armed(db, ticket):
    """Drop a draft after the caller advanced its receipt to ARMED.

    The caller supplies the active transaction connection.  This function
    never opens or commits another transaction.
    """
    ensure(db)
    row = db.execute(
        """DELETE FROM studio_editor_drafts AS d
           WHERE d.ticket=?
             AND EXISTS(
                 SELECT 1 FROM studio_receipts AS r
                 WHERE r.ticket=d.ticket AND r.scope=d.scope
                   AND r.phase='ARMED'
             )""",
        (ticket,),
    )
    return row.rowcount == 1
