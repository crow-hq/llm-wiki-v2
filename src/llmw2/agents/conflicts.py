# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""When the notes read to answer a question do not agree, the answer is told so (CROW).

The classifier is asked whether the passage of each note closest to the question gives a different account that no fact
settles (`contrast`): then the answer step gets OPEN_HINT and the sentences of the notes closest to the question, by day
(`voices`, no call).

With `answer_refute` it also tries to refute what would be answered (`trial`): the sentences of the first note closest to the
question against other texts, those a search for their own words finds among them. When one of these cannot hold together with
them, the answer step gets the two set side by side (`side_by_side`) and the hint of `refuted_hint`. When the thing changed
with time (`contrast`), it gets instead what the notes tell of it by day (`by_day`) and CHANGED_HINT. Then each note is shown to
the classifier with its day, who speaks and, when made of more sources, their own words (`told`), and one request asks all of
it beside the reordering (`together`): which texts help, whether they disagree and how they stand to each other (`STANDING`),
and which makes the statement impossible. Where that request cannot go out, the questions are asked apart.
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
from dataclasses import dataclass, replace
from typing import Any

from llmw2.agents.reading import DAY_LABEL, PLAIN, author_of, note_day
from llmw2.bundle.store import body_hash
from llmw2.bundle.tree import CHANGED_BY, PENDING, Note, arc_state, arcs_of, is_raw, latest_source, note_sources, source_day
from llmw2.passageindex import latest_raws

__all__ = [
    "CHANGED_HINT", "CONFLICT", "CONFLICT_MIN", "CONTRADICTED", "CONTRADICTED_MIN", "EXCLUDED_HINT", "HELPS_MIN", "MAX_NOTES",
    "OPEN_BIAS", "OPEN_HINT", "OPEN_MARGIN", "OPEN_WEIGHTS", "PASSAGE_CHARS", "RAW_MOST", "REFUTED_HINT", "REFUTED_MIN",
    "REFUTED_SURE", "REFUTED_TIMED_HINT", "REFUTED_TIMED_UNSURE_HINT", "REFUTED_UNSURE_HINT", "STANDING", "STANDINGS",
    "TEXTS_CONFLICT", "TEXTS_CONTRADICTED", "TEXTS_STANDING", "Refutation", "Sifting", "Together", "Told", "Trial", "ahead_chars",
    "askable", "by_day", "conflict_state", "contrast", "refuted_hint", "side_by_side", "sifting", "together",
    "told", "trial", "voices",
]

CONFLICT_MIN = 0.4  # the probability that the notes disagree, above which the hint is added
CONTRADICTED_MIN = 0.3  # ... and that of `CONTRADICTED`, above which it is added too
OPEN_MARGIN = 0.35  # disagreement above contradiction by more than this: people give different accounts, no fact rules one out
# ... with `STANDING`: the weights of the log odds of the probabilities, and the bias, above whose sum the accounts are open.
# Fitted on written scenarios with the default classifier: no weight is to be read alone
OPEN_WEIGHTS = {"disagree": 0.5, "contradicted": -2.0, "accounts": 2.0, "agree": -1.5, "ruled_out": 1.0, "changed": 0.5}
OPEN_BIAS = -3.5
HELPS_MIN = 0.5  # the probability that a text helps the answer, above which who wrote it counts (`contrast`, `one_voice`)
RAW_MOST = 200_000  # bytes of a raw copy that `told` reads at most
PASSAGE_CHARS = 900
PASSAGES = 4  # ... and, of a note made of more sources, at most this many paragraphs share them
MAX_NOTES = 8
VOICES = 5  # the sentences `voices` gives at most, one a note
VOICE_LEAST = 0.3  # ... each with at least this share of the best one's score
VOICE_CHARS = 260  # ... and cut to about this many characters
VOICES_LEAD = "What the notes say closest to the question, by day:"
REFUTED_MIN = 0.06  # the score of a text against the statement above which the two are set side by side
REFUTED_SURE = 0.1  # ... and above which the hint takes for granted that they are about the same thing
TRIAL_NOTES = 4  # the statement is of one of the first notes found, and the others of these are texts set against it
TRIAL_MORE = 4  # ... with at most this many of those that a search for the words of the statement finds
TRIAL_SEARCH = 12  # ... among this many results
STATEMENT_SENTENCES = 3
STATEMENT_CHARS = 400  # each sentence of the statement, cut
TEXT_CHARS = 700  # each text set against it, cut
TEXT_SENTENCES = 12  # the sentences of the text that refutes, at most, that are asked about one by one (`sifting`)
SENTENCE_LEAST = 12  # ... each longer than this many characters
DECISIVE = 3  # ... and at most this many of them quoted
DECISIVE_SHARE = 0.5  # ... each with at least this share of the highest probability
SIDES_LEAD = "Two things the notes tell, set side by side:"
BY_DAY_LEAD = "What the notes tell of it, by day:"
BY_DAY_MORE = 2  # ... the statement, the text that differs and, of the other texts that do, at most this many (`by_day`)
NO_DAY = "(no day)"  # ... a line whose day is not known, after the others

