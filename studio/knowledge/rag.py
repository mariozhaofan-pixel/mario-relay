"""Dependency-free local RAG index using replaceable public placeholders."""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
EXAMPLE_CARDS = ROOT / "cards.example.json"
LOCAL_DIR = ROOT / "local"
DEFAULT_DB = LOCAL_DIR / "knowledge.sqlite3"
SCOPES = frozenset({"auto", "engineering", "media", "archive", "style", "general"})


def _normal(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _cards_path(path: str | Path | None) -> Path:
    if path:
        return Path(path)
    configured = os.environ.get("MARIO_KNOWLEDGE_CARDS")
    candidate = Path(configured) if configured else LOCAL_DIR / "cards.json"
    return candidate


def load_cards(path: str | Path | None = None) -> list[dict[str, Any]]:
    source = _cards_path(path)
    if path is None and not source.is_file() and not os.environ.get("MARIO_KNOWLEDGE_CARDS"):
        return []
    data = json.loads(source.read_text(encoding="utf-8-sig"))
    if not isinstance(data, list):
        raise ValueError("cards file must contain a JSON array")
    result = []
    required = ("id", "audience", "scope", "aliases", "decision", "evidence", "freshness")
    for index, card in enumerate(data):
        if not isinstance(card, dict):
            raise ValueError(f"card[{index}] must be an object")
        missing = [key for key in required if key not in card]
        if missing:
            raise ValueError(f"card[{index}] missing {','.join(missing)}")
        if card["audience"] not in {"SELF", "PRIMARY_GROUP", "SECONDARY_GROUP", "EXTRA_GROUP"}:
            raise ValueError(f"card[{index}].audience is invalid")
        if card["scope"] not in SCOPES - {"auto"}:
            raise ValueError(f"card[{index}].scope is invalid")
        if not isinstance(card["aliases"], list) or not all(isinstance(x, str) for x in card["aliases"]):
            raise ValueError(f"card[{index}].aliases must be a string array")
        if not all(isinstance(card[key], str) and card[key].strip() for key in ("id", "audience", "decision", "evidence", "freshness")):
            raise ValueError(f"card[{index}] contains an empty required field")
        result.append(card)
    return result


def build(cards_path: str | Path | None = None, db_path: str | Path | None = None) -> dict[str, Any]:
    cards = load_cards(cards_path)
    target = Path(db_path) if db_path else DEFAULT_DB
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(target)) as db, db:
        db.executescript("""DROP TABLE IF EXISTS cards;
            CREATE TABLE cards(id TEXT PRIMARY KEY,audience TEXT NOT NULL,scope TEXT NOT NULL,
            aliases TEXT NOT NULL,decision TEXT NOT NULL,evidence TEXT NOT NULL,
            freshness TEXT NOT NULL,payload TEXT NOT NULL);
            CREATE INDEX idx_cards_audience_scope ON cards(audience,scope);""")
        db.executemany(
            "INSERT INTO cards VALUES (?,?,?,?,?,?,?,?)",
            [(c["id"], c["audience"], c["scope"], json.dumps(c["aliases"], ensure_ascii=False),
              c["decision"], c["evidence"], c["freshness"], json.dumps(c, ensure_ascii=False))
             for c in cards],
        )
    return {"schema": "mario-relay-local-rag/v1", "indexed": len(cards), "database": str(target)}


def query(text: str, audience: str, scope: str = "auto", top: int = 3,
          db_path: str | Path | None = None) -> dict[str, Any]:
    result = {"schema": "mario-relay-local-rag/v1", "audience": audience or "UNKNOWN",
              "scope": scope, "hits": [],
              "fallback": "Use only the current authorized conversation when retrieval is empty; retrieval does not authorize sending."}
    if not isinstance(text, str) or not text.strip() or not audience or scope not in SCOPES or top <= 0:
        return result
    target = Path(db_path) if db_path else DEFAULT_DB
    if not target.is_file():
        build(db_path=target)
    terms = tuple(re.findall(r"[\w\u3400-\u9fff]{2,}", _normal(text)))
    with closing(sqlite3.connect(target)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM cards WHERE audience=? AND (?='auto' OR scope=?)",
                          (audience, scope, scope)).fetchall()
    ranked = []
    for row in rows:
        card = json.loads(row["payload"])
        haystack = _normal(" ".join(card["aliases"]) + " " + card["decision"] + " " + card["evidence"])
        score = sum(3 for term in terms if term in haystack)
        if any(_normal(alias) and _normal(alias) in _normal(text) for alias in card["aliases"]):
            score += 4
        if _normal(text) in haystack:
            score += 2
        if score:
            ranked.append((score, card))
    ranked.sort(key=lambda item: (-item[0], item[1]["id"]))
    result["hits"] = [
        {
            "id": card["id"],
            "scope": card["scope"],
            "decision": card["decision"],
            "model_summary": card["decision"],
            "evidence": card["evidence"],
            "freshness": card["freshness"],
        }
        for _, card in ranked[:top]
    ]
    return result


def _main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("query", nargs="?")
    parser.add_argument("--audience", default="SELF")
    parser.add_argument("--scope", default="auto", choices=sorted(SCOPES))
    parser.add_argument("--top", type=int, default=3)
    parser.add_argument("--cards")
    parser.add_argument("--db")
    parser.add_argument("--build", action="store_true")
    args = parser.parse_args()
    value = build(args.cards, args.db) if args.build else query(args.query or "", args.audience, args.scope, args.top, args.db)
    print(json.dumps(value, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
