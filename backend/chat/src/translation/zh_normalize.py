"""Normalize Chinese text to Traditional (Taiwan) characters.

Whisper and some translators emit Simplified characters. OpenCC's s2twp config maps
Simplified to Traditional with Taiwan-standard vocabulary (e.g. 软件 -> 軟體).
"""

from __future__ import annotations

from functools import lru_cache


@lru_cache(maxsize=1)
def _converter():
    # opencc-python-reimplemented is pure Python: no native build needed in Docker.
    from opencc import OpenCC

    return OpenCC("s2twp")


# OpenCC's s2twp keeps some Mainland-leaning forms that Taiwan readers do not use.
# Extend this map as benchmark output reveals more (keep it short and exact).
_TW_FIXUPS = {
    "賬戶": "帳戶",
    "賬號": "帳號",
    "賬單": "帳單",
    "賬目": "帳目",
}


def to_traditional(text: str) -> str:
    if not text:
        return text
    out = _converter().convert(text)
    for src, dst in _TW_FIXUPS.items():
        out = out.replace(src, dst)
    return out