CONFLICT = "The notes do not all agree on the answer to the question: at least one gives a value that another contradicts."
# asked in the same request as CONFLICT: what one note says happened may rule out what another states, with no value given twice
CONTRADICTED = "One note, while speaking of another matter, tells something that makes the direct answer of another note impossible."
TEXTS_CONFLICT = CONFLICT.replace("The notes do", "The texts do")  # as `together` asks them, of its numbered texts
TEXTS_CONTRADICTED = CONTRADICTED.replace("One note", "One text").replace("another note", "another text")
STANDING = "How do the notes stand to each other on what the question asks?"  # a Choice, asked with them (`answer_refute`)
STANDINGS: dict[str, str] = {
    "agree": "They can all be true together.",
    "accounts": "Different people give different accounts or opinions of the same thing, and none of them is shown to be wrong.",
    "ruled_out": (
        "A fact told in one of them, while speaking of another matter, shows that what another states did not happen or is not so."
    ),
    "changed": "The thing has changed between one and another: each was right when it was written.",
}
TEXTS_STANDING = STANDING.replace("the notes", "the texts")
OPEN_HINT = (  # added to the question of the answer step, after the history hint if there is one: people differ
    "(People or offices give different accounts of this, and no note settles it. Report every value or view, say "
    "who gives it, in which note, and which source is more recent, and do not declare one right, even if it is "
    "later or more precise. But if a later note tells that the thing itself has changed since, say what holds now "
    "and what it was before.)"
)
EXCLUDED_HINT = (  # ... or this one (no refutation to show): a fact rules out what a note states
    "(One of the notes may tell something, while speaking of another matter or under another name, that rules out "
    "what another states about the same thing and the same time. Then the later, more concrete account holds: "
    "begin the answer with what holds, say from which fact it follows, and that the other note says otherwise. If "
    "all the notes can be true together, just answer the question.)"
)
CHANGED_HINT = (  # ... or this one: a thing that changed with time (`answer_refute`), after `by_day`
    "(What the notes say of this may have changed with time. First work out the time each speaks of: it is not always the "
    "day it was written, since a note may recall how things were before, or announce how they will be from a later day. If the "
    "notes add up or speak of different things, or the question asks when or how it changed, just answer it from them. If "
    "the question asks about a time of its own (a day, a period, before, at first), answer with what held then. Otherwise the "
    "answer is what the latest note that tells how things are on its own day says of them, even if it only mentions them in "
    "passing: begin with that, say who says it and when, then what the other notes say. A change announced for later holds "
    "from its day on: say which day, and if that day has already come, begin with it. Say that it changed only if a note says "
    "so. One exception: if a later account by someone else says that it was already so at the time of an earlier one that says "
    "otherwise, the two disagree: report both, with who says each, and choose neither. Who corrects their own words is to be "
    "believed.)"
)
# The hints of the two texts `side_by_side`, in pieces: the second rules out the first. The "timed" ones also weigh the time each
# speaks of, when the classifier finds "changed" likelier than "ruled_out"
_REFUTED_CHECK = (
    "(Before answering, look at the two things set side by side after the notes, and check whether the first can be "
    "true if the second is. If it cannot, the second holds, even though it speaks of another matter, and even if "
    "the first is signed, official or closer to the question: begin the answer with what holds, say from which fact "
    "it follows, and that the other note says otherwise. "
)
_REFUTED_TIMES = (
    "But if the two tell how the same thing was at different times (how it was before, how it is from a day on), each holds "
    "for its own: answer for the time the question asks about. "
)
_REFUTED_ELSE = "If both can be true, answer the question from the notes and do not mention this check.)"
_UNSURE_CHECK = (  # ... and these when the classifier is less sure
    "(Two things from the notes are set side by side after them, because the second might make the first "
    "impossible; often they have nothing to do with each other. Before answering, check whether the first can be "
    "true if the second is. Only if it cannot, the second holds, even though it speaks of another matter, and even "
    "if the first is signed, official or closer to the question: begin the answer with what holds, with the value "
    "that follows from it if the question asks for one, say from which fact it follows, and that the other note "
    "says otherwise. "
)
_UNSURE_ELSE = (
    "If both can be true, or they are about different things, answer the question from the notes as if the two had not "
    "been set side by side: say nothing of this check, and do not say that a note says otherwise.)"
)
REFUTED_HINT = _REFUTED_CHECK + _REFUTED_ELSE
REFUTED_TIMED_HINT = _REFUTED_CHECK + _REFUTED_TIMES + _REFUTED_ELSE
REFUTED_UNSURE_HINT = _UNSURE_CHECK + _UNSURE_ELSE
REFUTED_TIMED_UNSURE_HINT = _UNSURE_CHECK + _REFUTED_TIMES + _UNSURE_ELSE

_WORD = re.compile(r"\w{3,}")
_BLANK_LINE = re.compile(r"\n\s*\n")
_HEADING = re.compile(r"^#{1,6}[ \t].*$", re.MULTILINE)
_TERM = re.compile(r"\w+")
_SENTENCE_END = re.compile(r"(?<=[.!?;:])\s+|\n+")
_QUOTED_END = re.compile(r"(?<=[.!?;])\s+")  # between the sentences of a quoted text, its whitespace already joined
_CJK_SENTENCE_END = re.compile(r"(?<=[.!?;:])\s+|(?<=[。！？｡])(?![。！？｡”’」』）】])\s*|\n+")  # noqa: RUF001
_UNSPACED_RE = re.compile(
    "["
    + "".join(
        f"{chr(a)}-{chr(b)}"
        for a, b in ((0x3040, 0x30FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF), (0xFF66, 0xFF9F))
    )
    + "]"
)
_HEADING_BREAK = re.compile(r"^(?=###[ \t])", re.MULTILINE)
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


