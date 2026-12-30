"""Public catalog for the two replaceable role Skill slots."""
from __future__ import annotations

import studio_roles

SCOPE = "PUBLIC_SKILLS"


def entries(scope: str = SCOPE) -> dict[str, dict[str, str]]:
    if scope != SCOPE:
        return {}
    return {
        "screenwriter": {
            "role": "编剧",
            "path": "knowledge/local/skills/编剧/SKILL.md",
            "trigger": "编剧",
            "description": "本机授权的编剧 Skill，占位文件可替换为公开仓库版本。",
        },
        "director": {
            "role": "导演",
            "path": "knowledge/local/skills/导演/SKILL.md",
            "trigger": "导演",
            "description": "本机授权的导演 Skill，占位文件可替换为公开仓库版本。",
        },
    }


def resources(scope: str = SCOPE) -> dict[str, dict[str, str]]:
    return {key: {"id": key, "role": item["role"], "path": item["path"]}
            for key, item in entries(scope).items()}


def route(text: str, scope: str = SCOPE) -> dict[str, str] | None:
    if scope != SCOPE:
        return None
    role = studio_roles.route(text)
    return next(({"id": key, **item} for key, item in entries().items()
                 if item["role"] == role), None)


def evidence(text: str, rows=(), scope: str = SCOPE) -> list[dict[str, str]]:
    chosen = route(text, scope)
    if not chosen:
        return []
    return [{"id": "PUBLIC-SKILL-" + chosen["id"].upper(),
             "freshness": "local file",
             "text": f'{chosen["role"]} · {chosen["path"]}'}]
