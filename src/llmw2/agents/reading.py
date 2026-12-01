# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What an answer reads of the notes found, in code: the notes within the room of its prompt (`within`), whole while they fit, the
rest in part (`excerpt`), the question with the day it is asked (`asked_on`), and with `answer_sources` passages of the sources of
the notes found (`with_passages`). The one place that composes what the answer reads; `Researcher.ask` calls it.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from itertools import islice

from llmw2.agents import dates, lexical
from llmw2.agents.prompts import ANSWER_REASON, Prompts
from llmw2.agents.steps_classic import cut_notes
from llmw2.agents.tokens import token_bound  # noqa: F401  (the bound of the tokens of a text: here with what composes the answer's prompt)
from llmw2.bundle.tree import Note

NOTE_LEAST = 800  # characters a note needs to be worth reading in part (`within`): with less room, the last ones found are left out
PIECE = 600  # a note read in part is read in pieces of about this many characters (`excerpt`)
CUT_MARK = "[…]"  # the line where a note read in part leaves something out
_PARAGRAPHS = re.compile(r"\n\s*\n")
_WORDS = re.compile(r"[^\W\d_]{4,}")
_PIECES = re.compile(r"[^\W\d]+|\d|[^\w\s]")


def pieces(text: str) -> int:
    """The pieces of `text`: its runs of letters, each digit on its own, and its other marks one by one. On English notes and the raw text
    of their sources, the tokens of the tokenizers measured are close to them, the same for both, while characters are not: a source's
    raw text, with its names and marks, takes more tokens a character than a note. A figure takes about a token a digit in many
    tokenizers, which is why each digit counts; long words and other languages may give a tokenizer many more. `with_passages` measures in
    them."""
    return len(_PIECES.findall(text))


def pieces_of(note: Note) -> int:
    """The pieces a note takes in the answer's prompt: its "### path" line and its text (`room_of`, in pieces)."""
    return pieces(f"### {note.rel}\n\n{note.full_text()}")


