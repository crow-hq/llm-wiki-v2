# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The day a document was given (`event_day`, `event_at`), read as a date: what the passages of an answer name."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import re
from datetime import date


def day_of(value: object) -> date | None:
    """The day an `event_day` ("2023-05-08") or an `event_at` ("2023-05-08T13:56:00.000000+00:00") starts with; None for anything else."""
    m = re.match(r"\s*['\"]?(\d{4})-(\d{2})-(\d{2})", str(value or ""))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
