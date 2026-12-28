# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""When the notes read to answer a question do not agree, the answer is told of what kind the contrast is (CROW).

Two typed questions, asked together, read the passage of each note that is closest to the question; if either says so,
the answer step gets the hint of its case (`contrast`) added to the question, and the sentences of the notes closest to it,
by day (`voices`, no call).
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import math
import re
from collections import Counter
from collections.abc import Callable

from llmw2.agents.reading import DAY_LABEL, PLAIN, author_of, note_day
from llmw2.bundle.tree import Note, latest_source

__all__ = [
    "CONFLICT", "CONFLICT_MIN", "CONTRADICTED", "CONTRADICTED_MIN", "EXCLUDED_HINT", "MAX_NOTES", "OPEN_HINT", "OPEN_MARGIN",
    "PASSAGE_CHARS", "ahead_chars", "conflict_state", "contrast", "voices",
]

CONFLICT_MIN = 0.4  # the probability that the notes disagree, above which the hint is added
CONTRADICTED_MIN = 0.3  # ... and that of `CONTRADICTED`, above which it is added too
OPEN_MARGIN = 0.35  # disagreement above contradiction by more than this: people give different accounts, no fact rules one out
PASSAGE_CHARS = 900
MAX_NOTES = 8
VOICES = 5  # the sentences `voices` gives at most, one a note
VOICE_LEAST = 0.3  # ... each with at least this share of the best one's score
VOICE_CHARS = 260  # ... and cut to about this many characters
VOICES_LEAD = "What the notes say closest to the question, by day:"

CONFLICT = "The notes do not all agree on the answer to the question: at least one gives a value that another contradicts."
# asked in the same request as CONFLICT: what one note says happened may rule out what another states, with no value given twice
CONTRADICTED = "One note, while speaking of another matter, tells something that makes the direct answer of another note impossible."
OPEN_HINT = (  # added to the question of the answer step, after the history hint if there is one: people differ
    "(People or offices give different accounts of this, and no note settles it. Report every value or view, say "
    "who gives it, in which note, and which source is more recent, and do not declare one right, even if it is "
    "later or more precise. But if a later note tells that the thing itself has changed since, say what holds now "
    "and what it was before.)"
)
EXCLUDED_HINT = (  # ... or this one: a fact rules out what a note states
    "(One of the notes may tell something, while speaking of another matter or under another name, that rules out "
    "what another states about the same thing and the same time. Then the later, more concrete account holds: "
    "begin the answer with what holds, say from which fact it follows, and that the other note says otherwise. If "
    "all the notes can be true together, just answer the question.)"
)

_WORD = re.compile(r"\w{3,}")
_BLANK_LINE = re.compile(r"\n\s*\n")
_TERM = re.compile(r"\w+")
_SENTENCE_END = re.compile(r"(?<=[.!?;:])\s+|\n+")
# the line before a passage of a source, or before the text of a note that is its only source, with its author (`reading`)
_EXCERPT = re.compile(r"Source excerpt(?: \((\d{4}-\d\d-\d\d)(?:, .*)?\))?:")


def _terms(text: str) -> list[str]:
    """The words of a text as `voices` matches them: of three characters or more (or digits), by their first six."""
    return [w[:6] for w in _TERM.findall(text.lower()) if len(w) > 2 or w.isdigit()]


def _sentences(body: str) -> list[tuple[str, str]]:
    """The sentences of four words or more of a note's text, each with the day of the source excerpt it is in ("": none)."""
    out, day = [], ""
    for line in body.split("\n"):
        if label := _EXCERPT.fullmatch(line.strip()):  # whole, before the sentences: an author may hold a full stop
            day = label[1] or ""
            continue
        for piece in _SENTENCE_END.split(line):
            if not piece.startswith("Source excerpt") and len(piece.split()) >= 4:
                out.append((" ".join(piece.split()), day))
    return out


def voices(question: str, notes: list[Note], raw_day: Callable[[str], str | None] | None = None) -> str:
    """For each note the sentence closest to the question, the best of them set out by day with who says them; "" when fewer
    than two notes have one. A word weighs more the fewer sentences hold it, and counts in part when only the sentences around
    or the title of the note have it. No call, and no verdict."""
    texts = [(note, _sentences(note.main_body())) for note in notes]
    terms = [[set(_terms(s)) for s, _ in found] for _, found in texts]
    held = Counter(t for note_terms in terms for one in note_terms for t in one)
    count = sum(map(len, terms))
    weight = {t: math.log(1 + count / (1 + held[t])) for t in dict.fromkeys(_terms(question)) if held[t]}
    total = sum(weight.values()) or 1
    best: list[tuple[float, Note, str, str]] = []  # score, note, sentence, the day of its excerpt
    for (note, found), mine in zip(texts, terms, strict=True):
        title = set(_terms(note.title))
        scores = []
        for i, one in enumerate(mine):
            near = set().union(*mine[max(0, i - 1) : i + 2])
            scores.append(sum(w * (1 if t in one else 0.5 if t in near else 0.3 if t in title else 0) for t, w in weight.items()))
        if scores:
            i = scores.index(max(scores))
            best.append((scores[i] / total, note, *found[i]))
    least = VOICE_LEAST * max((b[0] for b in best), default=0)
    kept = sorted((b for b in best if b[0] >= least and b[0] > 0), key=lambda b: -b[0])[:VOICES]
    if len({note.rel for _, note, _, _ in kept}) < 2:
        return ""
    lines = []  # (day, line)
    for _, note, sentence, day in kept:
        day = day or note_day(note, raw_day).removeprefix(DAY_LABEL.format(day=""))
        says = ", ".join(x for x in (day, author_of(latest_source(note.frontmatter))) if x)
        if len(sentence) > VOICE_CHARS:
            sentence = sentence[:VOICE_CHARS].rsplit(" ", 1)[0] + "..."
        lines.append((day or "9999", f'- {says + ": " if says else ""}[{note.rel}] says "{sentence.translate(PLAIN)}"'))
    return "\n".join([VOICES_LEAD, *(line for _, line in sorted(lines, key=lambda x: x[0]))])


def contrast(disagree: float, contradicted: float) -> str:
    """What the probabilities of CONFLICT and CONTRADICTED say of the notes: "none", "open" (different accounts of the same
    thing) or "excluded" (one tells a fact that rules out what another states)."""
    if disagree <= CONFLICT_MIN and contradicted <= CONTRADICTED_MIN:
        return "none"
    return "open" if disagree - contradicted > OPEN_MARGIN else "excluded"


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
