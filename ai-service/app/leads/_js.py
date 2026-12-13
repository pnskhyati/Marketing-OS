"""Helpers that reproduce the JavaScript semantics the Node implementation relies on.

The Node code is the reference; results must match it exactly, so we mimic JS rather than
"fixing" it: Math.round rounds half up, Number() coercion, truthiness, ASCII \\b/\\w/\\d and the
JS whitespace set, and non-global String.replace replacing only the first match.
"""
from __future__ import annotations

import math
import re
from typing import Any

MISSING = object()  # a key that was absent (JS `undefined`), as opposed to None (JS `null`)

# JS \s / String.prototype.trim whitespace set
_WS_LIST = [
    " ", "\t", "\n", "\r", "\f", "\v", " ", " ", " ", " ", " ", " ", "　", "﻿",
] + [chr(c) for c in range(0x2000, 0x200B)]
WS_CHARS = "".join(_WS_LIST)
_WS_CLASS_BODY = "".join(re.escape(c) for c in _WS_LIST)
_NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


def js_re(pattern: str, ignore_case: bool = True) -> re.Pattern[str]:
    """Compile a JS-style pattern: ASCII \\b \\w \\d, and \\s / \\S use the JS whitespace set."""
    out: list[str] = []
    in_class = False
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\" and i + 1 < len(pattern):
            n = pattern[i + 1]
            if n == "s":
                out.append(_WS_CLASS_BODY if in_class else f"[{_WS_CLASS_BODY}]")
            elif n == "S" and not in_class:
                out.append(f"[^{_WS_CLASS_BODY}]")
            else:
                out.append(c + n)
            i += 2
            continue
        if c == "[" and not in_class:
            in_class = True
        elif c == "]" and in_class:
            in_class = False
        out.append(c)
        i += 1
    flags = re.ASCII | (re.IGNORECASE if ignore_case else 0)
    return re.compile("".join(out), flags)


def js_round(x: float) -> int:
    """Math.round: halves round toward +infinity."""
    return math.floor(x + 0.5)


def js_number(value: Any = None, missing: bool = False) -> float:
    """Number(value). `missing` (or MISSING) models an absent key (undefined -> NaN)."""
    if missing or value is MISSING:
        return math.nan
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        t = js_trim(value)
        if t == "":
            return 0.0
        if t in ("Infinity", "+Infinity"):
            return math.inf
        if t == "-Infinity":
            return -math.inf
        return float(t) if _NUM_RE.match(t) else math.nan
    return math.nan  # arrays / objects: out of scope for these payloads


def is_finite(x: float) -> bool:
    return not (math.isnan(x) or math.isinf(x))


def js_truthy(value: Any) -> bool:
    if value is None or value is MISSING or value is False:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return not (value == 0 or (isinstance(value, float) and math.isnan(value)))
    if isinstance(value, str):
        return value != ""
    return True  # objects / lists are truthy in JS, even when empty


def js_or(value: Any, fallback: Any) -> Any:
    """`value || fallback`."""
    return value if js_truthy(value) else fallback


def js_str(value: Any) -> str:
    """String(value) for the primitives we see."""
    if value is None:
        return "null"
    if value is MISSING:
        return "undefined"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def js_trim(s: str) -> str:
    return s.strip(WS_CHARS)


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))
