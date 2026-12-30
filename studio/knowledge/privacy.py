"""Small, deterministic redaction helpers for the public Studio template.

These functions only replace concrete credential and contact values.  They do
not classify topics or block ordinary questions, so the model can still reason
about a user's request.  Local deployments may import the same functions from
this module before storing notes, memories, or outbound drafts.
"""
from __future__ import annotations

import re


SECRET = re.compile(
    r"sk-(?:proj-)?[A-Za-z0-9_-]{12,}|"
    r"(?:api[_ -]?key|password|passphrase|token|cookie|secret|密钥|密鑰|密码|密碼|验证码|驗證碼)"
    r"\s*(?:[:=：]|是|为|為)\s*(?!什么|什麼|多少|啥|怎么|怎麼|如何)[^\s,，。;；!?！？]{3,}|"
    r"(?:身份证(?:号码?)?|身分證(?:號碼?)?|证件号(?:码)?|護照號|护照号|银行卡(?:号)?|銀行卡|SSN|CUIT|CUIL)"
    r"\s*(?:[:=：]|是|为|為)?\s*[A-Za-z0-9-]{5,}|"
    r"(?<!\d)\d{6}(?:18|19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dX](?!\d)|"
    r"(?<!\d)\d{15,19}(?!\d)",
    re.IGNORECASE,
)
MORE_SECRET = re.compile(
    r"Bearer\s+[^\s,;]{8,}|eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]+|"
    r"gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,}|(?:AKIA|ASIA)[A-Z0-9]{16}|"
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)|"
    r"(?:access[_ -]?token|refresh[_ -]?token|secret[_ -]?key|client[_ -]?secret|private[_ -]?key|session[_ -]?id)"
    r"\s*[:=：]\s*[^\s,，;]{5,}",
    re.IGNORECASE,
)
ACCOUNT = re.compile(
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|(?:wxid_|ghu_)[A-Za-z0-9_]{5,}",
    re.IGNORECASE,
)
PHONE = re.compile(
    r"(?<!\d)(?:\+?86[ -]?)?1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)|"
    r"(?<!\d)\+(?:\d[ -]?){7,13}\d(?!\d)|"
    r"(?:电话|手机号?|手机|電話|手機|联系方式|phone|tel)\s*(?:[:=：]|是|为)?\s*(?:\d[ -]?){6,13}\d(?!\d)",
    re.IGNORECASE,
)
CONTACT = re.compile(ACCOUNT.pattern + "|" + PHONE.pattern, re.IGNORECASE)


def _text(value: object) -> str:
    return value if isinstance(value, str) else str(value or "")


def current_input(value: str) -> str:
    """Redact concrete credentials before the current input reaches a model.

    Phone numbers are intentionally left for the model's current-turn
    reasoning; :func:`redact` additionally removes them before persistence or
    an outbound reply.
    """

    text = _text(value)
    return ACCOUNT.sub("[contact]", SECRET.sub("[secret]", MORE_SECRET.sub("[secret]", text)))


def redact(value: str) -> str:
    """Remove credentials and direct contact values from stored/public text."""

    return PHONE.sub("[contact]", current_input(value))


__all__ = ["ACCOUNT", "CONTACT", "MORE_SECRET", "PHONE", "SECRET", "current_input", "redact"]