def _picked(question: str, notes: list[Note]) -> list[tuple[float, Note, str, str]]:
    """The notes `voices` takes, the best first: of each its score, the sentence closest to the question and the day of the
    source excerpt it is in. A word weighs more the fewer sentences hold it, and counts in part when only the sentences around
    or the title of the note have it."""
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
    return sorted((b for b in best if b[0] >= least and b[0] > 0), key=lambda b: -b[0])[:VOICES]


def voices(question: str, notes: list[Note], raw_day: Callable[[str], str | None] | None = None) -> str:
    """For each note the sentence closest to the question (`_picked`), the best of them set out by day with who says them; ""
    when fewer than two notes have one. No call, and no verdict."""
    kept = _picked(question, notes)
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


def contrast(disagree: float, contradicted: float, kind: dict[str, float] | None = None, *, one_voice: bool = False) -> str:
    """What the probabilities of CONFLICT and CONTRADICTED say of the notes: "none", "open" (different accounts of the same
    thing), "excluded" (one tells a fact that rules out what another states) or, only with `kind`, "changed" (the thing changed with
    time). `kind`: the probabilities of `STANDINGS`, when asked. The answer takes "open" and "changed" from it; whether a fact rules
    another out is asked apart (`trial`). `one_voice`: one author wrote them all, on more than one day: the accounts are not open,
    unless the likeliest answer is that people differ (an author may report what others say)."""
    if disagree <= CONFLICT_MIN and contradicted <= CONTRADICTED_MIN:
        return "none"
    if kind is None:
        return "open" if disagree - contradicted > OPEN_MARGIN else "excluded"
    likeliest = max(kind, key=kind.__getitem__) if kind else ""
    other = "changed" if likeliest == "changed" else "excluded"  # what it is when the accounts are not open
    if one_voice and likeliest not in ("", "accounts"):
        return other
    said = {**kind, "disagree": disagree, "contradicted": contradicted}
    lean = OPEN_BIAS + sum(weight * _log_odds(said[name]) for name, weight in OPEN_WEIGHTS.items() if name in said)
    return "open" if lean > 0 else other


def _log_odds(p: float) -> float:
    p = min(max(p, 0.01), 0.99)
    return math.log(p / (1 - p))


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


def _sections(note: Note) -> list[list[str]]:
    """The paragraphs of the note by section, a Markdown heading opening one; headings and empty sections are left out."""
    split = ([p.strip() for p in _BLANK_LINE.split(part) if p.strip()] for part in _HEADING.split(note.main_body()))
    return [s for s in split if s]


def _merged(note: Note) -> bool:
    """Whether the note may hold two accounts of a thing: two sources and two paragraphs at least."""
    return len(note_sources(note.frontmatter)) >= 2 and sum(map(len, _sections(note))) >= 2


def askable(notes: list[Note]) -> bool:
    """Whether there is something to compare in these notes: two notes, or one made of more sources."""
    return len(notes) >= 2 or any(map(_merged, notes))


def _closest(asked: set[str], text: str) -> str:
    """The paragraph of `text` that shares most words with `asked`, the first of equals; "" when it has none."""
    paragraphs = [p.strip() for p in _BLANK_LINE.split(text) if p.strip()]
    return max(paragraphs, key=lambda p: len(asked & _words(p)), default="")  # max keeps the first of equals


def _passage(question: str, note: Note, chars: int = PASSAGE_CHARS, *, merged: bool = True) -> str:
    """The paragraph of the note that shares most words with the question (the first on a tie), cut to `chars`.

    With `merged`, of a note made of more sources, a new fact may sit apart from the old one: after that paragraph, the closest
    of each other section, on a tie the last first, where what came later ends up; with one section, its second closest. They
    share the characters of a passage, the longest cut to one length.
    """
    asked = _words(question)

    def shared(paragraph: str) -> int:
        return len(asked & _words(paragraph))

    if not merged or not _merged(note):
        return _closest(asked, note.main_body())[:chars]
    sections = _sections(note)
    if len(sections) == 1:
        picked = sorted(sections[0], key=shared, reverse=True)[:2]  # stable: the first of equals stays first
    else:
        best = [max(s, key=shared) for s in sections]
        top = max(range(len(best)), key=lambda i: shared(best[i]))
        others = sorted((i for i in range(len(best)) if i != top), key=lambda i: (-shared(best[i]), -i))
        picked = [best[i] for i in (top, *others)]
    picked = picked[:PASSAGES]
    return "\n\n".join(_within(picked, chars - 2 * (len(picked) - 1)))  # a long one does not leave the others out


@dataclass(frozen=True)
class Told:
    """A note as the classifier is shown it (`told`): with the labels of who says what and when (`text`), and without them, in
    TEXT_CHARS, as the answer quotes it when it refutes (`plain`)."""

    text: str
    plain: str


