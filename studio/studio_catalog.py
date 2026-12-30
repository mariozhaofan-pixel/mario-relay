"""Display-safe knowledge and Skill metadata for the public Studio template."""
from __future__ import annotations

import json

import public_skill_catalog
from knowledge import rag, role_index

# Stable internal routing keys. Display labels belong to a local profile and
# are deliberately absent from this public template.
AUDIENCES = {
    "MARIO": "SELF",
    "FOOTBALL-GROUP": "PRIMARY_GROUP",
    "SECONDARY_GROUP": "SECONDARY_GROUP",
    "EXTRA_GROUP": "EXTRA_GROUP",
}
CATEGORIES = {
    "engineering": "工程与工具",
    "media": "影视创作",
    "archive": "历史依据",
    "style": "表达习惯",
    "general": "公开资料",
}


def _default_scopes() -> dict[str, str]:
    """Give the standalone template deterministic, non-display scope keys."""

    return {audience: key for key, audience in AUDIENCES.items()}


def _card_rows(cards, scopes: dict[str, str] | None) -> list[dict]:
    scope_map = _default_scopes() if scopes is None else dict(scopes)
    rows = []
    for card in cards:
        audience = str(card["audience"])
        category = str(card["scope"])
        rows.append(
            {
                "id": str(card["id"]),
                "title": str(card.get("catalog_title") or "公开知识占位"),
                "category": CATEGORIES.get(category, "资料"),
                "scope": scope_map.get(audience, ""),
                "audience": audience,
                "keywords": len(card.get("aliases", ())),
            }
        )
    return rows


def catalog(cards_path=None, db_path=None, scopes=None) -> dict:
    """Return the response-local catalog filtered to selected window scopes.

    ``scopes`` maps public audience keys (for example ``SELF``) to the opaque
    scope id assigned by the running Studio. No card text, aliases, evidence,
    or local file contents are returned to the UI.
    """

    cards = rag.load_cards(cards_path)
    rows = _card_rows(cards, scopes)
    return {
        "schema": "mario-studio-public-catalog/v1",
        "available": True,
        "cards": rows,
        "knowledge": {
            "cards": len(cards),
            "audiences": sorted({card["audience"] for card in cards}),
            "scopes": sorted({card["scope"] for card in cards}),
        },
        "skills": public_skill_catalog.entries(),
        "roles": role_index.catalog(),
    }


def publish(cards_path=None, db_path=None) -> dict:
    """Build the ignored local index and return metadata; never writes HTML."""

    indexed = rag.build(cards_path, db_path)
    data = catalog(cards_path, db_path)
    data["knowledge"]["indexed"] = indexed["indexed"]
    data["knowledge"]["database"] = indexed["database"]
    return data


def render_html(html: str, data: dict) -> str:
    """Inject display-safe catalog data into one response-local HTML string."""

    marker = '<script id="ragCatalog" type="application/json">'
    start = html.find(marker)
    if start < 0:
        return html
    start += len(marker)
    end = html.find("</script>", start)
    if end < 0:
        return html
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return html[:start] + payload + html[end:]


if __name__ == "__main__":
    print(json.dumps(publish(), ensure_ascii=False, indent=2))
