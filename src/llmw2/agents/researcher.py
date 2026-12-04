# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The Researcher answers a question from the wiki: select notes, then answer with citations.

The flow is fixed; `select` and `answer` are steps of the `Steps` it is given, and their output is checked.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import logging
import re
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any, cast

from llmw2.agents import arcs, conflicts, note_checks, reading, revisions, steps_classic, subset
from llmw2.agents.base import Decision
from llmw2.agents.prompts import Prompts
from llmw2.agents.steps import CROW, WINDOW_MARGIN, StepContext, Steps, check_answer, check_select
from llmw2.bundle.document import OKFDocumentError
from llmw2.bundle.sheets import SHEET_CHARS, rows_for
from llmw2.bundle.sheets import parse as parse_sheet
from llmw2.bundle.store import WikiStore
from llmw2.bundle.tree import CHANGED_BY, Folder, Note, arcs_of, fields_match, matching
from llmw2.config import PROMPT_ROOM, WikiConfig
from llmw2.errors import InputError, ModelError, PromptOverWindow
from llmw2.filer import PENDING
from llmw2.models.classifier import Classifier
from llmw2.models.llm import LLM
from llmw2.models.usage import UsageReport
from llmw2.passageindex import BAD, MAKING_S, OK, Making, PassageIndex
from llmw2.search import Found, NoteSearch, Pending

log = logging.getLogger(__name__)

NO_ANSWER = "The wiki has no notes relevant to this question."
UPDATES_PER_NOTE = 2  # the notes of later documents that changed a note, read after it (`_with_updates`): the latest first
UPDATES_MOST = 4  # ... and in all, for one answer
WINDOW_TRIES = 8  # how many times the notes of an answer are composed again when the prompt is over the model's window
# `answer_reasoning`: the answer when the reply held only its reasoning, which is not given
REASONING_ONLY = "The notes were read, but no answer was written after the reasoning."
# the last line of an answer whose search was answered while the index was being built (`Answer.partial`)
PARTIAL_HINT = "(The search index is being built: the notes read may be incomplete.)"
_BRACKET = re.compile(r"\[([^\[\]]+)\]")
_NOTE_PATH = re.compile(r"[^\s\[\];,]+\.md|" + re.escape(PENDING) + r"[\w-]+")  # a note, or an entry not filed yet (`Wiki.search`)


@dataclass
class Answer:
    text: str
    citations: list[str]  # bundle paths cited in the text
    notes: list[str]  # bundle paths given to the answering LLM
    decisions: list[Decision]
    usage: UsageReport = field(default_factory=UsageReport)
    titles: dict[str, str] = field(default_factory=dict)  # each cited path -> the note's title when the answer was written
    # the search the notes were found by ran while the index was being built (`Partial.sentence`): the sources may be incomplete, and
    # the text ends with `PARTIAL_HINT`; None once the index is built
    partial: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "usage": self.usage.to_dict()}


def _cited(text: str) -> list[str]:
    """The note paths in the brackets of `text`: "[a/x.md]", "[a/x.md; b/y.md]" or "[a/x.md, b/y.md]".

    A bracket with any other word cites nothing.
    """
    found: list[str] = []
    for bracket in _BRACKET.findall(text):
        parts = [p.strip() for p in re.split(r"[;,]", bracket)]
        if all(_NOTE_PATH.fullmatch(p) for p in parts):
            found += parts
    return found


