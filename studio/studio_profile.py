"""Settings local to one checkout. Angle-bracket examples are never bindings."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import unicodedata

ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / "local"
PROFILE_PATH = LOCAL / "profile.json"


def _text(value):
    if not isinstance(value, str):
        raise ValueError("profile.json 的文字字段请填字符串，未使用可留空")
    value = value.strip()
    return "" if value.startswith("<") and value.endswith(">") else value


def read_profile(path=PROFILE_PATH):
    if not path.is_file():
        return {}
    try:
        values = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        raise ValueError("无法读取 local/profile.json，请对照 examples/profile.example.json 检查格式") from None
    if not isinstance(values, dict):
        raise ValueError("local/profile.json 的顶层应为 JSON 对象")
    result = {k: _text(values.get(k, "")) for k in (
        "assistant_name", "persona", "owner_title", "group_title", "secondary_group_title",
        "extra_group_title", "github_owner", "weixin_files", "model",
    )}
    titles = [v for k, v in result.items() if k.endswith("_title") and v]
    if len(titles) != len(set(titles)):
        raise ValueError("主人私聊和各个群聊必须使用不同的完整窗口标题")
    aliases = values.get("mention_aliases", [])
    if not isinstance(aliases, list):
        raise ValueError("mention_aliases 应为昵称数组")
    result["mention_aliases"] = [_text(name) for name in aliases]
    if result["github_owner"] and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", result["github_owner"]):
        raise ValueError("github_owner 请填 GitHub 用户名，留空即可关闭仓库同步")
    return result


PROFILE = read_profile()
ASSISTANT_NAME = PROFILE.get("assistant_name") or "Mario"
_persona_file = ROOT / "knowledge" / "local" / "persona.md"
_file_persona = _persona_file.read_text(encoding="utf-8-sig").strip() if _persona_file.is_file() else ""
DEFAULT_PERSONA = PROFILE.get("persona") or _file_persona or (
    f"你是{ASSISTANT_NAME}的数字分身。简洁自然地回答，不编造个人经历。"
    "被问到身份时如实说明，区分已经完成的操作和建议。"
)
OWNER_TITLE = PROFILE.get("owner_title", "")
GROUP_TITLE = PROFILE.get("group_title", "")
GROUP_AUDIENCES = {
    PROFILE[key]: audience
    for key, audience in (("secondary_group_title", "SECONDARY_GROUP"), ("extra_group_title", "EXTRA_GROUP"))
    if PROFILE.get(key)
}
_names = [unicodedata.normalize("NFKC", n).lstrip("@").strip() for n in PROFILE.get("mention_aliases", [])]
MENTION_ALIASES = tuple(sorted(dict.fromkeys(filter(None, _names)), key=len, reverse=True)) or (ASSISTANT_NAME,)
WEIXIN_EXE = r"C:\Program Files\Tencent\Weixin\Weixin.exe"
WEIXIN_FILES = (Path(os.path.expandvars(PROFILE["weixin_files"])).expanduser()
                if PROFILE.get("weixin_files") else Path.home() / "xwechat_files")
GITHUB_OWNER = PROFILE.get("github_owner", "")
MODEL = PROFILE.get("model") or "grok-4.7"
