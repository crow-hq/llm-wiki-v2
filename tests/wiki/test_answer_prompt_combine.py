# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The answer prompt asks the reader to work out what follows from the notes (combine, count, compute dates; an undated event took
place about when its source was written), and adds no wording that invites the reader to give up: small readers answer
"the notes do not ..." more often when the prompt says when to say so."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from llmw2.agents.prompts import Prompts

COMBINE = "- Work out what follows from the notes: combine facts from several notes, count, and compute dates and durations;"


def answer() -> str:
    return Prompts().render("researcher/answer", question="Q?", notes="N.")


def test_answer_asks_to_combine_count_and_date():
    text = answer()
    line = next(row for row in text.splitlines() if row.startswith(COMBINE))
    assert "an event that a note does not date took place about when its source was written or said." in line
    bullets = [row for row in text.splitlines() if row.startswith("- ")]
    assert bullets.index(line) == 2  # after citations and partial answers, before the outside-knowledge rule
    assert bullets[3].startswith("- Do not use knowledge from outside the notes")


def test_answer_adds_no_invitation_to_give_up():
    low = answer().lower()
    for phrase in ("do not answer", "cannot answer", "premise", "not enough information"):
        assert phrase not in low