def _told(labels: list[str], passages: list[str]) -> Told:
    plain = [p for passage in passages for p in passage.split("\n\n")]  # each cut alike, so that a later one is not lost
    text = "\n\n".join(label + passage for label, passage in zip(labels, passages, strict=True))
    return Told(text, "\n\n".join(_within(plain, TEXT_CHARS - 2 * (len(plain) - 1))))


def _label(source: dict[str, Any]) -> str:
    known = ", ".join(x for x in (source_day(source), author_of(source)) if x)
    return f"({known}) " if known else ""


def _sources_say(note: Note) -> bool:
    """Whether the sources of a note still say what it says: its body is the one that was generated. With no hash written (a note
    written by hand, or made elsewhere) they are taken to for a note of one source, and for an entry not filed yet."""
    generated = note.frontmatter.get("generated")
    written = generated.get("body_hash") if isinstance(generated, dict) else None
    if written:
        return bool(written == body_hash(note.main_body()))
    return note.rel.startswith(PENDING) or len(note_sources(note.frontmatter)) < 2


def _who(note: Note) -> set[tuple[str, str]]:
    """The author and the day of each source of a note; an unknown author when it has none, or when they no longer say what it says."""
    sources = note_sources(note.frontmatter) if _sources_say(note) else []
    return {(author_of(s), source_day(s)) for s in sources} or {("", "")}


def _latest(note: Note) -> list[dict[str, Any]]:
    """The sources of a note but the raw copies that a later one of the same origin replaces (`latest_raws`)."""
    kept = set(latest_raws(note, every=True))
    return [
        s
        for s in note_sources(note.frontmatter)
        if not (isinstance(s.get("origin"), dict) and is_raw(s.get("resource")) and str(s["resource"]) not in kept)
    ]


def told(question: str, note: Note, read_raw: Callable[[str], str | None]) -> Told:
    """The note's paragraph closest to the question with the day and author of its source; of a note made of more sources, the
    closest paragraph of each of the latest PASSAGES raw copies (one of each origin), oldest first, in PASSAGE_CHARS. `read_raw`: a raw
    copy ("/raw/…"), None when it cannot be read; with none to read, and for a note whose sources no longer say what it says
    (`_sources_say`), the passages of its body, with no label."""
    if not _sources_say(note):
        return _told([""], [_passage(question, note)])
    sources = sorted(_latest(note), key=source_day)[-PASSAGES:]  # stable, those with no day first
    if len(sources) < 2:
        return _told([_label(sources[0]) if sources else ""], [_passage(question, note, merged=False)])
    asked = _words(question)
    labels, passages = [], []
    for source in sources:
        if paragraph := _closest(asked, read_raw(str(source.get("resource") or "")) or ""):
            labels.append(_label(source))
            passages.append(paragraph)
    if not passages:
        return _told([""], [_passage(question, note)])
    return _told(labels, _within(passages, PASSAGE_CHARS - 2 * (len(passages) - 1)))


def conflict_state(
    question: str,
    notes: list[Note],
    most: int | None = None,
    *,
    merged: bool = True,
    say: Callable[[Note], str] | None = None,
) -> str:
    """The question and, for each of the first `MAX_NOTES` notes, its title and the passage closest to the question. `most`: the
    characters the state may take (`ahead_chars`); past them the longest passages are cut to one length, the shorter ones kept whole.
    With no `most` the state is as it always was. `say`: what is shown of each note, in place of its passage."""
    shown = notes[:MAX_NOTES]
    heads = [f"### Note: {n.title}\n" for n in shown]
    passages = [say(n) if say is not None else _passage(question, n, merged=merged) for n in shown]
    if most is not None:
        passages = _within(passages, most - len(f"Question: {question}\n\n") - sum(map(len, heads)) - 2 * max(0, len(heads) - 1))
    return f"Question: {question}\n\n" + "\n\n".join(h + p for h, p in zip(heads, passages, strict=True))


def ahead_chars(question: str, found: list[Note], shown: int) -> int:
    """The characters of a conflict state on `shown` of the notes the search `found`, asked before the reordering chooses the ones
    read: the question, the block of the first note (the reordering keeps it first) and, for each other block, the mean block of the
    other notes found, which the reordering chooses from. About what a state on the notes it keeps takes: the question costs what it
    did when it was asked after the reordering."""
    blocks = [len(f"### Note: {n.title}\n{_passage(question, n, merged=False)}") for n in found]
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


def _stated(body: str) -> str:
    """The text without the headers of its Markdown tables: a header names the columns and states nothing."""
    lines = body.split("\n")

    def rule(i: int) -> bool:
        line = lines[i].strip() if i < len(lines) else ""
        return line.startswith("|") and set(line) <= set("|-: ")

    return "\n".join(x for i, x in enumerate(lines) if not (x.strip().startswith("|") and (rule(i) or rule(i + 1))))


