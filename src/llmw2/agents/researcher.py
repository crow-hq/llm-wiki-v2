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

import contextlib
import contextvars
import logging
import re
import sqlite3
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from typing import Any, cast

from llmw2.agents import arcs, conflicts, note_checks, reading, revisions, steps_classic, subset
from llmw2.agents.base import Decision
from llmw2.agents.prompts import ANSWER_WEIGH, Prompts
from llmw2.agents.steps import CROW, WINDOW_MARGIN, StepContext, Steps, check_answer, check_select
from llmw2.bundle.document import OKFDocumentError
from llmw2.bundle.links import inside
from llmw2.bundle.sheets import SHEET_CHARS, rows_for
from llmw2.bundle.sheets import parse as parse_sheet
from llmw2.bundle.store import Stamp, WikiStore
from llmw2.bundle.tree import CHANGED_BY, RAW, Folder, Note, arcs_of, fields_match, is_raw, is_remote, matching
from llmw2.config import PROMPT_ROOM, WikiConfig
from llmw2.errors import InputError, ModelError, PromptOverWindow
from llmw2.filer import PENDING
from llmw2.models.classifier import Classifier
from llmw2.models.llm import LLM
from llmw2.models.usage import UsageReport
from llmw2.passageindex import MAKING_S, Making, Sources, latest_raws
from llmw2.search import WORDS_ALONE, Found, NoteSearch, Pending

log = logging.getLogger(__name__)

NO_ANSWER = "The wiki has no notes relevant to this question."
UPDATES_PER_NOTE = 2  # the notes of later documents that changed a note, read after it (`_with_updates`): the latest first
UPDATES_MOST = 4  # ... and in all, for one answer
# characters a question's room always keeps for a hint that the notes may disagree; with the hint, the rest of it is kept too
HINT_ROOM = 206
WINDOW_TRIES = 8  # how many times the notes of an answer are composed again when the prompt is over the model's window
# `answer_reasoning`: the answer when the reply held only its reasoning, which is not given
REASONING_ONLY = "The notes were read, but no answer was written after the reasoning."
# the last line of an answer whose search was answered while the index was being built (`Answer.partial`)
PARTIAL_HINT = "(The search index is being built: the notes read may be incomplete.)"
# the last line of an answer that cites external notes, or gives a value only they have (`Answer.external`)
EXTERNAL_CITED = "(External, not written or confirmed by the user: [{notes}])"
_BRACKET = re.compile(r"\[([^\[\]]+)\]")
_UNSET: Any = object()
_CONFLICT_QUESTIONS = {"disagree": conflicts.CONFLICT, "contradicted": conflicts.CONTRADICTED}  # asked in one request
_STANDING = {"kind": (conflicts.STANDING, conflicts.STANDINGS)}  # ... and with `answer_refute` this Choice too
# the decisions that the one request of `answer_refute` stands for, after the reordering's, traced "error" when it fails
_TOGETHER_STEPS = ("conflict", "refute")
_HINTS = {  # by `conflicts.contrast`, when there is no refutation to show ("changed": with one too)
    "open": conflicts.OPEN_HINT, "excluded": conflicts.EXCLUDED_HINT, "changed": conflicts.CHANGED_HINT,
}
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
    # the cited notes that are external (`Note.external`), else the external notes read that alone have a value the text gives; the text
    # says it at its end
    external: list[str] = field(default_factory=list)
    message: str = ""  # `WORDS_ALONE` when the embedder did not answer the search of the notes, else ""

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "usage": self.usage.to_dict()}


def _ask_conflict(classifier: Classifier, state: str, *, refute: bool) -> dict[str, float]:
    """The probabilities of the `ask/conflict` request: the two conflict questions and, with `refute`, each answer of `_STANDING`
    ("kind_..."), in the same request."""
    if not refute:
        return classifier.nouls(state, _CONFLICT_QUESTIONS, op="ask/conflict")
    got, picked = classifier.nouls_and_choices(state, _CONFLICT_QUESTIONS, _STANDING, op="ask/conflict")
    return got | {f"kind_{k}": p for k, p in picked["kind"].probabilities.items()}


def _contrast(got: dict[str, float]) -> str:
    """`conflicts.contrast` of what `_ask_conflict` gave."""
    kind = {k.removeprefix("kind_"): p for k, p in got.items() if k.startswith("kind_")}
    return conflicts.contrast(got["disagree"], got["contradicted"], kind or None, one_voice="one_voice" in got)


def _hint_of(refutation: conflicts.Refutation | None, conflict: str, got: dict[str, float] | None) -> str:
    """The hint of an answer: that of a refutation shown, which also weighs the time when the probabilities of the conflict question
    (`got`) make "changed" likelier than "ruled_out"; else that of `conflict`, "" for "none"."""
    if refutation is None or conflict == "changed":
        return _HINTS.get(conflict, "")
    timed = got is not None and got.get("kind_changed", 0.0) > got.get("kind_ruled_out", 0.0)
    return conflicts.refuted_hint(refutation.score, timed=timed)


