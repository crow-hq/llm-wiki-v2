# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Where a document comes from: the link between a raw copy, its notes and the original.

An `Origin` names one item at one source (a file in a folder, a OneDrive item, a mail).
Two ingests with the same `key` are two versions of the same original.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from llmw2.errors import InputError

REQUIRED = ("source", "account", "id")
_PLAIN_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def content_hash(text: str) -> str:
    """The hash recorded for a raw copy: "sha256:" and the hex digest of its UTF-8 text."""
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def format_at(moment: datetime) -> str:
    """The time of an event (`event_at` of a raw copy, of an entry of the journal), the one way it is written: UTC, `+00:00`, always
    with microseconds, so that the order of the strings is the order of the times. A time with no zone is refused (`InputError`):
    what it means depends on who reads it."""
    if not isinstance(moment, datetime):
        raise InputError("`at` is a datetime with a time zone")
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise InputError("`at` needs a time zone (a datetime that says its offset from UTC)")
    try:
        return moment.astimezone(UTC).isoformat(timespec="microseconds")
    except (OverflowError, ValueError) as e:
        raise InputError(f"`at` is out of range: {e}") from e


def format_day(moment: datetime) -> str:
    """The day of an event where it happened: the date of `moment` in its own time zone ("2023-05-08"), which `format_at` may move to
    another day (00:30 at +01:00 is the day before in UTC). Refused as `format_at` refuses."""
    format_at(moment)
    return moment.date().isoformat()


def given_at(event_at: str, event_day: str | None) -> str:
    """An `at` that `format_at` and `format_day` write as these two: the time in UTC or, when its day was another where it happened, at the
    nearest whole hour from UTC that has that day."""
    utc, day = datetime.fromisoformat(event_at), event_day or event_at[:10]
    ahead = 1 if day > event_at[:10] else -1
    zones = (timezone(timedelta(hours=ahead * h)) for h in range(24))
    return next((at.isoformat() for z in zones if (at := utc.astimezone(z)).date().isoformat() == day), event_at)


def parse_at(value: str | None) -> datetime | None:
    """Parse an ISO 8601 string into an aware datetime for `at`: a datetime with an offset is kept as is, a plain date
    `YYYY-MM-DD` becomes that day at 12:00 UTC, and None stays None. A datetime without an offset or anything else raises
    `InputError`."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise InputError("`at` must be an ISO 8601 date (YYYY-MM-DD) or datetime with a time zone offset")
    raw = value.strip()
    if _PLAIN_DATE.fullmatch(raw):
        try:
            day = date.fromisoformat(raw)
        except ValueError as e:
            raise InputError(f"`at` is not a valid date ({value!r}): {e}") from e
        return datetime(day.year, day.month, day.day, 12, 0, tzinfo=UTC)
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError as e:
        raise InputError(f"`at` must be an ISO 8601 date (YYYY-MM-DD) or datetime with a time zone offset, not {value!r}") from e
    format_at(moment)
    return moment


@dataclass(frozen=True)
class Origin:
    source: str  # connector name: "local", "onedrive", "outlook"
    account: str  # account or space the item belongs to ("" if the source has none)
    id: str  # stable id at the source: an item id, a message id, a relative path
    link: str | None = None  # URL or path that opens the original
    version: str | None = None  # the source's own version (eTag, mtime): equal means unchanged
    modified: str | None = None  # ISO timestamp of the original

    @property
    def key(self) -> str:
        return f"{self.source}:{self.account}:{self.id}"

    def to_dict(self) -> dict[str, str]:
        """The set fields as plain strings, ready for YAML or JSON."""
        fields = {
            "source": self.source,
            "account": self.account,
            "id": self.id,
            "link": self.link,
            "version": self.version,
            "modified": self.modified,
        }
        return {k: v for k, v in fields.items() if v is not None}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Origin:
        """Rebuild from `to_dict`; InputError when source, account or id is missing."""
        if missing := [k for k in REQUIRED if not isinstance(data.get(k), str)]:
            raise InputError(f"origin is missing: {', '.join(missing)}")
        optional = {k: str(data[k]) for k in ("link", "version", "modified") if data.get(k) is not None}
        return cls(data["source"], data["account"], data["id"], **optional)


@dataclass
class OriginRecord:
    """What the wiki holds for one origin key: its latest raw copy cited by a note and the notes that cite any copy."""

    raw: str  # bundle path of the latest raw copy cited by a note ("/raw/…")
    hash: str | None  # of that copy; None for copies saved before hashes were kept
    version: str | None
    removed: bool  # that copy is marked as deleted at the source
    notes: list[str] = field(default_factory=list)  # bundle paths; those citing the latest copy come last