@dataclass(frozen=True)
class Refutation:
    """The text the classifier finds hardest to hold together with a statement."""

    score: float
    note: Note  # of the statement
    statement: list[str]
    by: Note  # of the text
    text: str
    own: bool  # the text is another part of `note`
    scores: dict[str, float]  # the path of each text's note -> its score
    others: tuple[tuple[Note, str], ...] = ()  # the other texts that differ from the statement too, the highest first (`by_day`)
    pieces: tuple[str, ...] = ()  # the sentences of `text` when `sifting` picked them, apart, as `by_day` takes them


@dataclass(frozen=True)
class Trial:
    """A statement of a note and the texts set against it, asked of the classifier in one request (`state`, `questions`)."""

    note: Note
    statement: list[str]
    texts: list[tuple[Note, str, bool]]  # note, text, whether another part of `note`
    state: str
    questions: dict[str, str]

    def judge(self, probabilities: dict[str, float]) -> Refutation:
        """The text with the highest score (the first on a tie): likely to make the statement impossible, unlikely to hold with it."""
        scores = [probabilities[f"a{i}"] * (1 - probabilities[f"b{i}"]) for i in range(len(self.texts))]
        best = scores.index(max(scores))
        by, text, own = self.texts[best]
        each = {note.rel: score for (note, _, _), score in zip(self.texts, scores, strict=True)}
        least = max(REFUTED_SURE, 0.5 * scores[best])  # half of the best, and more than REFUTED_SURE
        rest = [i for i, score in enumerate(scores) if i != best and score > REFUTED_SURE and score >= least]
        others = tuple(self.texts[i][:2] for i in sorted(rest, key=lambda i: -scores[i]))  # stable: the first of equals
        return Refutation(scores[best], self.note, self.statement, by, text, own, each, others)


def _superseded(note: Note) -> bool:
    """Whether later documents replaced or withdrew `note`: a superseded note must never refute another."""
    return arc_state(arcs_of(note.frontmatter, CHANGED_BY)) == "superseded"


def _trial_terms(text: str) -> list[str]:
    """`_terms` with support for unspaced CJK text when present."""
    if not _UNSPACED_RE.search(text):
        return _terms(text)
    return _terms(text) + _UNSPACED_RE.findall(text)


def _trial_sentences(body: str) -> list[tuple[str, str]]:
    """`_sentences` with support for unspaced CJK text when present."""
    if not _UNSPACED_RE.search(body):
        return _sentences(body)
    out, day = [], ""
    for line in body.split("\n"):
        if label := _EXCERPT.fullmatch(line.strip()):
            day = label[1] or ""
            continue
        for piece in _CJK_SENTENCE_END.split(line):
            if not piece.startswith("Source excerpt") and (len(piece.split()) >= 4 or len(_UNSPACED_RE.findall(piece)) >= 4):
                out.append((" ".join(piece.split()), day))
    return out


def _safe_title(title: str) -> str:
    return " ".join(title.split())


def _safe_text(text: str) -> str:
    return _HEADING_BREAK.sub("> ", text)


def trial(
    question: str,
    found: list[Note],
    search: Callable[[str, int], list[Note]] | None,
    *,
    terms_text: str | None = None,
) -> Trial | None:
    """What may be answered, from the first non-external of the `found` notes, against the others and those `search` finds with its
    words; None when there is no statement or no text to set against it. An external note (`Note.external`) is neither: a text the
    user neither said nor wrote must not overturn a note. A superseded note never refutes another. No model call."""
    first = [n for n in found if not n.external][:TRIAL_NOTES]
    if not first:
        return None
    note = first[0]
    asked = set(_trial_terms(terms_text or question))
    sentences = list(dict.fromkeys(s for s, _ in _trial_sentences(_stated(note.main_body()))))
    closest = sorted(sentences, key=lambda s: -len(asked & set(_trial_terms(s))))  # stable: the first of equals stays first
    statement = [s[:STATEMENT_CHARS] for s in closest[:STATEMENT_SENTENCES]]
    if not statement:
        return None
    words = " ".join(statement)
    have = {n.rel for n in first}
    more = (
        [n for n in search(words, TRIAL_SEARCH) if n.rel not in have and not n.external and not _superseded(n)]
        if search is not None
        else []
    )
    seen_others = {note.rel}
    others: list[Note] = []
    for n in [*first[1:], *more[:TRIAL_MORE]]:
        if n.rel not in seen_others and not n.external and not _superseded(n):
            seen_others.add(n.rel)
            others.append(n)
    texts = [(n, _passage(words, n, TEXT_CHARS), False) for n in others]
    paragraphs = [p for s in _sections(note) for p in s]
    norm_statement = [" ".join(s.split()) for s in statement]
    rest = [p for p in paragraphs if not any(s in " ".join(p.split()) for s in norm_statement)]
    if not rest:
        stated_set = set(statement)
        extra_sents = [s for s in sentences if s[:STATEMENT_CHARS] not in stated_set and not _HEADING.match(s)]
        if extra_sents:
            rest = extra_sents
    if rest and not _superseded(note):
        joined = " ".join(rest)
        if len(joined) <= TEXT_CHARS:
            own_text = joined
        else:
            asked_words = _words(words)
            ranked = sorted(range(len(rest)), key=lambda i: (-len(asked_words & _words(rest[i])), -i))
            chosen = ranked[:PASSAGES]
            if len(rest) - 1 not in chosen:
                chosen = [*chosen[: PASSAGES - 1], len(rest) - 1]
            picked_rest = [rest[i] for i in chosen]
            own_text = "\n\n".join(_within(picked_rest, TEXT_CHARS - 2 * (len(picked_rest) - 1)))
        texts.append((note, own_text, True))
    if not texts:
        return None
    shown = (
        f"### Text {i + 1}: {_safe_title(n.title)}{' (another part)' if own else ''}\n{_safe_text(text)}"
        for i, (n, text, own) in enumerate(texts)
    )
    state = f"Question: {question}\n\nThe statement ({_safe_title(note.title)}):\n" + "\n".join(f"- {s}" for s in statement)
    state += "\n\n" + "\n\n".join(shown)
    questions: dict[str, str] = {}
    for i in range(len(texts)):
        questions |= _against(i)
    return Trial(note, statement, texts, state, questions)