def _sifted(classifier: Classifier, question: str, refutation: conflicts.Refutation) -> conflicts.Refutation:
    """`refutation` with its text cut to its sentences that decide (`ask/refute_sentences`); whole on an error, or with fewer
    than two sentences."""
    if (made := conflicts.sifting(question, refutation)) is None:
        return refutation
    try:
        return made.judge(classifier.nouls(made.state, made.questions, op="ask/refute_sentences"))
    except ModelError as e:
        log.warning("classifier failed on the sentences of the refuting text, it is quoted whole: %s", e)
        return refutation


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
        self._layout = prompts = reading.QuestionLast(prompts, plain)
        # `answer_sources`: the pieces the options add to the answer's template, which its passages pay (`reading.with_passages`)
        answer = reading.ANSWER_PROMPT
        self._added = max(0, reading.pieces(prompts.load(answer)) - reading.pieces(plain.load(answer))) if cfg.answer_sources else 0
        self.ctx = StepContext(llm, classifier, prompts, cfg, system_prompt="researcher/system")
        self.ctx.window = cfg.window_tokens  # an answer's prompt over it is not sent (`PromptOverWindow`, see `ask`)
        self._extra = 0  # ... and less for the hint that the notes may disagree and the instruction with it
        self._shrink = 0  # characters less the answer's notes get, after a prompt that was over the window
        self._partial: str | None = None  # a search of this answer ran while the index was being built (`Found.partial`)
        self._words_alone = False  # ... or without the embedder there is (`Found.words_alone`)
        self._found: list[Note] = []  # the notes the searches of this answer found, in their order (`answer_sources`)
        self._wiki: list[Note] | None = None  # the notes of the wiki whose sources this answer reads (`answer_sources`), once loaded
        self._citers: dict[str, tuple[Stamp, str, list[str]]] | Any | None = _UNSET  # `SearchIndex.raw_citers()` for this answer
        self._there: dict[str, bool] = {}  # whether a note an update arc names is in the wiki, for this answer (`_with_status`)
        # the conflict question asked on the notes the search found, beside their reordering (`_conflict_ahead`); None: not asked yet
        self._ahead: Future[dict[str, float]] | None = None
        # with `answer_refute`, in its place the one request (`_ask_together`): its conflict probabilities ({}: it failed; None: not
        # sent) and what it found against the statement
        self._together: dict[str, float] | None = None
        self._against: conflicts.Refutation | None = None
        self._raws: dict[str, str | None] = {}  # the raw copies `conflicts.told` read for this answer
        self._trial_search: Callable[[str, int], list[Note]] | None = None
        self._shows = False
        self._question = self._words = self._translation = ""
        self._where: dict[str, Any] | None = None  # the question's `where`, and what its day adds to it, for `_conflict_ahead`
        self._more = 0

    def ask(
        self,
        question: str,
        where: dict[str, Any] | None = None,
        pending: Sequence[tuple[Pending, Note]] = (),
        *,
        day: date | None = None,
        translation: str = "",
    ) -> Answer:
        """`where` (field -> value) keeps the notes whose `fields` have all of them: a filter, not an access control. `pending`: entries
        not filed yet (already kept by `where`), each as the search takes it and as a note with no folder (`pending:<id>`): the search
        finds them as it does in `Wiki.search`, and the answer may read and cite them; a navigation of the folders does not see them.
        `day`: the day the question is asked, which the answer reads with it (`reading.asked_on`); the search does not read
        it. `translation`: the question in the other language of a wiki in two, by which the notes are found and chosen too, a note
        read in part is cut around both, and the passages of the sources and the rows of a sheet are ranked by both; the model that
        answers is given the question alone.
        With `answer_sources`, passages of the sources of the wiki's notes (of those `where` keeps) are read too
        (`reading.with_passages`), after the notes (`reading.stable_order`), and the notes they are read under count as read."""
        ctx = self.ctx
        self._partial = None
        self._words_alone = False
        self._found = []
        self._wiki = None
        self._citers = _UNSET
        self._there = {}
        self._ahead = self._together = self._against = None
        self._raws = {}
        self._trial_search = None
        library = self.steps.answer is steps_classic.answer  # a custom step gets the notes as they were ranked, as before
        shows = self._shows = library and self._layout.moves_question()
        self._question = question
        self._translation = translation.strip()
        # what `select` finds the notes with, and what a note read in part is cut around
        words = self._words = f"{question}\n{translation}" if self._translation else question
        self._where = where
        self._more = len(reading.asked_on(question, day)) - len(question) if day is not None else 0
        self._layout.hints, self._layout.voices, self._layout.weigh = (), "", ""  # nothing of a question asked before
        self._extra = 0
        ctx.partial = False
        ctx.helps = None
        # CROW's select gives the notes found before it reorders them: the conflict question goes out then, beside the reordering, with
        # a classifier whose calls may go out before they are known to be needed (not the MCP client's: `Classifier.ahead`), and not
        # on a model whose window the wiki read (Ollama's `num_ctx`): there the room holds few notes and the reordering often changes
        # them, so the question would be asked of notes the answer does not read; it is asked after the reordering, as before
        classifier = ctx.classifier
        ahead = self.cfg.answer_conflicts and classifier is not None and classifier.ahead and ctx.window is None
        ctx.found_hook = self._conflict_ahead if ahead else None
        with ctx.llm.usage.span() as used:
            known = [n for _, n in pending]  # the notes not of the tree that `select` may return
            root: Folder | None
            try:
                try:
                    if self.search is not None and not where and self.steps.select is CROW.select:
                        # CROW's own select reads the notes the search finds, and the tree only to navigate when it finds none: the notes
                        # found are read from their files, and the tree is loaded only if the step looks at it
                        tree = _Tree(self.store)
                        ctx.search = self._reader(pending, known)
                        self._trial_search = self._words_reader(pending)
                        out = self.steps.select(ctx, cast(Folder, tree), words)  # it stands for the root, see `_Tree`
                        root = tree.loaded
                    else:
                        root = self.store.load()
                        if self.search is not None:
                            ctx.search = self._finder(root, where, pending)
                            self._trial_search = self._words_finder(root, where, pending)
                        else:
                            self._trial_search = ctx.search
                        if where:
                            root = matching(root, where)
                        out = self.steps.select(ctx, root, words)
                finally:
                    ctx.found_hook = ctx.helps = None  # this question's only: no select after it calls it
                notes = check_select(out, root, known)
                refute = self.cfg.answer_conflicts and self.cfg.answer_refute
                refutation: conflicts.Refutation | None = None
                asked_ahead = self._together is not None
                notes = self._with_updates(notes, where)
                notes, past = self._with_history(question, notes, where)
                notes = self._with_status(notes)
                shown = reading.asked_on(question, day) if day is not None else question
                # a prompt over the model's window is not sent (`PromptOverWindow`): the room of the notes is made smaller and the notes
                # are composed again, a few times at most
                base_found = found = notes
                conflict: str | None = None  # "none", "open", "excluded" or "changed" (`conflicts.contrast`)
                base_conflict = "none"  # what the conflict question alone says, for option off and when the pair is left out
                hint = ""  # of `conflict`
                left_out = False  # the two texts of a refutation had no place in the prompt: no hint about them
                weighed = False  # the reply was asked to weigh the notes first
                # two texts can be set side by side before the question, by the library's answer with a template that moves it; then comes
                # the instruction to weigh the notes
                weigh = self.ctx.prompts.load(ANSWER_WEIGH).strip() if shows else ""
                more = len(shown) - len(question)
                past_now = False
                one_read = False  # of the notes the prompt was last composed with
                decision_mark = 0
                room_used = 0

                def prepare() -> tuple[list[Note], list[Note], list[Note], str, bool]:
                    nonlocal one_read
                    one_read = len(notes) == 1  # before what is returned takes their place, with the passages of the sources
                    self._trace_room(question, found, notes, more)
                    cur_hints = [revisions.HISTORY_HINT] if past_now else []
                    cur_refuted = refutation is not None and not past_now and not left_out
                    if hint and (refutation is None or cur_refuted):
                        cur_hints.append(hint)
                    # what changed with time is told by day, and needs no weighing
                    use_weigh = cur_refuted if refutation is not None else conflict == "excluded" and not past_now
                    use_weigh = use_weigh and conflict != "changed"
                    self._layout.weigh = weigh if use_weigh else ""
                    cur_asked = "\n\n".join([shown, *cur_hints])
                    cur_notes = self._with_sources(question, found, root, more, where) if self.cfg.answer_sources else notes
                    if any(n.external for n in cur_notes):
                        cur_hints.append(reading.EXTERNAL_HINT)
                        cur_asked = "\n\n".join([shown, *cur_hints])
                    cur_given = self._with_rows(question, cur_notes, cur_asked)
                    cur_order = cur_given
                    if library:
                        ordered = reading.stable_order(cur_given, sources_last=self.cfg.answer_sources)
                        cur_order = reading.fenced(reading.unrepeated(ordered))
                    cur_laid = self._laid_out(shown, cur_hints)
                    self._layout.voices = ""
                    pair = {refutation.note.rel, refutation.by.rel} if cur_refuted and refutation is not None else set()
                    shown_pair = pair <= {n.rel for n in cur_notes}
                    if conflict == "changed" and shows and not past_now and shown_pair and (cur_refuted or refutation is None):
                        # the notes read as found: one cut, or with passages of its sources, is not what its sources say
                        read = {n.rel for n in notes}
                        originals = [n for n in found if n.rel in read]
                        said = conflicts.by_day(self._words, refutation, originals, self.store.raw_day, self._raw_text)
                        self._layout.voices = self._fitting(said, cur_order, cur_asked)
                    elif cur_refuted and refutation is not None:
                        if shown_pair:
                            self._layout.voices = self._fitting(conflicts.side_by_side(refutation), cur_order, cur_asked)
                    elif refutation is None and conflict in _HINTS and not past_now and shows:
                        self._layout.voices = self._voices(cur_given, cur_order, cur_asked)
                    return cur_notes, cur_given, cur_order, cur_laid, cur_refuted

                def drop_refutation(*, keep_room: bool = False) -> None:
                    nonlocal found, conflict, hint, left_out, notes, past_now, refutation
                    del ctx.decisions[decision_mark:]
                    left_out = True
                    refutation = None
                    found = base_found
                    conflict = base_conflict
                    hint = _HINTS.get(conflict, "")
                    if hint:
                        more_room = len(weigh) + 2 if weigh and conflict == "excluded" else 0
                        self._extra = len(hint) - HINT_ROOM + more_room
                    else:
                        self._extra = 0
                    if keep_room:
                        self._shrink += max(0, self._room(question, more) - room_used)
                    notes = self._within_room(question, found, more)
                    past_now = past and _has_archive(notes)

                def alone() -> bool:
                    """"changed" of one note read, which holds only with the list of what it tells by day."""
                    return conflict == "changed" and one_read and not past_now

                def unchange(*, keep_room: bool = False) -> None:
                    """"none" in place of it, the prompt and the room of the notes as in that case."""
                    nonlocal base_conflict
                    base_conflict = "none"
                    ctx.decisions[:] = [replace(d, choice="none") if d.step == "conflict" else d for d in ctx.decisions]
                    drop_refutation(keep_room=keep_room)

                for attempt in range(WINDOW_TRIES + 1):
                    notes = self._within_room(question, found, more)
                    past_now = past and _has_archive(notes)  # the archived versions may be the notes left out
                    decision_mark = len(ctx.decisions)
                    if conflict is None:  # asked once: the notes of a smaller room are some of the same ones
                        got = self._disagreement(question, notes, found)
                        # "excluded" with no refutation is `conflicts.contrast`'s: asked, with `answer_refute`, of two notes at least
                        base_conflict = _contrast(got) if got else "none"
                        is_open = base_conflict == "open"
                        if refute and base_conflict == "excluded" and len(notes) < 2:
                            base_conflict = "none"
                        if refute:
                            conflict_ok = got is None or bool(got)  # answered or does not apply, not failed ({})
                            can_show = conflict_ok and not is_open and not past_now and shows
                            if asked_ahead:
                                if can_show and notes:
                                    refutation = self._refutation(question, notes)
                            elif can_show and notes and (len(notes) >= 2 or self.cfg.crow.k >= 2):
                                by_rel = {n.rel: n for n in found}
                                full_notes = [by_rel[n.rel] for n in notes if n.rel in by_rel]
                                refutation = self._refutation(question, full_notes)
                        conflict = base_conflict if refutation is None or base_conflict == "changed" else "excluded"
                        if got:
                            ctx.decide("conflict", "classifier", conflict, got["disagree"], scores=got)
                        decision_mark = len(ctx.decisions)
                        if refutation is not None:
                            have_found = {m.rel for m in found}
                            missing = [n for n in (refutation.note, refutation.by) if n.rel not in have_found]
                            if missing:
                                added = [
                                    n for n in self._with_status(self._with_updates(missing, where)) if n.rel not in have_found
                                ]
                                if added:
                                    found = [found[0], *added, *found[1:]]
                        hint = _hint_of(refutation, conflict, got)
                        if hint:  # the notes again, with room for the hint, and for the instruction if it is used
                            more_room = len(weigh) + 2 if weigh and conflict == "excluded" else 0
                            self._extra = len(hint) - HINT_ROOM + more_room
                            notes = self._within_room(question, found, more)
                        if refutation is not None:
                            pair = {refutation.note.rel, refutation.by.rel}
                            if not (pair <= {n.rel for n in notes}) and found:
                                by_rel = {n.rel: n for n in found}
                                head = found[0]
                                promoted = [
                                    by_rel[r] for r in (refutation.note.rel, refutation.by.rel) if r in by_rel and r != head.rel
                                ]
                                prom_rels = {head.rel, *(n.rel for n in promoted)}
                                found = [head, *promoted, *(n for n in found[1:] if n.rel not in prom_rels)]
                                notes = self._within_room(question, found, more)
                        past_now = past and _has_archive(notes)
                    room_used = self._room(question, more)
                    text = NO_ANSWER
                    given: list[Note] = []
                    if not notes:
                        self._trace_room(question, found, notes, more)
                        break
                    try:
                        notes, given, order, laid, refuted = prepare()
                        while not self._layout.voices and (alone() or refuted):
                            (unchange if alone() else drop_refutation)()
                            room_used = self._room(question, more)
                            if not notes:
                                break
                            notes, given, order, laid, refuted = prepare()
                        if not notes:
                            self._trace_room(question, found, notes, more)
                            break
                        reply = _UNSET  # not None: a step of the caller may give it, which `check_answer` refuses
                        while reply is _UNSET:
                            try:
                                reply = self.steps.answer(ctx, laid, order)
                            except PromptOverWindow:
                                if not self._layout.voices:
                                    raise
                                if not (refuted or alone()):
                                    self._layout.voices = ""  # they are left out before the notes are cut
                                    continue
                                (unchange if alone() else drop_refutation)(keep_room=True)
                                if not notes:
                                    break
                                notes, given, order, laid, refuted = prepare()
                                if alone() and not self._layout.voices:
                                    unchange(keep_room=True)
                                    notes, given, order, laid, refuted = prepare()
                        if reply is _UNSET:
                            self._trace_room(question, found, notes, more)
                            text, given = NO_ANSWER, []
                            break
                        text = check_answer(reply)
                        weighed = bool(self._layout.weigh)
                        # a reply that is all reasoning, when only this instruction asked for it: once more without, so no answer is lost
                        if weighed and not self.cfg.answer_reasoning and not reading.without_reasoning(text):
                            said = "the reply held only its reasoning: asked again without the instruction"
                            ctx.decide("answer_reasoning", "code", said, fallback=True)
                            self._layout.weigh = ""
                            text = check_answer(self.steps.answer(ctx, laid, order))
                        if self._layout.voices:
                            said = f"{self._layout.voices.count(chr(10))} sentences of the notes set out by day"
                            if refuted and not left_out:
                                said = "a statement and what refutes it set side by side"
                            if self._layout.voices.startswith(conflicts.BY_DAY_LEAD):
                                said = "what the notes tell of it set out by day"
                            ctx.decide("voices", "code", said)
                        break
                    except PromptOverWindow as over:
                        if attempt == WINDOW_TRIES:  # the question and the template alone are over the window: no call is made
                            said = f"no prompt fits the window of {over.window} tokens: no answer"
                            ctx.decide("answer_room", "code", said, fallback=True)
                            text, notes, given = NO_ANSWER, [], []
                            break
                        self._shrink += max(0, self._room(question, more) - room_used) + over.chars_to_drop()
                        said = f"prompt over the window by about {over.over} tokens: {self._shrink} characters less"
                        ctx.decide("answer_room", "code", said)
                if given:
                    self._detect_cut(used)
                    if weighed or self.cfg.answer_reasoning:
                        text = self._without_reasoning(text)
                    # a quotation the notes read do not have is not given as theirs: its marks go, its words stay (no call)
                    text, wrong = note_checks.unquoted(text, "\n\n".join(n.full_text() for n in given))
                    if wrong:
                        ctx.decide("quote_unquoted", "code", f"{len(wrong)} quotations not in the notes read")
            finally:
                self._drain_ahead()
        read = {n.rel for n in notes}
        citations = [c for c in dict.fromkeys(_cited(text)) if c in read]
        titles = {n.rel: n.title for n in notes if n.rel in citations}
        external = [c for c in citations if any(n.rel == c and n.external for n in notes)] or self._only_external(text, given)
        if external:  # said by the code, whatever the model made of it
            text = f"{text}\n\n{EXTERNAL_CITED.format(notes=', '.join(external))}"
        if self._partial is not None:  # said in the answer itself, for whoever reads only its text (an MCP client's model)
            text = f"{text}\n\n{PARTIAL_HINT}"
        cited = {c: titles[c] for c in citations}
        return Answer(
            text, citations, [n.rel for n in notes], ctx.decisions, used, titles=cited, partial=self._partial, external=external,
            message=WORDS_ALONE if self._words_alone else "",
        )

    def _only_external(self, text: str, given: Sequence[Note]) -> list[str]:
        """The external notes among those read that have a value of the answer (`note_checks.values`) no other note read has: an answer
        that is the value alone cites nothing. A note is looked at whole, also when it was read in part. No model call; a value the
        answer writes in another form is not found."""
        if not any(n.external for n in given):
            return []
        whole = {n.rel: note_checks.plain(f"{n.full_text()}\n{(self.store.note_at(n.rel) or n).full_text()}") for n in given}
        found = [v for v in note_checks.values(text) if not any(note_checks.has(whole[n.rel], v) for n in given if not n.external)]
        return [n.rel for n in given if n.external and any(note_checks.has(whole[n.rel], v) for v in found)]

    def _make_finder(
        self,
        by_rel: dict[str, Note],
        where: dict[str, Any] | None,
        pending: Sequence[tuple[Pending, Note]],
        *,
        words_only: bool = False,
        load: bool = False,
        known: list[Note] | None = None,
    ) -> Callable[[str, int], list[Note]]:
        """Shared search callable: asks for `k`, and retries with `k + d` only when `_once` actually drops `d` duplicates."""
        search = self.search
        assert search is not None
        waiting = [hit for hit, _ in pending]
        filed = _filed_in(pending)

        def resolve(found: Found) -> list[Note]:
            out: list[Note] = []
            for rel, _, _ in found:
                if rel not in by_rel:
                    if not load or (note := self.store.note_at(rel)) is None:
                        continue
                    by_rel[rel] = note
                    if known is not None:
                        known.append(note)
                out.append(by_rel[rel])
            return out

        def find(query: str, k: int) -> list[Note]:
            ask = k
            while True:
                found = search.find(self.store, query, ask, where, waiting, words_only=words_only)
                if not words_only:
                    self._saw(found)
                raw = resolve(found)
                out = self._once(raw, filed, k)
                dropped = len(raw) - len(out)
                if not filed or len(out) >= k or dropped <= ask - k or len(found) < ask:
                    break
                ask = k + dropped
            if not words_only:
                self._found += out
            return out

        return find

    def _finder(
        self, root: Folder, where: dict[str, Any] | None, pending: Sequence[tuple[Pending, Note]] = ()
    ) -> Callable[[str, int], list[Note]]:
        """The search of the notes `where` keeps, and of the entries not filed yet, as `Wiki.search` runs it."""
        by_rel = {n.rel: n for n in root.all_notes()} | {n.rel: n for _, n in pending}
        return self._make_finder(by_rel, where, pending)

    def _words_finder(
        self, root: Folder, where: dict[str, Any] | None, pending: Sequence[tuple[Pending, Note]] = ()
    ) -> Callable[[str, int], list[Note]]:
        """BM25-only search for `conflicts.trial`: never calls the embedder and never mutates `_found` or `_words_alone`."""
        by_rel = {n.rel: n for n in root.all_notes()} | {n.rel: n for _, n in pending}
        return self._make_finder(by_rel, where, pending, words_only=True)

    def _words_reader(self, pending: Sequence[tuple[Pending, Note]]) -> Callable[[str, int], list[Note]]:
        """BM25-only `_reader` for `conflicts.trial`: never calls the embedder and never mutates `_found` or `_words_alone`."""
        return self._make_finder({n.rel: n for _, n in pending}, None, pending, words_only=True, load=True)

    def _once(self, notes: list[Note], filed: dict[str, str], k: int) -> list[Note]:
        """The best `k` of what a search gave, each memory once: an entry of `filed` (its path -> the note it was filed in) whose note
        this search, or an earlier one of this answer, found gives its place to that note."""
        if not filed:
            return notes
        by_rel = {n.rel: n for n in [*self._found, *notes]}
        kept = [by_rel.get(filed.get(n.rel, ""), n) for n in notes]
        return list({n.rel: n for n in kept}.values())[:k]

    def _saw(self, found: Found) -> None:
        if found.partial is not None:
            self._partial = found.partial.sentence()
            self.ctx.partial = True
        self._words_alone |= found.words_alone

    def _reader(self, pending: Sequence[tuple[Pending, Note]], known: list[Note]) -> Callable[[str, int], list[Note]]:
        """`_finder` with no `where` and no tree: each note found is taken as a load would take it (`WikiStore.note_at`), once; one gone
        since the search, or no longer a note, is left out, as a load would leave it out. The notes taken are added to `known`."""
        return self._make_finder({n.rel: n for _, n in pending}, None, pending, load=True, known=known)

    def _within_room(self, question: str, notes: list[Note], more: int = 0) -> list[Note]:
        """The notes the answer reads (`within`), in what its prompt holds: `effective_read_chars` less PROMPT_ROOM, the question and
        the hints it may get (`more`: the characters the question gets, the day it is asked). A prompt over the model's window is not
        refused everywhere: Ollama cuts its start, where the notes ranked first are, and says nothing."""
        return reading.within(self._words, notes, self._room(question, more))

    def _trace_room(self, question: str, notes: list[Note], given: list[Note], more: int = 0) -> None:
        """The decision of `_within_room`, when a note is cut or left out."""
        room = self._room(question, more)
        whole = {id(n) for n in notes}
        cut = sum(id(n) not in whole for n in given)
        if cut or len(given) < len(notes):
            read = sum(reading.room_of(n) for n in given)
            said = f"{len(notes) - len(given)} of {len(notes)} notes left out, {cut} read in part: {read} of {room} characters"
            self.ctx.decide("answer_room", "code", said)

    def _voices(self, notes: list[Note], order: list[Note], asked: str) -> str:
        """`conflicts.voices` of the notes read, but the external ones; "" when the prompt has no room left: no note is cut for it."""
        return self._fitting(conflicts.voices(self._words, [n for n in notes if not n.external], self.store.raw_day), order, asked)

    def _fitting(self, said: str, order: list[Note], asked: str) -> str:
        """`said` when the prompt has room for it as a second block of notes, else ""."""
        room = self.cfg.effective_read_chars - PROMPT_ROOM - len(asked) - sum(map(reading.room_of, order)) - self._shrink
        room -= len(self._layout.weigh)
        return said if len(said) + len("<notes>\n\n</notes>\n\n") <= room else ""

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
        hints = len(revisions.HISTORY_HINT) + HINT_ROOM + 4 + self._extra
        return self.cfg.effective_read_chars - PROMPT_ROOM - len(question) - more - hints - self._shrink

    def _raw_citers(self, root: Folder | None, where: dict[str, Any] | None) -> dict[str, tuple[Stamp, str, list[str]]] | None:
        """Per-note raw citations from the complete on-disk `SearchIndex`, cached for this answer; None when unavailable or unnecessary."""
        if root is not None or where or self._partial is not None or self.search is None:
            return None
        if self._citers is _UNSET:
            self._citers = self.search.index.raw_citers()
        return cast(dict[str, tuple[Stamp, str, list[str]]] | None, self._citers)

    def _with_sources(
        self, question: str, notes: list[Note], root: Folder | None, more: int = 0, where: dict[str, Any] | None = None
    ) -> list[Note]:
        """`answer_sources`: the notes the answer reads (`notes`, as found) with passages of the sources of the wiki's notes
        (`reading.with_passages`): the latest raw copy of each origin they cite, a copy removed or of a spreadsheet left out (its rows have
        their own way in, `_with_rows`), ranked by BM25 on the question and its `translation` (when given) over the passages of all of them
        (the index on disk, `passageindex.PassageIndex`), each read under the first note that cites it: the notes read, then the others the
        search found, then those of the wiki (`root`, the tree `where` keeps; validated against `SearchIndex` without loading every note
        when complete, else loaded), so that a fact a note left out is read even when the note is not found. The passages are ranked on what
        the question asks (`reading.focus`, on `translation` by itself too when given); the sources of a set `question` names by a date, or
        a single source it names (`subset.named`), get a passage each first.
        Each passage goes through the wiki's `redact`. A copy that cannot be read is left out (traced). No more characters than the notes
        alone, and no more pieces than the notes as found less the instructions the options add to the answer's template; the decision is
        traced when a passage is read. A note read only for its passages brings the notes of the later documents that changed it
        (`_with_updates`, `where` keeps them) inside the same room: they are added to the notes as found and the whole is composed again.
        When the index's file fails (locked by another program past its wait, a full disk, an I/O error) the answer goes on without it: the
        passages of the copies of the notes found, read now (`Sources.read`), traced as a fallback; and so it does while the index is being
        made (a wiki that never had it, a raw folder changed by another program), once MAKING_S seconds of the answer went to making it,
        counted from when the copies are first looked for and only for the work to do: an index whole never makes the answer fall back.
        What was made is kept for the next."""
        until: float | None = None
        citers = self._raw_citers(root, where)

        def made(store: WikiStore, pool: Sequence[Note]) -> tuple[list[reading.Copy], int]:
            nonlocal until
            if until is None:  # after the tree is loaded (or citers fetched): its time is not the index's
                until = time.monotonic() + MAKING_S
            if citers is not None:
                got = self.sources.copies_indexed(store, pool, citers, with_status=self._with_status, until=until)
            else:
                got = self.sources.copies(store, pool, until)
            self.sources.passages.ready(got[0], until)
            return got

        try:
            return self._sourced(
                question, notes, root, more, where, made, self.sources.passages.best, indexed=True, fast=citers is not None
            )
        except Making as e:
            log.info("the passages' index is being made, the answer reads the sources of the notes found without it: %s", e)
            self.ctx.decide("answer_sources", "code", "the passages' index is being made: the sources of the notes found", fallback=True)
        except sqlite3.Error as e:
            log.warning("the passages' index failed, the answer reads the sources of the notes found without it: %s", e)
            said = f"the passages' index failed ({type(e).__name__}): the sources of the notes found"
            self.ctx.decide("answer_sources", "code", said, fallback=True)
        return self._sourced(question, notes, None, more, where, self.sources.read, None, indexed=False, fast=False)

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
        fast: bool = False,
    ) -> list[Note]:
        """`_with_sources` with the copies `sourced` gives and the ranking `best` (None: `reading.best_passages` on their text); with
        `indexed` false, only the notes found are read for passages (no wiki loaded) and no subset is named (no fields kept). With `fast`
        true, the remaining wiki notes come lazily from `SearchIndex.raw_citers` via `Sources.copies_indexed`, without calling
        `store.load()`."""
        pool = list(notes)
        seen = {n.rel for n in pool}
        if indexed and not fast:
            if self._wiki is None:  # once an answer: a prompt over the window composes the notes again
                self._wiki = (root if root is not None else self.store.load()).all_notes()
            extra = [*self._found, *self._wiki]
        else:
            extra = self._found
        for note in self._with_status(extra):
            if note.rel not in seen:
                seen.add(note.rel)
                pool.append(note)
        copies, unread = sourced(self.store, pool)
        if unread:
            self.ctx.decide("answer_sources", "code", f"{unread} sources could not be read: left out", fallback=True)
        room = self._room(question, more)
        asked = reading.focus(question)  # what it asks, without the instructions around it; the model reads it whole
        # `focus` on each language by itself: on the two joined, a question mark or colon in one would drop the other
        ranked = f"{asked}\n{reading.focus(self._translation)}" if self._translation else asked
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
                self._words,
                read,
                room,
                copies,
                self.store.raw_day,
                instructions=self._added,
                best=best,
                redact=self.redact,
                ranked=ranked,
                first=first,
                head=self.sources.passages.head if indexed else None,
                version_of_raw=self.store.raw_version_at,
                for_answer=self._with_status,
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
        room -= len(self._layout.weigh)
        out = []
        for note in notes:
            blocks = []
            for rel in latest_raws(note):
                if room < 1_000:
                    break
                try:
                    raw = self.store.read(rel)
                except (FileNotFoundError, InputError, OKFDocumentError):
                    continue
                if raw.frontmatter.get("removed"):
                    continue
                if block := rows_for(question, raw.body, min(SHEET_CHARS, room - 2), self._translation):
                    blocks.append(block)
                    room -= len(block) + 2  # and the blank line before it
            out.append(replace(note, body=note.main_body() + "\n\n" + "\n\n".join(blocks)) if blocks else note)
        return out

    def _conflict_ahead(self, found: list[Note], k: int) -> dict[str, float] | None:
        """CROW's select found these notes (in the search's order; it reads the first `k`): the conflict question is asked on the first `k`
        now, in a thread of its own (in a copy of the context: the usage span and the spending cap follow), while the select reorders
        them; the answer takes its probabilities (`_disagreement`) instead of asking after the reordering on the notes read. The notes
        are those the answer would read in their place: with the notes of the documents that changed them, their status lines and the room
        of the answer (no call); the state takes about the characters a state on the notes the reordering keeps takes
        (`conflicts.ahead_chars`), so the question costs what it did. Not asked here when an archived version may be read with them
        (`_with_history` asks the classifier first): then it is asked after the reordering, as without CROW's select.

        With `answer_refute`, when the select reorders and the two texts of a refutation can be shown, one request asks this, the
        trial and the reordering at once (`_ask_together`): what each note found helps the answer is returned, and the select takes it
        in place of its own question. None: the select reorders as always, also when that request would be too large (the questions
        are then asked apart)."""
        classifier = self.ctx.classifier
        refute = self.cfg.answer_conflicts and self.cfg.answer_refute
        if self._ahead is not None or self._together is not None or classifier is None or min(k, len(found)) < 2:
            return None
        if refute and not (self.cfg.crow.rerank and self._shows):
            return None
        if self.cfg.revisions == "replace" and any(n.frontmatter.get("previous_version") for n in found):
            return None
        question = self._question
        read = self._with_status(self._with_updates(found[:k], self._where, trace=False))
        read = reading.within(self._words, read, self._room(question, self._more))
        if len(read) < 2:  # not asked on the notes read either
            return None
        if refute:
            return self._ask_together(classifier, found)
        state = conflicts.conflict_state(question, read, conflicts.ahead_chars(question, found, len(read)), merged=False)
        pool = ThreadPoolExecutor(1, thread_name_prefix="llmw2-conflict")
        run = contextvars.copy_context().run
        self._ahead = pool.submit(run, lambda: _ask_conflict(classifier, state, refute=False))
        pool.shutdown(wait=False)
        return None

    def _ask_together(self, classifier: Classifier, found: list[Note]) -> dict[str, float] | None:
        """`conflicts.together` on the notes found, asked now (`ask/together`): the probability that each helps the answer, by path,
        and, kept for `_disagreement` and `_refutation`, the rest. {} when it fails: the order of the search is kept. None, and
        nothing is sent, when its state would take more than half of the classifier's `request_chars`."""
        made = conflicts.trial(self._question, found, self._trial_search, terms_text=self._words)
        one = conflicts.together(self._question, found, made, self._raw_text)
        if len(one.state) > classifier.request_chars // 2:
            return None
        try:
            got, picked = classifier.nouls_and_choices(one.state, one.nouls, one.choices, op="ask/together")
        except ModelError as e:
            log.warning("classifier failed on the notes found, their order is kept and no hint is added: %s", e)
            self._together = {}
            return {}
        relevance, self._together, self._against = one.judge(got, picked["kind"].probabilities)
        return relevance

    def _raw_text(self, resource: str) -> str | None:
        """The text of a raw copy ("/raw/…") as `conflicts.told` shows it, through the wiki's `redact`, read once an answer; None
        when it cannot be read, when it is larger than `conflicts.RAW_MOST`, of a spreadsheet, or removed at its source."""
        if resource not in self._raws:
            text = None
            if is_raw(resource) and not is_remote(resource):  # the text alone first: looking at a path of another machine reaches it
                path = self.store.root / resource.lstrip("/")
                with contextlib.suppress(OSError, ValueError, InputError):  # OKFDocumentError is a ValueError
                    held = self.store._folders.holds(path) and inside(self.store.root / RAW, path)
                    if held and path.stat().st_size <= conflicts.RAW_MOST:
                        fm, body = self.store.read_raw(resource)
                        if not fm.get("removed") and parse_sheet(body) is None:
                            text = body
            if text is not None and self.redact is not None:  # outside: an error of the caller's redactor is not one of reading
                text = self.redact(text)
            self._raws[resource] = text
        return self._raws[resource]

    def _drain_ahead(self) -> None:
        """Cancel the background question if not started yet, and wait for it if running, before leaving `usage.span()`."""
        ahead, self._ahead = self._ahead, None
        if ahead is not None and not ahead.cancel() and not ahead.done():
            wait_futures([ahead])

    def _disagreement(self, question: str, notes: list[Note], found: list[Note]) -> dict[str, float] | None:
        """The probabilities of the conflict question on the notes read (CROW, 2 notes at least, or with `answer_refute` one made of
        more sources); None when not asked, {} on an error. With no classifier (classic mode) it is not asked. Asked on the notes the
        search found when CROW's select gave them (`_conflict_ahead`), else on the notes read, which with `answer_refute` are shown
        as `conflicts.told` gives them, taken whole from `found`."""
        ctx = self.ctx
        if self._together is not None:
            if not self._together:
                for step in _TOGETHER_STEPS:
                    ctx.decide(step, "classifier", "error", fallback=True)
            return self._together
        refute = self.cfg.answer_conflicts and self.cfg.answer_refute
        can_ask = conflicts.askable(notes) if refute else len(notes) >= 2
        if not self.cfg.answer_conflicts or ctx.classifier is None or not can_ask:
            return None
        try:
            if self._ahead is not None:
                return self._ahead.result()
            if refute:
                whole = {n.rel: n for n in found}
                state = conflicts.conflict_state(
                    question,
                    [whole.get(n.rel, n) for n in notes],
                    say=lambda n: conflicts.told(question, n, self._raw_text).text,
                )
            else:
                state = conflicts.conflict_state(question, notes, merged=False)
            return _ask_conflict(ctx.classifier, state, refute=refute)
        except ModelError as e:
            log.warning("classifier failed on the conflict question, no hint is added: %s", e)
            ctx.decide("conflict", "classifier", "error", fallback=True)
            return {}

    def _refutation(self, question: str, notes: list[Note]) -> conflicts.Refutation | None:
        """What refutes a statement of the notes, above `conflicts.REFUTED_MIN`, cut to its sentences that decide; None else, and on
        an error. That of the one request when it was sent, else asked on `notes` and what the wiki's search adds to them."""
        ctx = self.ctx
        if not (self.cfg.answer_conflicts and self.cfg.answer_refute) or ctx.classifier is None:
            return None
        if self._together is not None:
            refutation = self._against
        else:
            made = conflicts.trial(question, notes, self._trial_search, terms_text=self._words)
            if made is None:
                return None
            try:
                refutation = made.judge(ctx.classifier.nouls(made.state, made.questions, op="ask/refute"))
            except ModelError as e:
                log.warning("classifier failed on the refute question, no hint is added: %s", e)
                ctx.decide("refute", "classifier", "error", fallback=True)
                return None
        if refutation is None:
            return None
        ctx.decide("refute", "classifier", refutation.by.rel, refutation.score, scores=refutation.scores)
        if refutation.score <= conflicts.REFUTED_MIN:
            return None
        return _sifted(ctx.classifier, question, refutation)

    def _with_updates(self, notes: list[Note], where: dict[str, Any] | None, *, trace: bool = True) -> list[Note]:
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
        if added and trace:
            self.ctx.decide("updates", "code", f"{added} notes of later documents read with the notes they changed")
        return out

    def _with_status(self, notes: list[Note]) -> list[Note]:
        """The notes as the answer reads them: those with update arcs carry the lines they give (`arcs.with_status`)."""

        def there(rel: str) -> bool:
            if rel not in self._there:
                self._there[rel] = self.store.is_note_path(rel) and ".." not in rel.split("/") and (self.store.root / rel).is_file()
            return self._there[rel]

        return arcs.with_status(notes, there, arcs.shown_by(self._where, self.store.note_at))

    def _with_history(self, question: str, notes: list[Note], where: dict[str, Any] | None = None) -> tuple[list[Note], bool]:
        """Each note that was revised in place is followed by its archived version (with `where`, if it keeps that one too), if the
        question asks about the past (True)."""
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
                if all(old.rel != n.rel for n in notes) and (not where or fields_match(old.frontmatter.get("fields"), where)):
                    out.append(old)
            except (FileNotFoundError, InputError, OKFDocumentError):
                log.warning("the archived version of %s is missing: %s", note.rel, previous)
        return out, True


def _filed_in(pending: Sequence[tuple[Pending, Note]]) -> dict[str, str]:
    """The entries of `pending` already filed: their path -> the note's (`Wiki.ask`)."""
    return {n.rel: str(n.frontmatter["filed_in"]) for _, n in pending if n.frontmatter.get("filed_in")}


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
