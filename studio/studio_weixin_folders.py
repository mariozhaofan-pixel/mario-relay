"""Metadata-only discovery of one Weixin media directory.

Weixin keeps the thumbnail shown in a detached chat separately from the
ordinary image files used by the client.  This module binds only a directory
whose three ``.dat`` metadata files and matching Bubble cache entry were
written around a confirmed Studio image receipt.  It never decodes those
files.  Ordinary images are matched through :mod:`studio_reference_files`
when the caller already has a captured thumbnail.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
import os
from pathlib import Path
import re
import sqlite3
from contextlib import closing
import time


_BUCKET = re.compile(r"[0-9a-f]{32}\Z")
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
_WINDOW_BEFORE = 8.0
_WINDOW_AFTER = 0.5


def _finite_time(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) and result > 0 else None


def _plain_directory(path: Path) -> bool:
    try:
        return path.is_dir() and not path.is_symlink()
    except OSError:
        return False


def _plain_file(path: Path) -> bool:
    try:
        return path.is_file() and not path.is_symlink()
    except OSError:
        return False


def _mtime(path: Path) -> float | None:
    if not _plain_file(path):
        return None
    try:
        value = path.stat().st_mtime
    except OSError:
        return None
    return _finite_time(value)


def _in_window(value: float | None, at: float) -> bool:
    return value is not None and at - _WINDOW_BEFORE <= value <= at + _WINDOW_AFTER


def _month_names(at: float) -> tuple[str, ...]:
    """Return only months touched by the eight-second candidate window."""

    result: list[str] = []
    for stamp in (at - _WINDOW_BEFORE, at, at + _WINDOW_AFTER):
        try:
            name = datetime.fromtimestamp(stamp).strftime("%Y-%m")
        except (OverflowError, OSError, ValueError):
            continue
        if name not in result:
            result.append(name)
    return tuple(result)


def _image_bases(directory: Path, at: float) -> tuple[str, ...]:
    """Find complete ``base.dat``, ``base_h.dat`` and ``base_t.dat`` sets."""

    if not _plain_directory(directory):
        return ()
    grouped: dict[str, dict[str, Path]] = {}
    try:
        entries = tuple(directory.iterdir())
    except OSError:
        return ()
    for entry in entries:
        if entry.suffix.casefold() != ".dat" or not _plain_file(entry):
            continue
        match = re.fullmatch(r"(.+?)(?:_(h|t))?\.dat", entry.name, re.I)
        if not match:
            continue
        part = match.group(2).casefold() if match.group(2) else "main"
        stamp = _mtime(entry)
        if not _in_window(stamp, at):
            continue
        grouped.setdefault(match.group(1), {})[part] = entry
    return tuple(sorted(base for base, parts in grouped.items()
                        if set(parts) == {"main", "h", "t"}))


def _bubble_recent(directory: Path, at: float) -> bool:
    if not _plain_directory(directory):
        return False
    try:
        for entry in directory.iterdir():
            if _in_window(_mtime(entry), at):
                return True
    except OSError:
        return False
    return False


def _confirmed_rows(receipts: Path) -> list[tuple[str, float, str]]:
    """Read only receipt metadata through a read-only SQLite connection."""

    if not _plain_file(receipts):
        return []
    try:
        uri = receipts.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db, db:
            rows = db.execute(
                "SELECT scope, at, ticket FROM studio_receipts "
                "WHERE phase='CONFIRMED' AND "
                "(ticket LIKE 'local-image-%' OR ticket LIKE 'generated-image-%')"
            ).fetchall()
    except (OSError, sqlite3.Error, ValueError):
        return []
    result: list[tuple[str, float, str]] = []
    for scope, at, ticket in rows:
        if not isinstance(scope, str) or not isinstance(ticket, str):
            continue
        stamp = _finite_time(at)
        if stamp is not None:
            result.append((scope, stamp, ticket))
    return result


def _bundles(storage: Path, at: float) -> list[tuple[Path, str, str, str]]:
    """Return profile, bucket, month and base for complete recent bundles."""

    if not _plain_directory(storage):
        return []
    found: list[tuple[Path, str, str, str]] = []
    try:
        profiles = tuple(storage.iterdir())
    except OSError:
        return []
    for profile in profiles:
        # The cache is the cheap session index.  Restrict attachment lookup to
        # its current receipt month and only the buckets present in that index.
        for month in _month_names(at):
            message = profile / "cache" / month / "Message"
            if not _plain_directory(message):
                continue
            try:
                buckets = tuple(message.iterdir())
            except OSError:
                continue
            for bucket_path in buckets:
                bucket = bucket_path.name
                if not _BUCKET.fullmatch(bucket) or not _plain_directory(bucket_path):
                    continue
                image_dir = profile / "msg" / "attach" / bucket / month / "Img"
                for base in _image_bases(image_dir, at):
                    bubble = bucket_path / "Bubble"
                    if _bubble_recent(bubble, at):
                        found.append((profile, bucket, month, base))
    return found


@dataclass(frozen=True)
class WeixinFolder:
    """A single profile/bucket binding proven by one image receipt."""

    storage: Path
    profile: Path
    bucket: str
    month: str
    bound_at: float

    def rwtemp_files(self, since: float, until: float) -> tuple:
        """Only metadata for recent ordinary files in the bound profile."""
        if not (_finite_time(since) and _finite_time(until)) or until<since:
            return ()
        files=[]
        for month in dict.fromkeys((*_month_names(since), *_month_names(until))):
            root=self.profile/"temp"/"RWTemp"/month
            try:
                with os.scandir(root) as entries:
                    for item in entries:
                        if item.is_dir(follow_symlinks=False) and _BUCKET.fullmatch(item.name):
                            # Weixin's original cache is exactly one level below
                            # RWTemp/month. Do not walk any other directory.
                            try:
                                with os.scandir(item.path) as nested:
                                    for child in nested:
                                        if (not child.is_file(follow_symlinks=False)
                                                or Path(child.name).suffix.casefold() not in _IMAGE_SUFFIXES
                                                or not _BUCKET.fullmatch(Path(child.name).stem)):
                                            continue
                                        try:
                                            stat=child.stat(follow_symlinks=False)
                                        except OSError:
                                            continue
                                        if since<=stat.st_mtime<=until and stat.st_size:
                                            files.append((Path(child.path),stat.st_mtime_ns,stat.st_size))
                            except OSError:
                                pass
                            continue
                        if (not item.is_file(follow_symlinks=False)
                                or os.path.splitext(item.name)[1].lower() not in _IMAGE_SUFFIXES):
                            continue
                        try:
                            stat=item.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if since<=stat.st_mtime<=until and stat.st_size:
                            files.append((Path(item.path),stat.st_mtime_ns,stat.st_size))
            except OSError:
                continue
        return tuple(sorted(files))

    def directories(self, at: float) -> tuple[Path, ...]:
        stamp = _finite_time(at)
        if stamp is None:
            return ()
        months = list(_month_names(stamp))
        result: list[Path] = []
        for month in months:
            candidates = (
                self.profile / "temp" / self.bucket / month / "Img",
                self.profile / "cache" / month / "Message" / self.bucket / "ImageTemp",
                self.profile / "msg" / "attach" / self.bucket / month / "Img",
            )
            for path in candidates:
                if _plain_directory(path) and path not in result:
                    result.append(path)
        return tuple(result)

    def original(self, thumbnail: bytes, since: float) -> bytes | None:
        """Match one ordinary image in the bound directories.

        The three Weixin ``.dat`` files are never candidates.  Every ordinary
        image must be recent enough and unique across all directories.
        """

        lower = _finite_time(since)
        if lower is None or not isinstance(thumbnail, (bytes, bytearray)) or not thumbnail:
            return None
        # The historical receipt identifies the profile and session.  The
        # image being matched may arrive much later, so its valid window is
        # the caller's receive timestamp through the present.
        # Windows can round the same file and clock tick to adjacent floats.
        upper_ns = time.time_ns()
        upper = upper_ns / 1_000_000_000
        matches: list[bytes] = []
        seen: set[Path] = set()
        try:
            paths = dict.fromkeys((*self.directories(lower), *self.directories(upper)))
            for directory in paths:
                for entry in directory.iterdir():
                    if entry in seen or entry.suffix.casefold() not in _IMAGE_SUFFIXES:
                        continue
                    seen.add(entry)
                    if not _plain_file(entry):
                        continue
                    try:
                        info = entry.stat()
                    except OSError:
                        continue
                    if info.st_mtime < lower or info.st_mtime_ns > upper_ns:
                        continue
                    try:
                        from studio_reference_files import match_original
                        data = match_original(entry, bytes(thumbnail))
                    except (OSError, ValueError, TypeError):
                        data = None
                    if data is not None:
                        matches.append(data)
                        if len(matches) > 1:
                            return None
        except OSError:
            return None
        return matches[0] if len(matches) == 1 else None


def bind_folder(storage: Path, receipts: Path, scope: str) -> WeixinFolder | None:
    """Bind one profile/bucket to the latest confirmed image for ``scope``."""

    if not isinstance(storage, Path) or not isinstance(receipts, Path):
        return None
    if not isinstance(scope, str) or not scope or len(scope) > 128:
        return None
    rows = _confirmed_rows(receipts)
    own = [row for row in rows if row[0] == scope]
    if not own:
        return None
    own.sort(key=lambda row: row[1], reverse=True)
    for _, at, _ in own:
        candidates = _bundles(storage, at)
        if len(candidates) == 1:
            profile, bucket, month, _ = candidates[0]
            break
        if candidates:
            return None
    else:
        return None
    # A conflicting receipt in any month makes this conversation ambiguous.
    for other_scope, other_at, _ in rows:
        if other_scope == scope:
            continue
        for other_month in _month_names(other_at):
            images = profile / "msg" / "attach" / bucket / other_month / "Img"
            bubble = profile / "cache" / other_month / "Message" / bucket / "Bubble"
            if _image_bases(images, other_at) and _bubble_recent(bubble, other_at):
                return None
    return WeixinFolder(storage.absolute(), profile.absolute(), bucket, month, at)