class Researcher:
    """One instance serves one question, so its trace of decisions is never shared."""

    def __init__(
        self,
        store: WikiStore,
        llm: LLM,
        prompts: Prompts,
        cfg: WikiConfig,
        steps: Steps,
        classifier: Classifier | None = None,
        search: NoteSearch | None = None,
        sources: Sources | None = None,
        redact: Callable[[str], str] | None = None,
    ) -> None:
        self.store = store
        self.cfg = cfg
        self.steps = steps
        self.search = search
        self.sources = sources if sources is not None else Sources(store.root)  # `answer_sources`: the wiki's, shared by its answers
        self.redact = redact  # the wiki's `redact`: the passages of the sources go through it, as a note's title and summary do
        plain = prompts
        if cfg.answer_reasoning:  # the answer reasons first, in a section the client is not given (`reading.ReasonFirst`)
            prompts = reading.ReasonFirst(prompts)
        # the answer's question after its notes, which keep one order (`reading.stable_order`): the start of the prompt is the same from
        # one question to the next, for a provider's prompt cache
        self._layout = prompts = reading.QuestionLast(prompts)
        # `answer_sources`: the pieces the options add to the answer's template, which its passages pay (`reading.with_passages`)
        answer = reading.ANSWER_PROMPT
        self._added = max(0, reading.pieces(prompts.load(answer)) - reading.pieces(plain.load(answer))) if cfg.answer_sources else 0
        self.ctx = StepContext(llm, classifier, prompts, cfg, system_prompt="researcher/system")
        self.ctx.window = cfg.window_tokens  # an answer's prompt over it is not sent (`PromptOverWindow`, see `ask`)
        self._shrink = 0  # characters less the answer's notes get, after a prompt that was over the window
        self._partial: str | None = None  # a search of this answer ran while the index was being built (`Found.partial`)
        self._found: list[Note] = []  # the notes the searches of this answer found, in their order (`answer_sources`)
        self._wiki: list[Note] | None = None  # the notes of the wiki whose sources this answer reads (`answer_sources`), once loaded
        self._there: dict[str, bool] = {}  # whether a note an update arc names is in the wiki, for this answer (`_with_status`)

    def ask(
        self,
        question: str,
        where: dict[str, Any] | None = None,
        pending: Sequence[tuple[Pending, Note]] = (),
        *,
        day: date | None = None,
    ) -> Answer:
        """`where` (field -> value) keeps the notes whose `fields` have all of them: a filter, not an access control. `pending`: entries
        not filed yet (already kept by `where`), each as the search takes it and as a note with no folder (`pending:<id>`): the search
        finds them as it does in `Wiki.search`, and the answer may read and cite them; a navigation of the folders does not see them.
        `day`: the day the question is asked, which the answer reads with it (`reading.asked_on`); the search reads the question as it
        is. With `answer_sources`, passages of the sources of the wiki's notes (of those `where` keeps) are read too
        (`reading.with_passages`), after the notes (`reading.stable_order`), and the notes they are read under count as read."""
        ctx = self.ctx
        self._partial = None
        self._found = []
        self._wiki = None
        self._there = {}
        self._layout.hints = ()  # no hint of a question asked before
        ctx.partial = False
        with ctx.llm.usage.span() as used:
            known = [n for _, n in pending]  # the notes not of the tree that `select` may return
            root: Folder | None
            if self.search is not None and not where and self.steps.select is CROW.select:
                # CROW's own select reads the notes the search finds, and the tree only to navigate when it finds none: the notes
                # found are read from their files, and the tree is loaded only if the step looks at it
                tree = _Tree(self.store)
                ctx.search = self._reader(pending, known)
                out = self.steps.select(ctx, cast(Folder, tree), question)  # it stands for the root, see `_Tree`
                root = tree.loaded
            else:
                root = self.store.load()
                if self.search is not None:
                    ctx.search = self._finder(root, where, pending)
                if where:
                    root = matching(root, where)
                out = self.steps.select(ctx, root, question)
            notes = check_select(out, root, known)
            notes = self._with_updates(notes, where)
            notes, past = self._with_history(question, notes)
            notes = self._with_status(notes)
            shown = reading.asked_on(question, day) if day is not None else question
            # a prompt over the model's window is not sent (`PromptOverWindow`): the room of the notes is made smaller and the notes
            # are composed again, a few times at most
            found = notes
            conflict: bool | None = None
            for attempt in range(WINDOW_TRIES + 1):
                notes = self._within_room(question, found, len(shown) - len(question))
                past_now = past and _has_archive(notes)  # the archived versions may be the notes left out
                hints = [revisions.HISTORY_HINT] if past_now else []
                if conflict is None:  # asked once: the notes of a smaller room are some of the same ones
                    conflict = self._conflicting(question, notes)
                if conflict:
                    hints.append(conflicts.CONFLICT_HINT)
                asked = "\n\n".join([shown, *hints])
                text = NO_ANSWER
                given = []
                if not notes:
                    break
                try:
                    if self.cfg.answer_sources:
                        notes = self._with_sources(question, found, root, len(shown) - len(question), where)
                    given = self._with_rows(question, notes, asked)
                    library = self.steps.answer is steps_classic.answer  # a custom step gets the notes as they were ranked, as before
                    order = reading.stable_order(given, sources_last=self.cfg.answer_sources) if library else given
                    text = check_answer(self.steps.answer(ctx, self._laid_out(shown, hints), order))
                    break
                except PromptOverWindow as over:
                    if attempt == WINDOW_TRIES:  # the question and the template alone are over the window: no call is made
                        ctx.decide("answer_room", "code", f"no prompt fits the window of {over.window} tokens: no answer", fallback=True)
                        text, notes, given = NO_ANSWER, [], []
                        break
                    self._shrink += over.chars_to_drop()
                    ctx.decide("answer_room", "code", f"prompt over the window by about {over.over} tokens: {self._shrink} characters less")
            if given:
                self._detect_cut(used)
                if self.cfg.answer_reasoning:
                    text = self._without_reasoning(text)
                # a quotation the notes read do not have is not given as theirs: its marks go, its words stay (no call)
                text, wrong = note_checks.unquoted(text, "\n\n".join(n.full_text() for n in given))
                if wrong:
                    ctx.decide("quote_unquoted", "code", f"{len(wrong)} quotations not in the notes read")
        read = {n.rel for n in notes}
        citations = [c for c in dict.fromkeys(_cited(text)) if c in read]
        titles = {n.rel: n.title for n in notes if n.rel in citations}
        if self._partial is not None:  # said in the answer itself, for whoever reads only its text (an MCP client's model)
            text = f"{text}\n\n{PARTIAL_HINT}"
        cited = {c: titles[c] for c in citations}
        return Answer(text, citations, [n.rel for n in notes], ctx.decisions, used, titles=cited, partial=self._partial)

    def _finder(
        self, root: Folder, where: dict[str, Any] | None, pending: Sequence[tuple[Pending, Note]] = ()
    ) -> Callable[[str, int], list[Note]]:
        """The search of the notes `where` keeps, and of the entries not filed yet, as `Wiki.search` runs it."""
        search = self.search
        assert search is not None
        by_rel = {n.rel: n for n in root.all_notes()} | {n.rel: n for _, n in pending}
        waiting = [hit for hit, _ in pending]

        def find(query: str, k: int) -> list[Note]:
            found = search.find(self.store, query, k, where, waiting)
            self._saw(found)
            out = [by_rel[rel] for rel, _, _ in found if rel in by_rel]
            self._found += out
            return out

        return find

    def _saw(self, found: Found) -> None:
        if found.partial is not None:
            self._partial = found.partial.sentence()
            self.ctx.partial = True

    def _reader(self, pending: Sequence[tuple[Pending, Note]], known: list[Note]) -> Callable[[str, int], list[Note]]:
        """`_finder` with no `where` and no tree: each note found is taken as a load would take it (`WikiStore.note_at`), once; one gone
        since the search, or no longer a note, is left out, as a load would leave it out. The notes taken are added to `known`."""
        search = self.search
        assert search is not None
        by_rel = {n.rel: n for _, n in pending}
        waiting = [hit for hit, _ in pending]

        def find(query: str, k: int) -> list[Note]:
            out = []
            found = search.find(self.store, query, k, None, waiting)
            self._saw(found)
            for rel, _, _ in found:
                if rel not in by_rel:
                    if (note := self.store.note_at(rel)) is None:
                        continue
                    by_rel[rel] = note
                    known.append(note)
                out.append(by_rel[rel])
            self._found += out
            return out

        return find

    def _within_room(self, question: str, notes: list[Note], more: int = 0) -> list[Note]:
        """The notes the answer reads (`within`), in what its prompt holds: `effective_read_chars` less PROMPT_ROOM, the question and
        the hints it may get (`more`: the characters the question gets, the day it is asked). A prompt over the model's window is not
        refused everywhere: Ollama cuts its start, where the notes ranked first are, and says nothing. The decision is traced when a note
        is cut or left out."""
        room = self._room(question, more)
        given = reading.within(question, notes, room)
        whole = {id(n) for n in notes}
        cut = sum(id(n) not in whole for n in given)
        if cut or len(given) < len(notes):
            read = sum(reading.room_of(n) for n in given)
            said = f"{len(notes) - len(given)} of {len(notes)} notes left out, {cut} read in part: {read} of {room} characters"
            self.ctx.decide("answer_room", "code", said)
        return given

    def _laid_out(self, shown: str, hints: list[str]) -> str:
        """The question the answer's template is given: with the library's answer step (`reading.QuestionLast`), the question alone, its
        hints set before the notes (`reading.question_last`); else, with a template whose question stays where it is or a custom
        `Steps.answer`, the question followed by its hints."""
        library = self.steps.answer is steps_classic.answer  # a custom step may not read the template: it gets the hints as before
        if library and self._layout.moves_question():
            self._layout.hints = tuple(hints)
            return shown
        return "\n\n".join([shown, *hints])

    def _detect_cut(self, used: UsageReport) -> None:
        """After an answer on a model whose window is known: a prompt that came to within WINDOW_MARGIN tokens of it may have lost its start
        (Ollama cuts it and says nothing). Said in the log and traced; nothing is asked again. A model with a prompt cache may count
        fewer tokens than it read, so this may be quiet when a prompt was cut."""
        window = self.cfg.window_tokens
        call = used.by_op.get(f"llm:{reading.ANSWER_PROMPT}")
        if window is not None and call is not None and call.calls == 1 and call.input_tokens + WINDOW_MARGIN >= window:
            said = f"the prompt took {call.input_tokens} tokens of the window of {window}: the model may have cut its start"
            log.warning(said)
            self.ctx.decide("answer_room", "code", said, fallback=True)

    def _without_reasoning(self, text: str) -> str:
        """`answer_reasoning`: the answer of a reply that reasons first (`reading.without_reasoning`); REASONING_ONLY, traced as a
        fallback, when the reply holds nothing but its reasoning (cut by the output cap, or never closed)."""
        answer = reading.without_reasoning(text)
        if not answer:
            self.ctx.decide("answer_reasoning", "code", "the reply held only its reasoning", fallback=True)
            return REASONING_ONLY
        return answer

    def _room(self, question: str, more: int = 0) -> int:
        """The characters of the answer's prompt its notes may take: `effective_read_chars` less PROMPT_ROOM, the question and the hints
        it may get (`more`: the characters the question gets, the day it is asked), and what a prompt over the model's window took away
        (`_shrink`)."""
        hints = len(revisions.HISTORY_HINT) + len(conflicts.CONFLICT_HINT) + 4
        return self.cfg.effective_read_chars - PROMPT_ROOM - len(question) - more - hints - self._shrink

    def _with_sources(
        self, question: str, notes: list[Note], root: Folder | None, more: int = 0, where: dict[str, Any] | None = None
    ) -> list[Note]:
        """`answer_sources`: the notes the answer reads (`notes`, as found) with passages of the sources of the wiki's notes
        (`reading.with_passages`): the latest raw copy of each origin they cite, a copy removed or of a spreadsheet left out (its rows have
        their own way in, `_with_rows`), ranked by BM25 on the question alone over the passages of all of them (the index on disk,
        `passageindex.PassageIndex`), each read under the first note that cites it: the notes read, then the others the search found, then
        those of the wiki (`root`, the tree `where` keeps; loaded when the answer did not load it), so that a fact a note left out is read
        even when the note is not found. The passages are ranked on what the question asks (`reading.focus`); the sources of a set it names
        by a date, or a single source it names (`subset.named`), get a passage each first. Each passage goes through the wiki's `redact`. A
        copy that cannot be read is left out (traced). No more characters than the notes alone, and no more pieces than the notes as found
        less the instructions the options add to the answer's template; the decision is traced when a passage is read. A note read only for
        its passages brings the notes of the later documents that changed it (`_with_updates`, `where` keeps them) inside the same room:
        they are added to the notes as found and the whole is composed again. When the index's file fails (locked by another program
        past its wait, a full disk, an I/O error) the answer goes on without it: the passages of the copies of the notes found, read now
        (`Sources.read`), traced as a fallback; and so it does while the index is being made (a wiki that never had it, a raw folder
        changed by another program), once MAKING_S seconds of the answer went to making it, counted from when the copies are first
        looked for (the tree loaded) and only for the work to do: an index whole never makes the answer fall back. What was made is kept
        for the next."""
        until: float | None = None

        def made(store: WikiStore, pool: Sequence[Note]) -> tuple[list[reading.Copy], int]:
            nonlocal until
            if until is None:  # after the tree is loaded: its time is not the index's
                until = time.monotonic() + MAKING_S
            got = self.sources.copies(store, pool, until)
            self.sources.passages.ready(got[0], until)
            return got

        try:
            return self._sourced(question, notes, root, more, where, made, self.sources.passages.best, indexed=True)
        except Making as e:
            log.info("the passages' index is being made, the answer reads the sources of the notes found without it: %s", e)
            self.ctx.decide("answer_sources", "code", "the passages' index is being made: the sources of the notes found", fallback=True)
        except sqlite3.Error as e:
            log.warning("the passages' index failed, the answer reads the sources of the notes found without it: %s", e)
            said = f"the passages' index failed ({type(e).__name__}): the sources of the notes found"
            self.ctx.decide("answer_sources", "code", said, fallback=True)
        return self._sourced(question, notes, None, more, where, self.sources.read, None, indexed=False)

    def _sourced(
        self,
        question: str,
        notes: list[Note],
        root: Folder | None,
        more: int,
        where: dict[str, Any] | None,
        sourced: Callable[[WikiStore, Sequence[Note]], tuple[list[reading.Copy], int]],
        best: Callable[[str, Sequence[reading.Copy], int], list[tuple[reading.Copy, int, str]]] | None,
        *,
        indexed: bool,
    ) -> list[Note]:
        """`_with_sources` with the copies `sourced` gives and the ranking `best` (None: `reading.best_passages` on their text); with
        `indexed` false, only the notes found are read for passages (no wiki loaded) and no subset is named (no fields kept)."""
        pool = list(notes)
        seen = {n.rel for n in pool}
        if indexed and self._wiki is None:  # once an answer: a prompt over the window composes the notes again
            self._wiki = (root if root is not None else self.store.load()).all_notes()
        for note in self._with_status([*self._found, *(self._wiki or [])] if indexed else self._found):
            if note.rel not in seen:
                seen.add(note.rel)
                pool.append(note)
        copies, unread = sourced(self.store, pool)
        if unread:
            self.ctx.decide("answer_sources", "code", f"{unread} sources could not be read: left out", fallback=True)
        room = self._room(question, more)
        asked = reading.focus(question)  # what it asks, without the instructions around it; the model reads it whole
        first: list[reading.Copy] = []
        if indexed:
            attributes = self.sources.passages.attributes(c.raw for c in copies)
            day_of = lambda c: attributes.get(c.raw, ("", {}))[0]  # noqa: E731
            fields_of = lambda c: attributes.get(c.raw, ("", {}))[1]  # noqa: E731
            first = subset.named(asked, copies, day_of, fields_of, reading.MOST_PASSAGES)
            if first:
                self.ctx.decide("answer_sources", "code", f"{len(first)} sources of the subset the question names read first")

        def compose(read: list[Note]) -> tuple[list[Note], int]:
            return reading.with_passages(
                question,
                read,
                room,
                copies,
                self.store.raw_day,
                instructions=self._added,
                best=best,
                redact=self.redact,
                ranked=asked,
                first=first,
                head=self.sources.passages.head if indexed else None,
            )

        given, count = compose(notes)
        have = {n.rel for n in notes}
        alone = [n for n in given if n.rel not in have]  # the notes read only for their passages
        if alone:  # the notes that changed them are read too, as the notes found are, in the same room
            later = [n for n in self._with_updates(alone, where) if n.rel not in have and n.rel not in {a.rel for a in alone}]
            if later:
                notes = [*notes, *self._with_status(later)]
                given, count = compose(notes)
        if count:
            read = {n.rel for n in notes}
            under = len({n.rel for n in given} - read)
            said = f"{count} passages of {len(copies)} sources, {under} under notes not read otherwise"
            self.ctx.decide("answer_sources", "code", said)
        return given

    def _with_rows(self, question: str, notes: list[Note], asked: str = "") -> list[Note]:
        """The notes as the answer reads them: a spreadsheet sheet's note gets the rows of its sources the question needs.

        A sheet's note catalogues it; its data stays in the raw copy, as CSV (`sheets`). Copies of the notes are
        given, the files are untouched. The rows fill at most what the prompt has left after the notes, their "### path" lines and
        the question as it is asked (`asked`, with its hints; the question when not given); only the latest copy of each origin is
        read.
        """
        room = self.cfg.effective_read_chars - PROMPT_ROOM - len(asked or question) - sum(reading.room_of(n) for n in notes) - self._shrink
        out = []
        for note in notes:
            blocks = []
            for rel in _latest_raws(note):
                if room < 1_000:
                    break
                try:
                    raw = self.store.read(rel)
                except (FileNotFoundError, InputError, OKFDocumentError):
                    continue
                if raw.frontmatter.get("removed"):
                    continue
                if block := rows_for(question, raw.body, min(SHEET_CHARS, room - 2)):
                    blocks.append(block)
                    room -= len(block) + 2  # and the blank line before it
            out.append(replace(note, body=note.main_body() + "\n\n" + "\n\n".join(blocks)) if blocks else note)
        return out

    def _conflicting(self, question: str, notes: list[Note]) -> bool:
        """Whether the notes read disagree on the answer to the question (CROW, 2 notes at least); False when not asked or on an error.
        With no classifier (classic mode) it is not asked, and the answer gets no hint."""
        ctx = self.ctx
        if not self.cfg.answer_conflicts or ctx.classifier is None or len(notes) < 2:
            return False
        try:
            p = ctx.classifier.nouls(conflicts.conflict_state(question, notes), {"q": conflicts.CONFLICT}, op="ask/conflict")
        except ModelError as e:
            log.warning("classifier failed on the conflict question, no hint is added: %s", e)
            ctx.decide("conflict", "classifier", "error", fallback=True)
            return False
        disagree = p["q"] > conflicts.CONFLICT_MIN
        ctx.decide("conflict", "classifier", "hint" if disagree else "none", p["q"])
        return disagree

    def _with_updates(self, notes: list[Note], where: dict[str, Any] | None) -> list[Note]:
        """Each note that later documents of the wiki changed (its `changed_by`, `agents.arcs`) followed by the notes of those
        documents, the latest first, at most UPDATES_PER_NOTE for each and UPDATES_MOST in all; with `where`, only those it keeps. A
        note gone, or already read, is not read again. No call."""
        if not any(arcs_of(n.frontmatter, CHANGED_BY) for n in notes):
            return notes
        have = {n.rel for n in notes}
        out: list[Note] = []
        added = 0
        for note in notes:
            out.append(note)
            for entry in arcs_of(note.frontmatter, CHANGED_BY)[::-1][:UPDATES_PER_NOTE]:
                rel = entry["note"]
                if rel in have or added >= UPDATES_MOST or not self.store.is_note_path(rel):
                    continue
                try:
                    newer = self.store.read(rel)
                except (FileNotFoundError, InputError, OKFDocumentError):
                    continue
                if where and not fields_match(newer.frontmatter.get("fields"), where):
                    continue
                out.append(newer)
                have.add(rel)
                added += 1
        if added:
            self.ctx.decide("updates", "code", f"{added} notes of later documents read with the notes they changed")
        return out

    def _with_status(self, notes: list[Note]) -> list[Note]:
        """The notes as the answer reads them: those with update arcs carry the lines they give (`arcs.with_status`)."""

        def there(rel: str) -> bool:
            if rel not in self._there:
                self._there[rel] = self.store.is_note_path(rel) and ".." not in rel.split("/") and (self.store.root / rel).is_file()
            return self._there[rel]

        return arcs.with_status(notes, there)

    def _with_history(self, question: str, notes: list[Note]) -> tuple[list[Note], bool]:
        """Each note that was revised in place is followed by its archived version, if the question asks about the past (True)."""
        ctx = self.ctx
        if self.cfg.revisions != "replace" or ctx.classifier is None or not any(n.frontmatter.get("previous_version") for n in notes):
            return notes, False
        try:
            p = ctx.classifier.nouls(question, {"q": revisions.HISTORY}, op="ask/historical")["q"]
        except ModelError as e:
            log.warning("classifier failed on the historical question, no archive is read: %s", e)
            ctx.decide("historical", "classifier", "error", fallback=True)
            return notes, False
        ctx.decide("historical", "classifier", "archive" if p > revisions.HISTORY_MIN else "current", p)
        if p <= revisions.HISTORY_MIN:
            return notes, False
        out: list[Note] = []
        for note in notes:
            out.append(note)
            previous = note.frontmatter.get("previous_version")
            if not previous:
                continue
            try:
                old = self.store.read(str(previous))
                if all(old.rel != n.rel for n in notes):
                    out.append(old)
            except (FileNotFoundError, InputError, OKFDocumentError):
                log.warning("the archived version of %s is missing: %s", note.rel, previous)
        return out, True


