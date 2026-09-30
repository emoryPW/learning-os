"""Output links: the one rule shared by records, timer confirmation and plan-block annotations.

A pasted link is trimmed of surrounding whitespace (a copied URL often carries a trailing newline). What remains
must be a plain http(s) URL with a host and no whitespace, control, format (zero-width, bidi override, BOM) or
separator characters anywhere: those are invisible in the UI and are how spoofed or header-injecting links hide.
"""

from __future__ import annotations

import unicodedata
from typing import Any
from urllib.parse import urlsplit

from .constants import MAX_TEXT_LEN

# Cc control, Cf format, Cs surrogate, Co private use, Cn unassigned, Z* separators
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs"})


def normalize_link(value: Any) -> str | None:
    """Return the trimmed link, or None for empty input. Raises ValueError (with a zh-CN reason) otherwise."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("产出链接必须是文本。")
    text = value.strip()
    if not text:
        return None
    if len(text) > MAX_TEXT_LEN:
        raise ValueError(f"产出链接太长（最多 {MAX_TEXT_LEN} 个字符）。")
    if any(ch.isspace() or unicodedata.category(ch) in _FORBIDDEN_CATEGORIES for ch in text):
        raise ValueError("产出链接里有空格、换行或不可见字符。")
    try:
        parts = urlsplit(text)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError for a malformed port
    except ValueError:
        raise ValueError("产出链接不是合法的网址。") from None
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise ValueError("产出链接必须以 http:// 或 https:// 开头，并包含网站地址。")
    return text