def _against(i: int) -> dict[str, str]:
    """The two questions that set the text numbered `i` + 1 against the statement (`Trial.judge`)."""
    return {
        f"a{i}": (
            f"Text {i + 1}, even while speaking of another matter, tells a fact because of which the statement cannot be true "
            "as it is written."
        ),
        f"b{i}": f"The statement and Text {i + 1} can both be true, word for word.",
    }


@dataclass(frozen=True)
class Together:
    """All that is asked of the classifier about the notes found, in one request (`state`, `nouls`, `choices`)."""

    state: str
    nouls: dict[str, str]
    choices: dict[str, tuple[str, dict[str, str]]]
    helps: dict[str, str]  # the key of each question of whether a text helps -> the path of its note
    voices: dict[str, set[tuple[str, str]]]  # ... -> the author and the day of each of its sources
    trial: Trial | None  # of the texts set against the statement
    against: list[int]  # ... their numbers in the state, less one

    def judge(
        self, probabilities: dict[str, float], kind: dict[str, float]
    ) -> tuple[dict[str, float], dict[str, float], Refutation | None]:
        """The probability that each note found helps (by path); those of the conflict questions, with each answer of STANDINGS
        ("kind_..."); and the text that `Trial.judge` finds against the statement, None with no text set against it."""
        relevance = {rel: probabilities[key] for key, rel in self.helps.items()}
        conflict = {key: probabilities[key] for key in ("disagree", "contradicted")}
        conflict |= {f"kind_{answer}": p for answer, p in kind.items()}
        said = {voice for key, voices in self.voices.items() if probabilities[key] > HELPS_MIN for voice in voices}
        authors = {author for author, _ in said}
        if len(authors) == 1 and "" not in authors and len({day for _, day in said if day}) > 1:
            conflict["one_voice"] = 1.0
        if self.trial is None or not self.against:
            return relevance, conflict, None
        own = {f"{q}{j}": probabilities[f"{q}{i}"] for j, i in enumerate(self.against) for q in "ab"}
        return relevance, conflict, self.trial.judge(own)


def together(question: str, found: list[Note], made: Trial | None, read_raw: Callable[[str], str | None]) -> Together:
    """One request on the notes `found` by the search and on `made`, their trial (`trial`): the note of its statement first (else
    the first found), the others found in their order, those the trial's search added, then the other part of the statement's
    note. Each is shown as `told` gives it, an added one for the words of the statement; the other part, as the trial has it. A
    text external or superseded is shown and is not set against the statement. No model call."""
    head = made.note if made is not None else found[0]
    once: dict[str, Note] = {}  # each path once, the first of it
    for n in [head, *found]:
        once.setdefault(n.rel, n)
    shown = list(once.values())
    rels = set(once)
    added = [n for n, _, own in made.texts if not own and n.rel not in rels] if made is not None else []
    words = " ".join(made.statement) if made is not None else question
    texts: list[tuple[Note, str, str, bool]] = []  # note, what is shown, what is quoted, whether another part of `head`
    for note in [*shown, *added]:
        said = told(words if note.rel not in rels else question, note, read_raw)
        texts.append((note, said.text, said.plain, False))
    if made is not None:
        texts += [(n, text, text, True) for n, text, own in made.texts if own]
    state = f"Question: {question}\n\n"
    if made is not None:
        state += "The statement (from Text 1):\n" + "\n".join(f"- {s}" for s in made.statement) + "\n\n"
    state += "\n\n".join(
        f"### Text {i + 1}: {_safe_title(n.title)}{' (another part)' if own else ''}\n{_safe_text(text)}"
        for i, (n, text, _, own) in enumerate(texts)
    )
    in_search = {n.rel for n in found}
    helps = {f"r{i}": n.rel for i, (n, _, _, own) in enumerate(texts) if not own and n.rel in in_search}
    voices = {key: _who(texts[int(key[1:])][0]) for key in helps}
    nouls = {key: f"Text {int(key[1:]) + 1} helps answer the question." for key in helps}
    nouls |= {"disagree": TEXTS_CONFLICT, "contradicted": TEXTS_CONTRADICTED}
    against = []
    if made is not None:
        against = [i for i, (n, *_) in enumerate(texts) if i and not n.external and not _superseded(n)]
        for i in against:
            nouls |= _against(i)
        made = replace(made, texts=[(texts[i][0], texts[i][2], texts[i][3]) for i in against])
    return Together(state, nouls, {"kind": (TEXTS_STANDING, STANDINGS)}, helps, voices, made, against)