class Sources:
    """`answer_sources` and `search_passages`: the passages of the raw copies of a wiki (`Wiki` holds one; a wiki on the client's
    models shares the one of the wiki it is made from, `memory.with_client`), in the index on disk (`passageindex.PassageIndex`,
    `root`: the bundle; None: in memory), which the wiki's writes keep in step (`written`) and every answer and search brings up to the
    raw folder first. Thread-safe."""

    def __init__(self, root: Path | None) -> None:
        self.passages = PassageIndex(root)

    def copies(self, store: WikiStore, notes: Sequence[Note], until: float | None = None) -> tuple[list[reading.Copy], int]:
        """The raw copies whose passages may be read under `notes`, each under the first that cites it, and how many could not be read:
        the latest copy of each origin a note cites (`_latest_raws`), a copy removed, of a spreadsheet, gone or that cannot be read
        (held by another program, not text: tried again once its file changes) left out. `until`: `PassageIndex.sync`."""
        self.passages.sync(store, until=until)
        under = _under(notes)
        states = self.passages.states(under)
        copies = [reading.Copy(raw, "", note) for raw, note in under.items() if states.get(raw) == OK]
        return copies, sum(1 for raw in under if states.get(raw) == BAD)

    def read(self, store: WikiStore, notes: Sequence[Note]) -> tuple[list[reading.Copy], int]:
        """`copies` without the index (its file failed): the copies of `notes`, each with its text read now, for `reading.best_passages`."""
        out: list[reading.Copy] = []
        unread = 0
        for raw, note in _under(notes).items():
            try:
                doc = store.read(raw)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, InputError, OKFDocumentError):
                unread += 1
                continue
            if not doc.frontmatter.get("removed") and parse_sheet(doc.body) is None:
                out.append(reading.Copy(raw, doc.body, note))
        return out, unread

    def best(
        self, store: WikiStore, until: float | None = None
    ) -> Callable[[str, Sequence[reading.Copy], int], list[tuple[reading.Copy, int, str]]]:
        """How a search ranks the passages of the copies of a note (`Wiki.search` with passages): the index, brought up to the raw
        folder first (`until`: `PassageIndex.sync`)."""
        self.passages.sync(store, until=until)
        return self.passages.best

    def written(self, store: WikiStore, paths: list[str] | None) -> None:
        """A write of the wiki changed `paths`: the raw copies among them are taken now, and for the notes among them which passages of
        their copies they say (`prime`); never raises (the next look takes them)."""
        try:
            self.passages.written(store, paths)
            if paths is not None and self.passages.made():
                notes = [n for p in paths if store.is_note_path(p.lstrip("/")) and (n := store.note_at(p.lstrip("/"))) is not None]
                self.prime(store, notes, sync=False)
        except Exception as e:
            log.warning("the passages' index did not take what a write changed: %s", e)

    def prime(self, store: WikiStore, notes: Sequence[Note], *, sync: bool = True) -> None:
        """For each of `notes` and each raw copy it cites (`_latest_raws`), which passages of the copy the note says word for word
        (`PassageIndex.prime`): what the first answer would work out, done ahead (`Wiki.build_index`, a note written)."""
        if sync:
            self.passages.sync(store)
        self.passages.prime(("/" + rel.strip().lstrip("/"), note) for note in notes for rel in _latest_raws(note))

    def forget(self, store: WikiStore) -> bool:
        """After a purge (`PassageIndex.forget`): whether the words of the copies purged are gone from the index's files."""
        try:
            return self.passages.forget(store)
        except Exception as e:
            log.warning("the passages' index did not forget the copies purged: %s", e)
            return False

    def close(self) -> None:
        self.passages.close()


