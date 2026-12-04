# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The sources a question names as a set (`answer_sources`): by a date of theirs (a day, a month, a year or an interval) or by the value
of a "Key: value" field at the head of their text (a source, a journal, a type). An answer reads a passage of each of them before the
passages ranked by their words, when the set is small enough to be read whole and the question names it by a date, or names a single
source. Code only: no call.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import re
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from typing import TypeVar

T = TypeVar("T")

_NAMES = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
# the months in the other language whose dates the library reads (as `revisions` does): full names only, no abbreviation
_OTHER = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre"]
MONTHS = (
    {name: i + 1 for i, name in enumerate(_NAMES)}
    | {name[:3]: i + 1 for i, name in enumerate(_NAMES)}
    | {"sept": 9}
    | {name: i + 1 for i, name in enumerate(_OTHER)}
)
# a month named in full that no date of the question takes: those that are also common English words ("may", "march", "august") only
# capitalized, lower case they are those words
_WORD_MONTHS = ("may", "march", "august")
_LOOSE_MONTH = re.compile(
    r"\b(?:(?i:"
    + "|".join(n for n in [*_NAMES, *_OTHER] if n not in _WORD_MONTHS)
    + ")|"
    + "|".join(f"{n.capitalize()}|{n.upper()}" for n in _WORD_MONTHS)
    + r")\b"
)
_MONTH = r"(?P<mn>" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?"
_YEAR = r"(?P<y>(?:1[89]|20)\d\d)"
# (pattern, what it names: a day, a month or a year); at a place of the text the first that matches wins
_DATES = [
    (re.compile(rf"\b{_YEAR}-(?P<m>\d\d)-(?P<d>\d\d)\b"), "d"),
    (re.compile(rf"\b{_YEAR}/(?P<m>\d\d)/(?P<d>\d\d)\b"), "d"),
    (re.compile(rf"\b{_MONTH}\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?,?\s+{_YEAR}\b", re.IGNORECASE), "d"),
    (re.compile(rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH},?\s+{_YEAR}\b", re.IGNORECASE), "d"),
    (re.compile(rf"\b{_MONTH},?\s+(?:of\s+)?{_YEAR}\b", re.IGNORECASE), "m"),
    (re.compile(rf"\b{_YEAR}\b"), "y"),
]
_BETWEEN = re.compile(
    r"\b(?:between|from)\s+(?P<a>.{4,40}?)\s+(?:and|to|until)\s+(?P<b>.{4,40}?)"
    r"(?=[.;?]|,(?!\s*(?:1[89]|20)\d\d)|\s+(?:in|on|by|who|which|what|that)\b|$)",
    re.IGNORECASE,
)
# a field at the head of a source: a key of one to three words, the first capitalized, then its value on the same line
_FIELD = re.compile(r"^([A-Z][A-Za-z]+(?: [A-Za-z]+){0,2}):[ \t]+(\S.{0,120})$")
_DATE_LIKE = re.compile(r"^[\d\s:/.,TZ+-]+$")
_WORDS = re.compile(r"[^\W_]+")
FIELD_WORDS = 8  # the longest value of a field, in words: a longer one is a sentence, not an attribute


def _dates(text: str) -> list[tuple[date, date]]:
    """The dates of a text as (first day, last day), in their order; at each place the most precise form that matches."""
    return [(first, last) for _, _, first, last in _found(text)]


def _found(text: str) -> list[tuple[int, int, date, date]]:
    """`_dates` with where each date is in the text (start, end)."""
    found: list[tuple[int, int, date, date]] = []
    used: list[tuple[int, int]] = []
    for pattern, kind in _DATES:
        for m in pattern.finditer(text):
            if any(a < m.end() and m.start() < b for a, b in used):
                continue
            g = m.groupdict()
            year = int(g["y"])
            month = int(g["m"]) if g.get("m") else MONTHS.get((g.get("mn") or "").lower().rstrip("."), 0)
            try:
                if kind == "d":
                    first = last = date(year, month, int(g["d"]))
                elif kind == "m":
                    first = date(year, month, 1)
                    last = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
                else:
                    first, last = date(year, 1, 1), date(year, 12, 31)
            except ValueError:
                continue
            found.append((m.start(), m.end(), first, last))
            used.append((m.start(), m.end()))
    return sorted(found)


def periods(question: str) -> list[tuple[date, date]]:
    """The periods a question names, as (first day, last day): each "between/from A and/to B" as one (B lending its year to A:
    "from March to May 2023"), then each other date, a day, a month or a year."""
    return _periods(question)[0]


def _periods(question: str) -> tuple[list[tuple[date, date]], bool]:
    """`periods`, and whether they say all the question names of a date: False when a month it names in full is part of none of
    them ("tra marzo e maggio 2023", where only "maggio 2023" is a date the code reads): the period would not be the one asked."""
    out: list[tuple[date, date]] = []
    spans: list[tuple[int, int]] = []
    for m in _BETWEEN.finditer(question):
        a, b = _dates(m["a"]), _dates(m["b"])
        if not b:
            continue
        if not a:
            a = _dates(f"{m['a']} {b[0][0].year}")
        if a:
            out.append((min(a[0][0], b[0][0]), max(a[-1][1], b[-1][1])))
            spans.append((m.start(), m.end()))
    rest = question
    for start, end in spans:  # blanked, so that what is left keeps its places (dates match across spaces as across one)
        rest = f"{rest[:start]}{' ' * (end - start)}{rest[end:]}"
    found = _found(rest)
    taken = [*spans, *((a, b) for a, b, _, _ in found)]  # where the periods are in the question
    loose = any(not any(a <= m.start() < b for a, b in taken) for m in _LOOSE_MONTH.finditer(question))
    return out + [(first, last) for _, _, first, last in found], not loose


def norm(text: str) -> str:
    """Lowercase words, one space between them."""
    return " ".join(w.lower() for w in _WORDS.findall(text))


def fields(text: str) -> dict[str, str]:
    """The "Key: value" lines at the head of a source's text (after its front matter and at most two lines, such as a title; up to a
    blank line or another line): short values only (at most FIELD_WORDS words, not a date, not an address), keyed by the key in lower
    case. A key that starts more than one line of the head is not a field of the source: it names a speaker of a dialogue, or the
    label of a list."""
    body = text.split("\n---\n", 1)[1] if text.startswith("---") and "\n---\n" in text else text
    out: dict[str, str] = {}
    seen: dict[str, int] = {}  # the lines of the head each key starts
    lines = 0
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            if out:
                break
            continue
        if m := _FIELD.match(stripped):
            key, value = m[1].lower(), m[2].strip()
            seen[key] = seen.get(key, 0) + 1
            if len(value.split()) <= FIELD_WORDS and not _DATE_LIKE.match(value) and "://" not in value:
                out[key] = value
        elif out or lines > 1:
            break
        lines += 1
    return {key: value for key, value in out.items() if seen[key] == 1}


def named(
    question: str, sources: Sequence[T], day_of: Callable[[T], str], fields_of: Callable[[T], dict[str, str]], most: int
) -> list[T]:
    """The sources of the set the question names, in their order: those with the most of the attributes it names (a period of
    `periods` that holds their day, `day_of`, an ISO date or ""; the value of one of their `fields_of`, its words in the question,
    values of the same field counting as one), when at least one has one. None when they are more than `most` (the set would not be
    read whole) or more than half of the sources (an attribute nearly all have names no set), and none unless the question names a
    date or the set is a single source: a question that names where its sources come from most often asks about what they say. No
    date at all when a month the question names in full is in none of its periods (`_periods`): the date it names is not read with
    precision, and a wider set (the whole year) would be read in its place; a field it names still names its set."""
    names: dict[str, Callable[[T], bool]] = {}
    spans, whole = _periods(question)
    if spans and whole:  # a date the code does not read with precision names nothing: better no date than a wider set

        def dated(source: T) -> bool:
            day = day_of(source)[:10]
            return bool(day) and any(first.isoformat() <= day <= last.isoformat() for first, last in spans)

        names["date"] = dated
    asked = f" {norm(question)} "
    values: dict[str, set[str]] = {}
    for source in sources:
        for key, value in fields_of(source).items():
            v = norm(value)
            if len(v) >= 3 and (f" {v} " in asked or f" {v}s " in asked):
                values.setdefault(key, set()).add(v)
    for key, vs in values.items():
        names[key] = lambda source, key=key, vs=vs: norm(fields_of(source).get(key, "")) in vs  # type: ignore[misc]
    if not names:
        return []
    hits = [sum(has(source) for has in names.values()) for source in sources]
    best = max(hits, default=0)
    chosen = [source for source, hit in zip(sources, hits, strict=True) if hit == best and hit > 0]
    if not chosen or len(chosen) > most or len(chosen) > len(sources) / 2:
        return []
    return chosen if "date" in names or len(chosen) == 1 else []
