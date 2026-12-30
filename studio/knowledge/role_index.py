"""Independent full-text index for the two replaceable local Skill documents."""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SKILLS_DIR = BASE_DIR / "local" / "skills"
EXAMPLE_DIR = BASE_DIR / "skills"
DB_PATH = BASE_DIR / "local" / "skills.sqlite3"
ROLE_ORDER = ("导演", "编剧")


def _files(role: str, local: bool = True) -> list[Path]:
    if role not in ROLE_ORDER:
        return []
    root = SKILLS_DIR if local else EXAMPLE_DIR
    path = root / role
    return [path / "SKILL.md"] if (path / "SKILL.md").is_file() else []


def _source(role: str, local: bool = True) -> list[tuple[str, str]]:
    files = _files(role, local)
    return [(file.relative_to(BASE_DIR).as_posix(), file.read_text(encoding="utf-8")) for file in files]


def build(db_path: str | Path = DB_PATH) -> dict[str, int]:
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rows = [(role, path, text, 1) for role in ROLE_ORDER for path, text in _source(role)]
    with closing(sqlite3.connect(target)) as db, db:
        db.executescript("""DROP TABLE IF EXISTS documents;
            CREATE TABLE documents(role TEXT NOT NULL,path TEXT NOT NULL,text TEXT NOT NULL,searchable INTEGER NOT NULL,
            PRIMARY KEY(role,path)); CREATE INDEX documents_search_scope ON documents(role,searchable);""")
        db.executemany("INSERT INTO documents VALUES (?,?,?,?)", rows)
    return {"roles": len(ROLE_ORDER), "documents": len(rows)}


def catalog(db_path: str | Path = DB_PATH) -> list[dict[str, str | int]]:
    counts = {role: len(_files(role)) for role in ROLE_ORDER}
    return [{"role": role, "files": counts.get(role, 0), "path": "knowledge/local/skills/" + role}
            for role in ROLE_ORDER]


def read(role: str, path: str, db_path: str | Path = DB_PATH) -> str:
    if role not in ROLE_ORDER:
        raise ValueError("unknown role")
    build(db_path)
    relative = Path(path).as_posix()
    with closing(sqlite3.connect(db_path)) as db:
        row = db.execute("SELECT text FROM documents WHERE role=? AND path=?", (role, relative)).fetchone()
    if row is None:
        raise FileNotFoundError(relative)
    return row[0]


def search(role: str, question: str, limit: int = 4, db_path: str | Path = DB_PATH) -> list[dict[str, str | int]]:
    if role not in ROLE_ORDER or limit <= 0:
        return []
    build(db_path)
    terms = tuple(x for x in re.findall(r"[\w\u3400-\u9fff]{2,}", question.casefold()) if x)
    with closing(sqlite3.connect(db_path)) as db:
        rows = db.execute("SELECT path,text FROM documents WHERE role=? AND searchable=1", (role,)).fetchall()
    ranked = []
    for path, text in rows:
        score = sum(1 for term in terms if term in text.casefold())
        if score:
            ranked.append((score, path, text))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [{"path": path, "score": score, "snippet": text[:240]} for score, path, text in ranked[:limit]]
