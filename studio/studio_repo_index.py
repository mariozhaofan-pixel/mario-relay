"""Mario's public GitHub directory. Only repository metadata is persisted."""
from __future__ import annotations

import html
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from knowledge.privacy import redact

from studio_profile import GITHUB_OWNER as OWNER
HOME = "https://github.com/" + OWNER
INDEX = Path(__file__).resolve().parent / "knowledge" / "github_public.json"
DIRECTORY = f"https://api.github.com/users/{OWNER}/repos?type=owner&sort=pushed&per_page=100"
_LOCK = threading.RLock()
_POOL = ThreadPoolExecutor(6, thread_name_prefix="public-github")
_pending = {}
_catalog = None


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def catalog():
    global _catalog
    with _LOCK:
        if _catalog is None:
            try:
                data = json.loads(INDEX.read_text(encoding="utf-8"))
                if data["owner"] == OWNER and isinstance(data["repos"], list):
                    _catalog = data
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return _catalog or {"owner": OWNER, "checked_at": "", "repos": []}


def _store(data):
    global _catalog
    tmp = INDEX.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(INDEX)
    _catalog = data


def _read(url, timeout=3):
    req = Request(url, headers={"User-Agent": "MarioStudio-PublicIndex"})
    with urlopen(req, timeout=timeout) as res:
        return res.read(2_000_000)


def _directory():
    rows = []
    page = 1
    while True:
        try:
            batch = json.loads(_read(DIRECTORY + (f"&page={page}" if page > 1 else "")))
        except HTTPError as exc:
            if exc.code not in (403, 429):
                raise
            return _public_profile()
        if not isinstance(batch, list):
            raise ValueError("GitHub directory unavailable")
        for item in batch:
            name = item["name"]
            if (item.get("private") is False and item.get("visibility") == "public"
                    and item.get("html_url") == f"{HOME}/{name}" and re.fullmatch(r"[\w.-]+", name)):
                rows.append(dict(name=name, url=item["html_url"], pushed_at=item["pushed_at"],
                                 description=redact(item.get("description") or "")[:280]))
        if len(batch) < 100:
            return rows
        page += 1


def _public_profile():
    """The owner's public repository tab is available without REST quota."""
    from bs4 import BeautifulSoup
    rows = []
    page = 1
    while True:
        url = HOME + "?tab=repositories" + (f"&page={page}" if page > 1 else "")
        doc = BeautifulSoup(_read(url), "html.parser")
        links = doc.select('a[itemprop="name codeRepository"]')
        if not links:
            raise ValueError("GitHub repository list unavailable")
        for link in links:
            item = link.find_parent("li")
            name = link.get_text(strip=True)
            label = item.select_one(".Label") if item else None
            if not label or "Public" not in label.get_text() or link.get("href") != f"/{OWNER}/{name}":
                continue
            desc, stamp = item.select_one('[itemprop="description"]'), item.select_one("relative-time")
            rows.append(dict(name=name, url=f"{HOME}/{name}", pushed_at=stamp["datetime"] if stamp else "",
                             description=redact(desc.get_text(" ",strip=True))[:280] if desc else ""))
        if not doc.select_one('a.next_page, a[rel="next"]'):
            if not rows:
                raise ValueError("GitHub public repositories unavailable")
            return rows
        page += 1


def _clean(value, size):
    text = html.unescape(re.sub(r"<[^>]+>", " ", value or ""))
    return redact(" ".join(text.split()))[:size]


def _feed(name, kind):
    base = f"{HOME}/{name}"
    suffix = "/commits/HEAD.atom" if kind == "commit" else "/releases.atom"
    feed = ElementTree.fromstring(_read(base + suffix))
    if feed.tag != "{http://www.w3.org/2005/Atom}feed":
        raise ValueError("Not a GitHub feed")
    result = []
    for entry in feed.findall("{*}entry"):
        link = entry.find("{*}link")
        url = link.get("href", "") if link is not None else ""
        if not url.startswith(base + ("/commit/" if kind == "commit" else "/releases/tag/")):
            continue
        stamp = entry.findtext("{*}published") or entry.findtext("{*}updated")
        if not stamp:
            continue
        datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        title = _clean(entry.findtext("{*}title"), 155)
        content = _clean(entry.findtext("{*}content"), 520)
        if kind == "commit" and content:
            title = content[:200]
        result.append(dict(title=title, at=stamp, url=url))
        if kind == "release":
            result[-1]["summary"] = content
            break
        if len(result) == 3:
            break
    return result


def _load(key):
    try:
        return _directory() if key == "directory" else _feed(*key)
    except (OSError, HTTPException, ValueError, KeyError, TypeError, ImportError, ElementTree.ParseError):
        return None


def _fetch(keys, *, force=False, timeout=4):
    """Concurrent questions share in-flight requests. Failures expire quickly."""
    work = {}
    with _LOCK:
        now = time.monotonic()
        for key in keys:
            started, future, stamp = _pending.get(key, (0, None, ""))
            if future is None or (future.done() and (force or now-started >=
                    (20 if future.result() is None else (300 if key == "directory" else 120)))):
                stamp = _now()
                future = _POOL.submit(_load, key)
                _pending[key] = now, future, stamp
            work[key] = future, stamp
    done, _ = wait([f for f, _ in work.values()], timeout=timeout)
    return {k: (f.result(), stamp) for k, (f, stamp) in work.items() if f in done and f.result() is not None}


def refresh_directory(force=False):
    if not OWNER:
        return False
    fetched = _fetch(["directory"], force=force).get("directory")
    if not fetched:
        return False
    rows, stamp = fetched
    with _LOCK:
        old = catalog()
        previous = {r["name"]: r for r in old["repos"]}
        repos = []
        for row in rows:
            name = row["name"]
            item = previous.get(name, dict(title=name, aliases=[], commit=None, release=None, verified_at=None))
            repos.append({**item, **row})
        if repos != old["repos"] or stamp != old["checked_at"]:
            _store({"owner": OWNER, "checked_at": stamp, "repos": repos})
    return True


def refresh(names, *, force=False, timeout=4):
    """Update only successful feeds. Return evidence only for the current check."""
    known = {r["name"] for r in catalog()["repos"]}
    keys = [(name, kind) for name in names if name in known for kind in ("commit", "release")]
    found = _fetch(keys, force=force, timeout=timeout)
    updates = {}
    with _LOCK:
        old = catalog()
        rows = []
        for row in old["repos"]:
            name = row["name"]
            fields = {}
            for kind in ("commit", "release"):
                if (name, kind) in found:
                    result, stamp = found[(name, kind)]
                    fields["verified_at"] = stamp
                    fields[kind] = result[0] if result else None
                    if kind == "commit":
                        fields["recent"] = result[1:]
            if fields:
                updates[name] = fields
                if force or any(row.get(k) != v for k, v in fields.items()):
                    row = dict(row, **fields)
            rows.append(row)
        if rows != old["repos"]:
            _store(dict(old, repos=rows))
    return updates


if __name__ == "__main__":
    if not OWNER:
        raise SystemExit("请先在 local/profile.json 填写 github_owner")
    if not refresh_directory(force=True):
        raise SystemExit("GitHub directory unavailable")
    names = [row["name"] for row in catalog()["repos"]]
    updates = refresh(names, force=True, timeout=75)
    print(len(names), "public repositories,", len(updates), "checked")