def refuted_hint(score: float, *, timed: bool = False) -> str:
    """The hint that goes with the two texts set side by side; `timed`: the one that also weighs the time each speaks of."""
    if score > REFUTED_SURE:
        return REFUTED_TIMED_HINT if timed else REFUTED_HINT
    return REFUTED_TIMED_UNSURE_HINT if timed else REFUTED_UNSURE_HINT


def _quoted(text: str, chars: int) -> str:
    return " ".join(text.translate(PLAIN).split())[:chars]


def _states(refutation: Refutation) -> str:
    return _quoted(" / ".join(refutation.statement), STATEMENT_SENTENCES * STATEMENT_CHARS)


@dataclass(frozen=True)
class Sifting:
    """The sentences of a text that refutes, asked of the classifier in one request (`state`, `questions`)."""

    refutation: Refutation
    sentences: list[str]
    state: str
    questions: dict[str, str]

    def judge(self, probabilities: dict[str, float]) -> Refutation:
        """The refutation with its text cut to the sentences that decide, in the order of the text."""
        scores = [probabilities[f"s{i}"] for i in range(len(self.sentences))]
        best = sorted(range(len(scores)), key=lambda i: -scores[i])[:DECISIVE]  # stable: the first of equals
        kept = sorted(i for i in best if scores[i] >= DECISIVE_SHARE * scores[best[0]])
        decisive = tuple(self.sentences[i] for i in kept)
        return replace(self.refutation, text=" ".join(decisive), pieces=decisive)


def sifting(question: str, refutation: Refutation) -> Sifting | None:
    """The text of `refutation`, as `side_by_side` quotes it, sentence by sentence; None with fewer than two, when there is
    nothing to choose. No model call."""
    text = _quoted(refutation.text, TEXT_CHARS)
    end = _CJK_SENTENCE_END if _UNSPACED_RE.search(text) else _QUOTED_END
    sentences: list[str] = []
    lead = ""
    for piece in (p for p in end.split(text) if p):
        if len(piece) <= SENTENCE_LEAST:
            if sentences:
                sentences[-1] = f"{sentences[-1]} {piece}"
            else:
                lead = f"{lead} {piece}" if lead else piece
        else:
            sentences.append(f"{lead} {piece}" if lead else piece)
            lead = ""
    if lead:
        sentences.append(lead)
    if len(sentences) > TEXT_SENTENCES:
        sentences = [*sentences[: TEXT_SENTENCES - 1], " ".join(sentences[TEXT_SENTENCES - 1 :])]
    if len(sentences) < 2:
        return None
    numbered = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(sentences))
    state = f"Question: {question}\n\nThe statement:\n{_states(refutation)}\n\nThe text:\n{numbered}"
    questions = {
        f"s{i}": f"If sentence {i + 1} is true, the answer that the statement gives to the question cannot be true."
        for i in range(len(sentences))
    }
    return Sifting(refutation, sentences, state, questions)


def _copies(
    note: Note, raw_day: Callable[[str], str | None], read_raw: Callable[[str], str | None]
) -> list[tuple[str, str, str | None]]:
    """Of the latest PASSAGES raw copies of a note, one of each origin (`latest_raws`), oldest first: day, author and text (None
    when it cannot be read). The day is that of `note_day` for that source alone."""
    by_resource = {str(s.get("resource")): s for s in note_sources(note.frontmatter)}
    day_label = DAY_LABEL.format(day="")
    dated_copies = [
        (note_day(replace(note, frontmatter={"sources": [by_resource[r]]}), raw_day).removeprefix(day_label), r)
        for r in reversed(latest_raws(note, every=True))
    ]
    latest = sorted(dated_copies, key=lambda c: c[0])[-PASSAGES:]  # stable, those with no day first
    return [(day, author_of(by_resource[r]), read_raw(r)) for day, r in latest]


def _holds(paragraph: str, piece: str) -> float:
    """The share of the words of `piece` that `paragraph` holds; all of them when it holds the piece itself, spacing aside."""
    if "".join(piece.split()) in "".join(paragraph.split()):
        return 1.0
    words = _words(piece)
    return len(words & _words(paragraph)) / len(words) if words else 0.0


def _around(text: str, asked: set[str], chars: int) -> str:
    """`text` quoted in `chars`: a longer one from its line or sentence closest to `asked` on, and what is before it as far as
    there is room."""
    if len(whole := _quoted(text, len(text))) <= chars:
        return whole
    end = _CJK_SENTENCE_END if _UNSPACED_RE.search(text) else _SENTENCE_END
    pieces = [_quoted(p, len(p)) for p in end.split(text) if p.strip()]
    first = max(range(len(pieces)), key=lambda i: len(asked & _words(pieces[i])))  # the first of equals
    while first and len(" ".join(pieces[first - 1 :])) <= chars:
        first -= 1
    return " ".join(pieces[first:])[:chars]


