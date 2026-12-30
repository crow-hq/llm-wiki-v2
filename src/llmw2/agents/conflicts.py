# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""When the notes read to answer a question do not agree, the answer is told so (CROW).

Two requests to the classifier, side by side. The first asks whether the passages of the notes closest to the question (one
paragraph of each section for a note made of more sources) give different accounts that no fact settles (`contrast`): then
the answer step gets OPEN_HINT and the sentences of the notes closest to the question, by day (`voices`, no call). The second
tries to refute what would be answered (`trial`): the sentences of the first note closest to the question against other
texts, those a search for their own words finds among them. When one of these cannot hold together with them, the answer
step gets the two set side by side (`side_by_side`) and the hint of `refuted_hint`.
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

from llmw2.agents.reading import DAY_LABEL, PLAIN, author_of, note_day
from llmw2.bundle.tree import CHANGED_BY, Note, arc_state, arcs_of, latest_source, note_sources

__all__ = [
    "CONFLICT", "CONFLICT_MIN", "CONTRADICTED", "CONTRADICTED_MIN", "EXCLUDED_HINT", "MAX_NOTES", "OPEN_HINT", "OPEN_MARGIN",
    "PASSAGE_CHARS", "REFUTED_HINT", "REFUTED_MIN", "REFUTED_SURE", "REFUTED_UNSURE_HINT", "Refutation", "Sifting", "Trial",
    "ahead_chars", "askable", "conflict_state", "contrast", "refuted_hint", "side_by_side", "sifting", "trial", "voices",
]

CONFLICT_MIN = 0.4  # the probability that the notes disagree, above which the hint is added
CONTRADICTED_MIN = 0.3  # ... and that of `CONTRADICTED`, above which it is added too
OPEN_MARGIN = 0.35  # disagreement above contradiction by more than this: people give different accounts, no fact rules one out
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

CONFLICT = "The notes do not all agree on the answer to the question: at least one gives a value that another contradicts."
# asked in the same request as CONFLICT: what one note says happened may rule out what another states, with no value given twice
CONTRADICTED = "One note, while speaking of another matter, tells something that makes the direct answer of another note impossible."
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
REFUTED_HINT = (  # ... or this one, after the two texts `side_by_side`: the second rules out the first
    "(Before answering, look at the two things set side by side after the notes, and check whether the first can be "
    "true if the second is. If it cannot, the second holds, even though it speaks of another matter, and even if "
    "the first is signed, official or closer to the question: begin the answer with what holds, say from which fact "
    "it follows, and that the other note says otherwise. If both can be true, answer the question from the notes "
    "and do not mention this check.)"
)
REFUTED_UNSURE_HINT = (  # ... and this one when the classifier is less sure
    "(Two things from the notes are set side by side after them, because the second might make the first "
    "impossible; often they have nothing to do with each other. Before answering, check whether the first can be "
    "true if the second is. Only if it cannot, the second holds, even though it speaks of another matter, and even "
    "if the first is signed, official or closer to the question: begin the answer with what holds, with the value "
    "that follows from it if the question asks for one, say from which fact it follows, and that the other note "
    "says otherwise. If both can be true, or they are about different things, answer the question from the notes as "
    "if the two had not been set side by side: say nothing of this check, and do not say that a note says "
    "otherwise.)"
)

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
    thing) or "excluded" (one tells a fact that rules out what another states). The answer takes "open" from it; whether a fact
    rules another out is asked apart (`trial`)."""
    if disagree <= CONFLICT_MIN and contradicted <= CONTRADICTED_MIN:
        return "none"
    return "open" if disagree - contradicted > OPEN_MARGIN else "excluded"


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
        paragraphs = [p.strip() for p in _BLANK_LINE.split(note.main_body()) if p.strip()]
        return max(paragraphs, key=shared, default="")[:chars]  # max keeps the first of equals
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


def conflict_state(question: str, notes: list[Note], most: int | None = None, *, merged: bool = True) -> str:
    """The question and, for each of the first `MAX_NOTES` notes, its title and the passage closest to the question. `most`: the
    characters the state may take (`ahead_chars`); past them the longest passages are cut to one length, the shorter ones kept whole.
    With no `most` the state is as it always was."""
    shown = notes[:MAX_NOTES]
    heads = [f"### Note: {n.title}\n" for n in shown]
    passages = [_passage(question, n, merged=merged) for n in shown]
    if most is not None:
        passages = _within(passages, most - len(f"Question: {question}\n\n") - sum(map(len, heads)) - 2 * max(0, len(heads) - 1))
    return f"Question: {question}\n\n" + "\n\n".join(h + p for h, p in zip(heads, passages, strict=True))


def ahead_chars(question: str, found: list[Note], shown: int, *, merged: bool = True) -> int:
    """The characters of a conflict state on `shown` of the notes the search `found`, asked before the reordering chooses the ones
    read: the question, the block of the first note (the reordering keeps it first) and, for each other block, the mean block of the
    other notes found, which the reordering chooses from. About what a state on the notes it keeps takes: the question costs what it
    did when it was asked after the reordering."""
    blocks = [len(f"### Note: {n.title}\n{_passage(question, n, merged=merged)}") for n in found]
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
        return Refutation(scores[best], self.note, self.statement, by, text, own, each)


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
    questions = {}
    for i in range(len(texts)):
        questions[f"a{i}"] = (
            f"Text {i + 1}, even while speaking of another matter, tells a fact because of which the statement cannot be true "
            "as it is written."
        )
        questions[f"b{i}"] = f"The statement and Text {i + 1} can both be true, word for word."
    return Trial(note, statement, texts, state, questions)


def refuted_hint(score: float) -> str:
    """The hint that goes with the two texts set side by side."""
    return REFUTED_HINT if score > REFUTED_SURE else REFUTED_UNSURE_HINT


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
        return replace(self.refutation, text=" ".join(self.sentences[i] for i in kept))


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


def side_by_side(refutation: Refutation) -> str:
    """The statement and the text that refutes it, each quoted with the path of its note, for the block before the question."""
    states = _states(refutation)
    part = " (another part)" if refutation.own else ""
    tells = _quoted(refutation.text, TEXT_CHARS)
    return f'{SIDES_LEAD}\n- [{refutation.note.rel}] states: "{states}"\n- [{refutation.by.rel}]{part} tells: "{tells}"'
