# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""When the notes read to answer a question disagree on its answer, the answer must report every value (CROW).

One typed question reads the passage of each note that is closest to the question; if it says the notes disagree,
the answer step gets a hint added to the question.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import re

from llmw2.bundle.tree import Note

__all__ = ["CONFLICT", "CONFLICT_HINT", "CONFLICT_MIN", "MAX_NOTES", "PASSAGE_CHARS", "ahead_chars", "conflict_state"]

CONFLICT_MIN = 0.4  # the probability that the notes disagree, above which the hint is added
PASSAGE_CHARS = 900
MAX_NOTES = 8

CONFLICT = "The notes do not all agree on the answer to the question: at least one gives a value that another contradicts."
CONFLICT_HINT = (  # added to the question of the answer step, after the history hint if there is one
    "(The notes may disagree on this. If two notes give different values for what the question asks, report every value, "
    "say which note gives which and which source is more recent, and do not pick one silently.)"
)

_WORD = re.compile(r"\w{3,}")
_BLANK_LINE = re.compile(r"\n\s*\n")


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


def _passage(question: str, note: Note) -> str:
    """The paragraph of the note that shares most words with the question (the first on a tie), cut."""
    paragraphs = [p.strip() for p in _BLANK_LINE.split(note.main_body()) if p.strip()]
    asked = _words(question)
    best = max(paragraphs, key=lambda p: len(asked & _words(p)), default="")  # max keeps the first of equals
    return best[:PASSAGE_CHARS]


def conflict_state(question: str, notes: list[Note], most: int | None = None) -> str:
    """The question and, for each of the first `MAX_NOTES` notes, its title and the passage closest to the question. `most`: the
    characters the state may take (`ahead_chars`); past them the longest passages are cut to one length, the shorter ones kept whole.
    With no `most` the state is as it always was."""
    shown = notes[:MAX_NOTES]
    heads = [f"### Note: {n.title}\n" for n in shown]
    passages = [_passage(question, n) for n in shown]
    if most is not None:
        passages = _within(passages, most - len(f"Question: {question}\n\n") - sum(map(len, heads)) - 2 * max(0, len(heads) - 1))
    return f"Question: {question}\n\n" + "\n\n".join(h + p for h, p in zip(heads, passages, strict=True))


def ahead_chars(question: str, found: list[Note], shown: int) -> int:
    """The characters of a conflict state on `shown` of the notes the search `found`, asked before the reordering chooses the ones
    read: the question, the block of the first note (the reordering keeps it first) and, for each other block, the mean block of the
    other notes found, which the reordering chooses from. About what a state on the notes it keeps takes: the question costs what it
    did when it was asked after the reordering."""
    blocks = [len(f"### Note: {n.title}\n{_passage(question, n)}") for n in found]
    shown = min(MAX_NOTES, shown, len(blocks))
    others = blocks[1:]
    mean = sum(others) // len(others) if others else 0
    return len(f"Question: {question}\n\n") + sum(blocks[:1]) + (shown - 1) * mean + 2 * max(0, shown - 1)


def _within(passages: list[str], room: int) -> list[str]:
    """The passages in `room` characters: whole when they fit, else each cut to the one length that fits them all (shorter ones whole)."""
    if sum(map(len, passages)) <= room:
        return passages
    least, most = 0, max(map(len, passages))
    while least < most:
        length = (least + most + 1) // 2
        least, most = (length, most) if sum(min(len(p), length) for p in passages) <= room else (least, length - 1)
    return [p[:least] for p in passages]