def by_day(
    question: str,
    refutation: Refutation | None,
    notes: list[Note],
    raw_day: Callable[[str], str | None],
    read_raw: Callable[[str], str | None],
) -> str:
    """What the notes tell of a thing that changed, by day, each line with who says it, for the block before the question; "" with
    fewer than two lines. `notes`: those read. The notes listed: with a `refutation`, its two and, of its `others`, the
    BY_DAY_MORE highest of those read; else those `voices` takes, but the external ones, or the one note read. A note of one
    source gives its judged text (with no refutation the sentence `voices` takes), with the day and author of its source when
    that still says it. A note made of more sources gives of each of its copies (`_copies`) the paragraph closest to the words of
    `question` and of its texts that differ from the statement; then, for each piece of what was judged, the paragraph of a copy
    that holds most of its words (the latest of equals), when it holds half of them, else the piece with no day. A copy that
    cannot be read adds the paragraph of the note itself closest to the question, of those no copy read holds when there are any;
    with one note read it gives "". The lines share 4 * TEXT_CHARS, VOICE_CHARS each when they are too many for that. No model
    call."""
    own = [n for n in notes if not n.external]
    listed: dict[str, Note] = {}  # path -> note
    judged: dict[str, list[tuple[list[str], str, bool]]] = {}  # path -> the pieces of a text, as quoted, whether it differs
    days: dict[str, str] = {}  # path -> the day of the excerpt the sentence of `voices` is in

    def judge(note: Note, pieces: list[str], quoted: str, differs: bool) -> None:
        listed.setdefault(note.rel, note)
        judged.setdefault(note.rel, []).append((pieces, quoted, differs))

    if refutation is not None:
        judge(refutation.note, refutation.statement, _states(refutation), False)
        read = {n.rel for n in notes}
        others = [(n, text) for n, text in refutation.others if n.rel in read][:BY_DAY_MORE]
        for note, text in [(refutation.by, refutation.text), *others]:
            pieces = refutation.pieces if note is refutation.by and refutation.pieces else _BLANK_LINE.split(text)
            judge(note, [p for p in pieces if p.strip()], _quoted(text, TEXT_CHARS), True)
    elif len(notes) == 1:
        listed = {n.rel: n for n in own}
    else:
        for _, note, sentence, day in _picked(question, own):
            judge(note, [], sentence.translate(PLAIN), False)
            days[note.rel] = day
    lines: list[tuple[str, str, Note, str, set[str]]] = []  # day, author, note, text, the words it is cut around
    for rel, note in listed.items():
        texts = judged.get(rel, [])
        asked = _words(" ".join([question, *(quoted for _, quoted, differs in texts if differs)]))
        if len(note_sources(note.frontmatter)) < 2 or not _sources_say(note):
            day = author = ""
            if _sources_say(note):
                day = days.get(rel) or note_day(note, raw_day).removeprefix(DAY_LABEL.format(day=""))
                author = author_of(latest_source(note.frontmatter))
            lines += [(day, author, note, quoted, asked) for _, quoted, _ in texts]
            continue
        copies = _copies(note, raw_day, read_raw)
        readable = [(day, author, text) for day, author, text in copies if text is not None]
        given = [(day, author, p) for day, author, text in readable if (p := _closest(asked, text))]
        paragraphs = [(day, author, p.strip()) for day, author, text in readable for p in _BLANK_LINE.split(text) if p.strip()]
        if len(readable) < len(copies):
            if len(notes) == 1:
                return ""
            own_paragraphs = [p for section in _sections(note) for p in section]
            unheld = [p for p in own_paragraphs if not any("".join(p.split()) in "".join(t.split()) for _, _, t in readable)]
            body = ("", "", _closest(_words(question), "\n\n".join(unheld or own_paragraphs)))  # what the lost copy may say
            given.append(body)
            paragraphs.insert(0, body)
        for piece in (p for pieces, _, _ in texts for p in pieces):
            best = max(reversed(paragraphs), key=lambda x: _holds(x[2], piece), default=None)  # the latest of equals
            if best is None or _holds(best[2], piece) < 0.5:
                given.append(("", "", piece))
            elif best not in given:
                given.append(best)
        lines += [(day, author, note, text, asked) for day, author, text in given]
    if not lines:
        return ""
    room = max(4 * TEXT_CHARS, VOICE_CHARS * len(lines))  # with many lines a share of a fixed room would cut the values away
    shares = map(len, _within([_quoted(text, len(text)) for _, _, _, text, _ in lines], room))
    said = dict.fromkeys(
        (day or "9999", f'- {", ".join(x for x in (day or NO_DAY, author) if x)}: [{note.rel}] says "{_around(text, asked, n)}"')
        for (day, author, note, text, asked), n in zip(lines, shares, strict=True)
    )
    if len(said) < 2:
        return ""
    return "\n".join([BY_DAY_LEAD, *(one for _, one in sorted(said, key=lambda x: x[0]))])


def side_by_side(refutation: Refutation) -> str:
    """The statement and the text that refutes it, each quoted with the path of its note, for the block before the question."""
    states = _states(refutation)
    part = " (another part)" if refutation.own else ""
    tells = _quoted(refutation.text, TEXT_CHARS)
    return f'{SIDES_LEAD}\n- [{refutation.note.rel}] states: "{states}"\n- [{refutation.by.rel}]{part} tells: "{tells}"'