def _under(notes: Sequence[Note]) -> dict[str, Note]:
    """The latest raw copy of each origin `notes` cite ("/raw/…"), with the first note that cites it."""
    under: dict[str, Note] = {}
    for note in notes:
        for rel in _latest_raws(note):
            under.setdefault("/" + rel.strip().lstrip("/"), note)
    return under


class _Tree:
    """The root folder for CROW's own `select`, loaded at the first attribute the step reads (`loaded`, None until then). Only that
    step is given it: it is not a `Folder` (no `isinstance`; the folders under it have the loaded root as parent)."""

    def __init__(self, store: WikiStore) -> None:
        self._store = store
        self.loaded: Folder | None = None

    def __getattr__(self, name: str) -> Any:
        if self.loaded is None:
            self.loaded = self._store.load()
        return getattr(self.loaded, name)


def _has_archive(notes: list[Note]) -> bool:
    """Whether an archived version of a note read is read too (`Researcher._with_history`)."""
    rels = {n.rel for n in notes}
    return any(str(n.frontmatter.get("previous_version") or "").lstrip("/") in rels for n in notes)


def _latest_raws(note: Note) -> list[str]:
    """The raw copies a note cites, newest first, only the latest of each origin (older versions of a sheet left out)."""
    seen: set[object] = set()
    out = []
    for source in reversed(note.frontmatter.get("sources") or []):
        if not isinstance(source, dict) or not str(source.get("resource", "")).startswith("/raw/"):
            continue
        origin = source.get("origin")
        key = (origin.get("source"), origin.get("account"), origin.get("id")) if isinstance(origin, dict) else source["resource"]
        if key not in seen:
            seen.add(key)
            out.append(str(source["resource"]))
    return out
