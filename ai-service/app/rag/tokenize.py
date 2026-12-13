"""Tokenizer shared by search and gap clustering. Port of tokenize()/stem() in backend/rag.js."""
from __future__ import annotations

import re

STOPWORDS = frozenset(
    (
        "a an and are as at be but by can could do does for from had has have how i if in into is it its just may me my no not of on or our "
        "please should so than that the their them then there these they this to up us was we were what when where which who why will with would you your "
        "tell know want need get got hi hello hey thanks thank ok okay yes about also any some very much"
    ).split(" ")
)

_STRIP = re.compile(r"[^a-z0-9\s₹$]")
_WS = re.compile(r"\s+")


def stem(t: str) -> str:
    if len(t) > 4 and t.endswith("ies"):
        return t[:-3] + "y"
    if len(t) > 5 and t.endswith("ing"):
        return t[:-3]
    if len(t) > 4 and t.endswith("ed"):
        return t[:-2]
    if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def tokenize(text: object) -> list[str]:
    s = "" if text is None else str(text)
    s = _STRIP.sub(" ", s.lower())
    return [stem(t) for t in _WS.split(s) if len(t) > 1 and t not in STOPWORDS]