def within(question: str, notes: Sequence[Note], room: int) -> list[Note]:
    """The notes an answer reads in `room` characters of its prompt (each note's text with its "### path" line), in the order they
    were ranked: whole while they fit; then the ones left share the room left, as many as get NOTE_LEAST each (the first note of all
    always). Each note in the tail keeps a readable floor so shorter tail notes cannot crowd out higher-ranked ones; room left above
    those floors goes in rank order (up to half of what remains per note on a first pass so top multi-hop notes share depth, then any
    leftover in rank order). A note within its share is read whole, a longer one as its title, its summary and an `excerpt` of its
    body (its opening, then the passages nearest to the question). A note whose share leaves less than half NOTE_LEAST for its body is
    left out, unless it is the first. The notes are returned in their order; the ones cut are copies, the files untouched."""
    out: list[Note] = []
    for note in notes:
        if (size := room_of(note)) > room:
            break
        out.append(note)
        room -= size
    rest = list(notes[len(out) :])
    if not rest:
        return out
    rest = rest[: max(0 if out else 1, room // NOTE_LEAST)]
    sizes = [room_of(n) for n in rest]
    bare = [room_of(replace(n, body="")) + 2 for n in rest]
    share = [min(s, NOTE_LEAST) for s in sizes]
    left = max(0, room - sum(share))
    for i in sorted(range(len(rest)), key=sizes.__getitem__):  # readable floor first so tail notes are not dropped
        need = min(sizes[i], bare[i] + NOTE_LEAST // 2) - share[i]
        if 0 < need <= left:
            share[i] += need
            left -= need
    for i in range(len(rest)):  # rank-weighted surplus (50% cap) so top multi-hop notes share depth
        if left <= 0:
            break
        want = sizes[i] - share[i]
        if want <= 0:
            continue
        limit = left // 2 if i < len(rest) - 1 else left
        more = min(want, limit)
        share[i] += more
        left -= more
    for i in range(len(rest)):  # any remaining surplus in rank order
        if left <= 0:
            break
        more = min(sizes[i] - share[i], left)
        share[i] += more
        left -= more
    read = [i for i in range(len(rest)) if sizes[i] <= share[i] or share[i] - bare[i] >= NOTE_LEAST // 2 or (i == 0 and not out)]
    left = room - sum(share[i] for i in read)
    for i in read:
        more = min(sizes[i] - share[i], left)
        share[i] += more
        left -= more
    for i in read:
        if sizes[i] <= share[i]:
            out.append(rest[i])
        else:
            out.append(replace(rest[i], body=excerpt(rest[i].main_body(), question, max(0, share[i] - bare[i]))))
    return out


def room_of(note: Note) -> int:
    """Characters a note takes in the answer's prompt: its "### path" line, its text and the blank line after it."""
    return len(f"### {note.rel}\n\n{note.full_text()}\n\n")


_PIECE_END = re.compile(r"[.?!;:][\"')\]]*\s")  # where a piece of a note read in part may end: after a sentence or a clause


def _slices(paragraph: str) -> list[str]:
    """A paragraph in pieces of at most PIECE characters, each cut after the last end of a sentence (or of a clause, at ";" or ":")
    within PIECE, else after a space, else at PIECE: a note read in part shows its sentences whole where they fit. Joined, they are the
    paragraph."""
    out, i = [], 0
    while len(paragraph) - i > PIECE:
        end = max((m.end() for m in _PIECE_END.finditer(paragraph, i + 1, i + PIECE)), default=0)
        if end <= i:
            space = paragraph.rfind(" ", i + 1, i + PIECE)
            end = space + 1 if space > i else i + PIECE
        out.append(paragraph[i:end])
        i = end
    out.append(paragraph[i:])
    return out


def excerpt(text: str, question: str, chars: int) -> str:
    """`text` in at most `chars` characters: its opening (a third), then the pieces of about PIECE characters that share most words
    with the question, in the order of the text, with a line "[…]" where something is left out (pieces that follow each other in a
    paragraph are joined as they were). A text that fits is as it is."""
    if len(text) <= chars:
        return text
    pieces: list[str] = []
    paragraph: list[int] = []  # the paragraph of each piece
    for j, p in enumerate(p for p in _PARAGRAPHS.split(text) if p.strip()):
        cut = _slices(p)
        pieces += cut
        paragraph += [j] * len(cut)
    wanted = {w.lower() for w in _WORDS.findall(question)}
    score = [len(wanted & {w.lower() for w in _WORDS.findall(piece)}) for piece in pieces]
    keep: set[int] = set()
    mark = len(CUT_MARK) + 4  # a "[…]" line and the blank lines round it: counted for every piece, so the result always fits
    left = chars - mark
    for i, piece in enumerate(pieces):  # the opening
        if chars - left >= chars // 3 or len(piece) + mark > left:
            break
        keep.add(i)
        left -= len(piece) + mark
    for i in sorted(range(len(pieces)), key=lambda i: (-score[i], i)):  # then what the question is about, else what comes next
        if i not in keep and len(pieces[i]) + mark <= left:
            keep.add(i)
            left -= len(pieces[i]) + mark
    if not keep:  # one piece longer than the room: its start
        return cut_notes(pieces[0] if pieces else text, chars)
    out: list[str] = []
    for i in sorted(keep):
        if out and i - 1 in keep and paragraph[i] == paragraph[i - 1]:
            out[-1] += pieces[i]  # the piece after it in the same paragraph: joined as in the text
            continue
        if out and i - 1 not in keep:
            out.append(CUT_MARK)
        out.append(pieces[i])
    if max(keep) < len(pieces) - 1:
        out.append(CUT_MARK)
    return "\n\n".join(out)


ASKED = "(The question is asked on {weekday}, {day}.)"  # the line `asked_on` adds
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")  # `strftime` says them in the locale's


def asked_on(question: str, day: date) -> str:
    """The question as the answer reads it when it is asked on `day`: with a line that says the day."""
    return f"{question}\n\n{ASKED.format(weekday=_WEEKDAYS[day.weekday()], day=day.isoformat())}"


PASSAGE = 600  # a passage of a source (`with_passages`): whole lines of its text in at most this many characters (`windows`)
PASSAGE_STEP = 300  # a passage starts at the start of a line about every this many characters; a longer line is split
PASSAGES = 10  # the passages an answer reads take at most PASSAGES * PASSAGE characters, and no more than a third of its room
MOST_PASSAGES = 2 * PASSAGES  # and they are no more than this many, however short
RANK_K = 60  # the k of the Reciprocal Rank Fusion that ranks the passages (`best_passages`), as the search's
_SENTENCE_END = re.compile(r"[.?!][\"')\]]*\s")
PASSAGE_LABEL = "Source excerpt ({day}):"  # the line before a passage, read under the note that cites its source: the day of it
PASSAGE_UNDATED = "Source excerpt:"  # the line before a passage of a source with no day


@dataclass(frozen=True)
class Copy:
    """A raw copy whose passages an answer may read (`with_passages`): its path ("/raw/…"), its text, the note it is read
    under, the first found that cites it, and the rank of that note among the notes found (`best_passages`; 0 the first)."""

    raw: str
    text: str
    note: Note
    rank: int = 0


def _segments(text: str) -> list[tuple[str, bool]]:
    """The lines of a text with their spaces made one, the empty ones left out, as (segment, whether it starts a line): a line longer
    than PASSAGE_STEP is split at the last end of a sentence within PASSAGE_STEP characters, else at the last word, else there."""
    out: list[tuple[str, bool]] = []
    for raw in text.split("\n"):
        line, first = " ".join(raw.split()), True
        while len(line) > PASSAGE_STEP:
            cut = max((m.end() for m in _SENTENCE_END.finditer(line, 0, PASSAGE_STEP + 1)), default=0)
            if cut <= 0:
                space = line.rfind(" ", 0, PASSAGE_STEP + 1)
                cut = space + 1 if space > 0 else PASSAGE_STEP
            out.append((line[:cut].rstrip(), first))
            line, first = line[cut:].lstrip(), False
        if line:
            out.append((line, first))
    return out


def windows(text: str) -> list[tuple[int, str]]:
    """The passages of a text, as (start, passage), whole lines with their line breaks: the text's lines (`_segments`, a long one in
    parts joined by a space) joined again, a passage starting at the start of the line where each PASSAGE_STEP-th character falls and
    taking the lines after it while the whole is at most PASSAGE characters, and a last one that ends where the text ends. `start`
    is where it starts in the text so joined."""
    segments = _segments(text)
    if not segments:
        return []
    starts, offset = [], 0
    for segment, _ in segments:
        starts.append(offset)
        offset += len(segment) + 1
    firsts, i = [0], 0
    for at in range(PASSAGE_STEP, max(1, offset - PASSAGE_STEP), PASSAGE_STEP):  # the segments' starts go up: one pointer
        while i + 1 < len(starts) and starts[i + 1] <= at:
            i += 1
        if i != firsts[-1]:
            firsts.append(i)
    last = len(segments) - 1  # the last passage ends where the text ends: it starts at the first segment from which the rest fits
    while last > 0 and offset - 1 - starts[last - 1] <= PASSAGE:
        last -= 1
    if last > firsts[-1]:
        firsts.append(last)
    out = []
    for i in firsts:
        parts, size = [segments[i][0]], len(segments[i][0])
        for segment, new_line in islice(segments, i + 1, None):
            if size + 1 + len(segment) > PASSAGE:
                break
            parts.append(("\n" if new_line else " ") + segment)
            size += 1 + len(segment)
        out.append((starts[i], "".join(parts)))
    return out


def best_passages(question: str, copies: Sequence[Copy], chars: int) -> list[tuple[Copy, int, str]]:
    """The passages of the copies (`windows`) that match the question best, in at most `chars` characters, best first: ranked by
    Reciprocal Rank Fusion (RANK_K) of their rank by BM25 over all the passages and the rank of the note their copy is read under
    (`Copy.rank`, the order of the notes found, which the search ranked by words and by meaning; the same for all the copies of a
    note). At most MOST_PASSAGES; none with no word of the question, none that overlaps one taken of the same copy, none that its note
    already says word for word; one that does not fit in what is left is passed over."""
    found: dict[str, tuple[Copy, int, str]] = {}
    for i, copy in enumerate(copies):
        said = " ".join(copy.note.main_body().split())
        for start, text in windows(copy.text):
            if text and " ".join(text.split()) not in said:
                found[f"{i}:{start}"] = (copy, start, text)
    if not found or chars < 1:
        return []
    scores = lexical.Bm25({key: Counter(lexical.words(text)) for key, (_, _, text) in found.items()}).scores(question)
    kept = [k for k in found if scores[k] > 0]  # in the order of the copies, then of their passages
    fused = {key: 1 / (RANK_K + found[key][0].rank + 1) for key in kept}  # the rank of its note, the same for all its passages
    for rank, key in enumerate(sorted(kept, key=lambda k: -scores[k])):
        fused[key] += 1 / (RANK_K + rank + 1)
    out: list[tuple[Copy, int, str]] = []
    left = chars
    for key in sorted(kept, key=lambda k: -fused[k]):
        copy, start, text = found[key]
        if len(text) <= left and not any(c is copy and s < start + len(text) and start < s + len(t) for c, s, t in out):
            out.append(found[key])
            left -= len(text)
            if len(out) >= MOST_PASSAGES:
                break
    return out


def with_passages(
    question: str,
    notes: Sequence[Note],
    room: int,
    copies: Sequence[Copy],
    day_of_raw: Callable[[str], str | None],
    *,
    instructions: int = 0,
) -> tuple[list[Note], int]:
    """The notes an answer reads (`within`) with passages of the sources of the notes found (`copies`, `best_passages`), and how
    many passages: in at most PASSAGES * PASSAGE characters, and a third of `room`. Each passage is read under the note that cites
    its source, after its text, with a line that gives the day of its source (PASSAGE_LABEL, PASSAGE_UNDATED with none): the
    "### path" of the note it is read under names what to cite; a note not read gets its title, its summary and its passages. The
    notes take the room the passages leave. The whole is never longer than `within` alone in `room`, in characters, nor in pieces
    (`pieces`, about the tokens) than what `within` reads of `notes` less `instructions`: the pieces an option adds to the prompt
    elsewhere, so that the lines that name the passages and those instructions are paid by the passages, never by the notes. The room of the
    notes is lowered until the whole fits, else the last passages are left out; with none left, the notes are those of `within`.
    The notes changed are copies, the files untouched."""
    counted: dict[int, tuple[Note, int]] = {}  # the pieces of each note, by the note itself (kept, so that its id stays its own)

    def count(note: Note) -> int:
        if (seen := counted.get(id(note))) is None or seen[0] is not note:
            seen = counted[id(note)] = (note, pieces_of(note))
        return seen[1]

    alone = within(question, notes, room)
    limit = sum(room_of(n) for n in alone)
    most = sum(count(n) for n in within(question, notes, room)) - instructions
    days: dict[str, date | None] = {}

    def read(copy: Copy, text: str) -> str:
        if copy.raw not in days:
            days[copy.raw] = dates.day_of(day_of_raw(copy.raw))
        if (day := days[copy.raw]) is None:
            return f"{PASSAGE_UNDATED}\n\n{text}"
        return f"{PASSAGE_LABEL.format(day=day.isoformat())}\n\n{text}"

    taken = [(c, s, read(c, t)) for c, s, t in best_passages(question, copies, min(PASSAGES * PASSAGE, room // 3))]
    whole = min(room, sum(room_of(n) for n in notes))
    while taken:
        space = whole - sum(len(block) + 2 for _, _, block in taken)
        step, last = 0, (-1, -1)
        for _ in range(8):  # the room of the notes is lowered by what the whole is over the limits, in characters
            out = _with_blocks(within(question, notes, max(space, 0)), taken)
            size, made = sum(room_of(n) for n in out), sum(count(n) for n in out)
            if size <= limit and made <= most:
                return out, len(taken)
            if space <= 0:
                break
            over = max(size - limit, _ceil_div((made - most) * size, max(made, 1)))  # the pieces over, at the characters a piece takes
            # a note read in part changes by whole pieces of its text (`excerpt`): while nothing changed, the step doubles
            step = max(over, 2 * step) if (size, made) == last else over
            last = (size, made)
            space -= step
        taken = taken[:-1]
    return alone, 0


def _ceil_div(a: int, b: int) -> int:
    return -(-a // b)


def _with_blocks(notes: list[Note], taken: Sequence[tuple[Copy, int, str]]) -> list[Note]:
    """`notes` with the passages `taken` after the text of the note each is read under, in the order of their sources; the notes not
    among them come last, in the order of their best passage, as their title, their summary and their passages."""
    out = list(notes)
    at = {n.rel: i for i, n in enumerate(out)}
    under: dict[str, list[tuple[Copy, int, str]]] = {}
    for item in taken:
        under.setdefault(item[0].note.rel, []).append(item)
    for rel, items in under.items():
        text = "\n\n".join(block for _, _, block in sorted(items, key=lambda x: (x[0].raw, x[1])))
        if rel in at:
            note = out[at[rel]]
            out[at[rel]] = replace(note, body=f"{note.main_body()}\n\n{text}")
        else:
            out.append(replace(items[0][0].note, body=text))
    return out


ANSWER_PROMPT = "researcher/answer"  # the template `QuestionLast` lays out
HINTS_LEAD = "For the question at the end:"  # before the hints `question_last` puts before the notes
_QUESTION = re.compile(r"\{\{\s*question\s*\}\}")
_NOTES = re.compile(r"\{\{\s*notes\s*\}\}")


def stable_order(notes: Sequence[Note]) -> list[Note]:
    """The notes an answer reads, in the order that keeps the start of its prompt the same from one question to the next
    (the answer's layout, `QuestionLast`): by path, and the first one ranked (the best) last, next to the question. The same notes, in
    another order."""
    if len(notes) < 2:
        return list(notes)
    first, *rest = notes
    return [*sorted(rest, key=lambda n: n.rel), first]


def question_last(template: str, hints: Sequence[str] = ()) -> str:
    """The answer's template with the paragraph of its question moved to its end, after the paragraph of its notes: what comes before
    the question is then the same for the questions that read the same notes, the prefix a provider's prompt cache reuses. `hints`
    (the lines the researcher adds to a question: the notes may disagree, archived versions are read) go in a paragraph of their own
    before the notes, after the instructions they belong with, led by HINTS_LEAD: after the question they would close the prompt,
    where a model weighs them most. Questions with hints then share with those without only the start before them. A template
    whose question is not in a paragraph of its own before its notes is as it is (`moves_question`). At the end, a question loses
    its trailing spaces, as the end of every prompt does (`Prompts.render`)."""
    paragraphs = template.strip().split("\n\n")
    asks = [i for i, p in enumerate(paragraphs) if _QUESTION.search(p)]
    reads = [i for i, p in enumerate(paragraphs) if _NOTES.search(p)]
    if len(asks) != 1 or not reads or asks[0] >= min(reads):
        return template
    question = paragraphs.pop(asks[0])
    if hints:  # tied to the question they are about, which now comes last
        paragraphs.insert(min(reads) - 1, f"{HINTS_LEAD} {' '.join(hints)}")  # the notes' paragraph moved up by one with the question gone
    return "\n\n".join([*paragraphs, question])


class ReasonFirst(Prompts):
    """`prompts` with the answer's template followed by the instruction of `answer_reasoning` (ANSWER_REASON, an override of it too):
    reason between <reasoning> and </reasoning>, then answer; `without_reasoning` keeps the answer. Every other prompt as `prompts`
    has it."""

    def __init__(self, prompts: Prompts) -> None:
        super().__init__(prompts.override_dir)
        self._inner = prompts

    def load(self, name: str, /) -> str:
        text = self._inner.load(name)
        return f"{text.rstrip()}\n\n{self._inner.load(ANSWER_REASON).strip()}\n" if name == ANSWER_PROMPT else text


_REASON_OPEN = re.compile(r"<reasoning", re.I)  # a tag of its own a model makes of it too, as <reasoning_answer>
_REASON_CLOSE = re.compile(r"</(?:reasoning\w*|think)>", re.I)  # a model may close it with the tag of its own thinking


def without_reasoning(text: str) -> str:
    """The answer in a reply written with `answer_reasoning`: the text after the last closing tag, up to a reasoning opened again
    after it. With nothing there (a reasoning never closed, a reply cut, or an answer written before the reasoning), the text before
    the first `<reasoning`; a reply with no reasoning is the answer as it is. Nothing of a reasoning is given: "" when the reply is
    all reasoning."""
    closes = list(_REASON_CLOSE.finditer(text))
    if closes:
        after = text[closes[-1].end() :]
        again = _REASON_OPEN.search(after)
        after = (after[: again.start()] if again else after).strip()
        if after:
            return after
    start = _REASON_OPEN.search(text)
    if start is not None:
        return text[: start.start()].strip()
    return "" if closes else text.strip()


class QuestionLast(Prompts):
    """`prompts` with the answer's question after its notes (`question_last`), overrides included, and
    `hints` before the notes: the researcher sets them for the question it answers (one Researcher, one question); every other
    prompt as `prompts` has it."""

    def __init__(self, prompts: Prompts) -> None:
        super().__init__(prompts.override_dir)
        self._inner = prompts
        self.hints: tuple[str, ...] = ()

    def load(self, name: str, /) -> str:
        text = self._inner.load(name)
        return question_last(text, self.hints) if name == ANSWER_PROMPT else text

    def moves_question(self) -> bool:
        """Whether the answer's template has its question moved (`question_last`): else the hints stay with the question."""
        text = self._inner.load(ANSWER_PROMPT)
        return question_last(text) != text
