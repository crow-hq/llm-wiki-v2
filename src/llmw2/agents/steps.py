# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The steps of the ingest and the ask flows, each a replaceable function with a fixed signature.

The flow itself (order of the steps, locking, writing) belongs to the core. Inside a step anything goes: one
model call, many, none, an external service. The core only checks that what a step returns fits what the next
one expects, and stops with `StepError` naming the step before writing anything, except for `relate`, which runs
once the note is written: a model failure there costs the links, not the note. Provisional until parallel ingest.

    from dataclasses import replace
    steps = replace(CROW, name="patents-v2", summarize=my_summarize, route=my_route)
    wiki = Wiki(cfg, steps=steps)

Parameters of a step go in a closure or a `functools.partial`.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextvars
import functools
import hashlib
import inspect
import json
import logging
import threading
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Literal, TypeVar

import yaml
from pydantic import BaseModel

from llmw2.agents import arcs, lexical, linking
from llmw2.agents import steps_classic as classic
from llmw2.agents import steps_crow as crow
from llmw2.agents.base import Decision
from llmw2.agents.data import Candidate, NoteDraft, Route, Source
from llmw2.agents.prompts import ANSWER_REASON, ANSWER_WEIGH, UPDATE, Prompts
from llmw2.agents.state import STATE_VERSION, source_state
from llmw2.agents.tokens import token_bound
from llmw2.bundle.tree import Folder, Note, slugify
from llmw2.config import PROVIDERS, WikiConfig
from llmw2.errors import PromptOverWindow, StepError
from llmw2.models.classifier import ChoiceAnswer, Classifier
from llmw2.models.llm import LLM, reply_tokens

__all__ = ["CLASSIC", "CROW", "StepContext", "StepError", "Steps", "decision_hash"]

T = TypeVar("T", bound=BaseModel)
R = TypeVar("R")

log = logging.getLogger(__name__)


# The prompts of the answer (`researcher/answer`, and the ones it is written as): the ones kept within the model's window.
ANSWER_PROMPTS = "researcher/answer"
WINDOW_MARGIN = 64  # tokens kept for the chat template around the messages (`token_bound` counts the text alone)

# The Length bullet of `shared/note_rules`, with its "- " and its newline: `{{length_rule}}` stands at the start of a line,
# with no newline after it, so an empty value leaves no bullet and no blank line.
LENGTH_RULE = (
    "- Length: the body is at most about {note_chars} characters. When the subject needs more, first write more "
    "compactly (tables, lists, no repetition), then drop marginal details; never drop a fact that changed or one "
    "marked as previously.\n"
)

# The slots of the preparation running in this context (`holding`): None outside one, where `StepContext.parallel` asks in turn.
_slots: contextvars.ContextVar[threading.Semaphore | None] = contextvars.ContextVar("llmw2_slots", default=None)


@contextmanager
def holding(slots: threading.Semaphore) -> Iterator[None]:
    """The block prepares one document and holds one of `slots` (the wiki's `concurrency`) while it runs, waiting for one if
    none is free; the steps it runs may borrow the free ones for calls of their own (`StepContext.parallel`)."""
    with slots:
        token = _slots.set(slots)
        try:
            yield
        finally:
            _slots.reset(token)


@dataclass
class StepContext:
    """What a step may use: the models, prompts and config of the operation, and its trace of decisions.

    There is no store access: a step reads the tree it is given. Model calls made through `llm` and `classifier`
    are counted in the usage of the operation like the core's own.
    """

    llm: LLM
    classifier: Classifier | None
    prompts: Prompts
    cfg: WikiConfig
    system_prompt: str = ""  # librarian/system for the ingest steps, researcher/system for the ask steps
    source: Source | None = None  # the source being ingested (None while asking)
    candidate: Candidate | None = None  # the note `summarize` wrote from it (None while asking and while summarizing)
    decisions: list[Decision] = field(default_factory=list)
    fixed: bool = False  # a rebuild: the folders are the ones there are, so no step opens one or asks the LLM where to file
    home: str | None = None  # the folder (its rel) the document was routed to: `match` looks at its notes first (None while asking)
    search: Callable[[str, int], list[Note]] | None = None  # while asking: the best k notes for a query, as `Wiki.search` finds them
    partial: bool = False  # while asking: a `search` ran while the index was being built, so a note it did not find may be there
    # the classifier's answers to the flat routing Choice of the document being filed, by request (state, instructions, options):
    # `cap_roots` and `keep_folders` take the one `route` got for the same request instead of asking it again
    flat_answers: dict[tuple[str, str, tuple[tuple[str, str], ...]], ChoiceAnswer] = field(default_factory=dict, repr=False)
    # the notes `relate` will be given if the document becomes a new note: CROW's `match` asks about them in its own request,
    # and `relate` takes those answers for the same state and question (None: each step asks its own)
    relate_ahead: crow.RelateAhead | None = field(default=None, repr=False)
    # the notes the document may change (`agents.arcs`): CROW's `match` asks about them in its own request (None: no question)
    update_ahead: arcs.UpdateAhead | None = field(default=None, repr=False)
    # the notes with a later document that share its rare values or its subject (`Librarian._changed_since`): asked once it is written
    newer: list[Note] = field(default_factory=list, repr=False)
    # while asking, on a model whose window is known (Ollama's `num_ctx`): the window in tokens. The prompt of the answer that
    # `token_bound` says does not fit in it is not sent: `PromptOverWindow`, and the researcher makes it shorter. None: no guard
    window: int | None = None
    # while asking: called by CROW's `select` (`steps_crow._found`) with the notes the search found and how many it reads
    # (`crow.k`), before they are reordered, so that the researcher may start the classifier's conflict question then, beside the reordering
    # (`Researcher._conflict_ahead`); None: no call
    found_hook: Callable[[list[Note], int], dict[str, float] | None] | None = field(default=None, repr=False)
    # what the hook returned, when not None: the probability that each note helps the answer, by path ({}: it could not be told); the
    # reordering takes it instead of asking
    helps: dict[str, float] | None = field(default=None, repr=False)
    # incremental BM25 index owned by `Wiki`, reused across calls to `steps_crow._closest`; None: build fresh per call
    lexical_index: lexical.Bm25Cache | None = field(default=None, repr=False)

    def ask_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        reply_chars: int | None = None,
        max_tokens: int | None = None,
        language_of: str | None = None,
        **values: object,
    ) -> T:
        """Render `prompt` with `values` and ask for a JSON reply.

        `reply_chars` is about how long the reply should be (default: a note, `effective_note_chars`); it sets the
        output cap, and a reply cut by it is asked once more, shorter. `max_tokens`: the output cap itself, in tokens,
        in place of the one `reply_chars` gives and free of its floor; give one of the two, not both. `language_of`: the
        text whose language the note is written in (see `_language_line`). These three are not prompt values: a prompt
        cannot have a variable with one of their names.
        """
        if reply_chars is not None and max_tokens is not None:
            raise ValueError("ask_json takes reply_chars or max_tokens, not both")
        system = self.prompts.render(self.system_prompt)
        cap = max_tokens if max_tokens is not None else reply_tokens(self.cfg.effective_note_chars if reply_chars is None else reply_chars)
        user = self.prompts.render(prompt, **self._values(values)) + self._language_line(prompt, language_of)
        return self.llm.json(system, user, schema, op=prompt, max_tokens=cap)

    def _language_line(self, prompt: str, text: str | None) -> str:
        """With `llm.note_language`, a last line naming the language of `text` when it is not English: a small writer
        ignores "write in the language of the source" but follows the name. Empty otherwise, so the prompt is unchanged."""
        if not (self.cfg.llm.note_language and text):
            return ""
        language = lexical.language_of(text)
        if language is None or language == "English":
            return ""
        what = {"librarian/summarize_part": "the notes", "researcher/answer": "the whole answer"}.get(
            prompt, "the title, summary, section headings and body"
        )
        return f"\n\nWrite {what} in {language}."

    def ask_text(
        self,
        prompt: str,
        *,
        reply_chars: int | None = None,
        keep_cut: bool = False,
        cut: list[str] | None = None,
        language_of: str | None = None,
        system_prompt: str | None = None,
        seed: int | None = None,
        **values: object,
    ) -> str:
        """Like `ask_json`, for a plain-text reply.

        `keep_cut`: a reply cut by the cap is returned as written, not asked again; `cut` collects it.
        `system_prompt`: the system message when it is not the step's own (whose rule is to answer in JSON). Not prompt values.
        `seed`: replaces the configured seed for this request, so that a repeat of the request differs.
        """
        system = self.prompts.render(system_prompt or self.system_prompt)
        answering = prompt.startswith(ANSWER_PROMPTS)
        cap = reply_tokens(self.cfg.effective_note_chars if reply_chars is None else reply_chars)
        user = self.prompts.render(prompt, **self._values(values)) + self._language_line(prompt, language_of)
        if answering and self.window is not None:
            tokens = token_bound(system) + token_bound(user)
            need = tokens + WINDOW_MARGIN
            if need > self.window:
                raise PromptOverWindow(need - self.window, need=need, window=self.window, chars=len(system) + len(user), tokens=tokens)
        extra: dict[str, Any] = {} if cut is None else {"cut": cut}
        if seed is not None:
            extra["seed"] = seed
        return self.llm.complete(system, user, op=prompt, max_tokens=cap, keep_cut=keep_cut, **extra)

    def parallel(self, ask: Callable[[int], R], n: int) -> list[R]:
        """`[ask(0), ..., ask(n - 1)]`, for calls that do not depend on each other (the parts of a long source).

        Inside a preparation (`holding`) the calls beside the one this thread makes each take a free slot of it, without waiting
        for one, and give it back when no call is left: the model calls in flight of all the documents being prepared stay within
        the wiki's `concurrency`. With no slot free, outside a preparation, or unless the writer is a hosted API at its own address
        (`Provider.parallel`, and `base_url` the provider's: a server behind its name may run one call at a time), the calls run
        here in turn, as one loop would. The writer is the one the configuration names (`cfg.llm`), not an `LLM` passed with
        `Wiki(llm=...)`.
        A call that fails stops the ones not started; the error of the first one (by index) that failed is raised once the
        calls already started end, the one a loop would have raised.
        """
        slots = _slots.get()
        preset = PROVIDERS[self.cfg.llm.provider]
        hosted = preset.parallel and self.cfg.llm.base_url == preset.base_url  # as `_share_the_router_key` in config: its own address
        if slots is None or n < 2 or not hosted:
            return [ask(k) for k in range(n)]
        results: list[Any] = [None] * n
        errors: dict[int, BaseException] = {}
        lock = threading.Lock()
        state = {"taken": 0, "idle": 0}  # calls started; threads with a borrowed slot not in a call (just started, or between two)

        def take(helper: bool = False) -> int | None:
            with lock:
                if helper:
                    state["idle"] -= 1
                if errors or state["taken"] == n:
                    return None
                state["taken"] += 1
                return state["taken"] - 1

        def helper() -> None:
            try:
                while (k := take(helper=True)) is not None:
                    try:
                        results[k] = ask(k)
                    except BaseException as e:  # raised below, the first by index
                        with lock:
                            errors[k] = e
                    with lock:
                        state["idle"] += 1
            finally:
                slots.release()

        def wanted() -> bool:  # calls not started beyond the one this thread takes next, with no idle thread for them
            with lock:
                return not errors and n - state["taken"] - 1 > state["idle"]

        with ThreadPoolExecutor(n - 1, thread_name_prefix="llmw2-part") as pool:
            while True:
                while wanted() and slots.acquire(blocking=False):
                    with lock:
                        state["idle"] += 1
                    try:
                        pool.submit(contextvars.copy_context().run, helper)  # usage spans and spending caps follow
                    except BaseException:  # no thread for it: the slot goes back
                        with lock:
                            state["idle"] -= 1
                        slots.release()
                        raise
                k = take()
                if k is None:
                    break
                try:
                    results[k] = ask(k)
                except BaseException as e:  # raised below, the first by index
                    with lock:
                        errors[k] = e
        if errors:
            raise errors[min(errors)]
        return results

    def _values(self, values: dict[str, object]) -> dict[str, object]:
        """The values of a prompt, with the note length and the length rule that `shared/note_rules` asks for."""
        chars = values.get("note_chars", self.cfg.effective_note_chars)  # the rule follows a note length the caller passes
        return {"note_chars": chars, "length_rule": LENGTH_RULE.format(note_chars=chars), **values}

    def decide(
        self,
        step: str,
        decider: Literal["llm", "classifier", "rule", "code"],
        choice: str,
        confidence: float | None = None,
        *,
        fallback: bool = False,
        scores: dict[str, float] | None = None,
    ) -> None:
        self.decisions.append(Decision(step, decider, choice, confidence, fallback, dict(scores or {})))
        extra = (f" {confidence:.2f}" if confidence is not None else "") + (" [fallback]" if fallback else "")
        log.info("decide %-15s %-10s %s%s", step, decider, choice, extra)

    def can_create(self, folder: Folder) -> bool:
        return folder.depth < self.cfg.max_depth

    def children(self, folder: Folder) -> list[Folder]:
        """Subfolders a step may enter: none below max_depth, and none closed to automatic filing."""
        return [f for f in folder.subfolders if f.routable] if folder.depth < self.cfg.max_depth else []

    def state(self, cand: Candidate) -> str:
        return cand.compact(self.cfg.classifier.state_chars)

    def route_state(self, cand: Candidate) -> str:
        """What routing reads: the candidate's own state, else one built from the source, else `state`."""
        if cand.state:
            return cand.state
        if self.source is not None:
            return source_state(self.source.title, self.source.text, self.cfg.classifier.state_chars)
        return self.state(cand)

    def need_classifier(self, step: str) -> Classifier:
        """The classifier, or a StepError for a CROW step run without one."""
        if self.classifier is None:
            raise StepError(step, "needs the classifier (mode crow)")
        return self.classifier


# -- the step signatures --------------------------------------------------------------

ExtractStep = Callable[[StepContext, bytes, str], str]
SummarizeStep = Callable[[StepContext, Source], Candidate]
RouteStep = Callable[[StepContext, Folder, Candidate], Route]
NameFolderStep = Callable[[StepContext, Folder, Candidate], tuple[str, str]]  # (name, description)
MatchStep = Callable[[StepContext, list[Note], Candidate], Note | None]
ConsolidateStep = Callable[[StepContext, Note, Candidate], bool]  # True = modify / merge
MergeStep = Callable[[StepContext, Note, Source], NoteDraft]
RelateStep = Callable[[StepContext, Note, list[Note]], list[Note]]
SelectStep = Callable[[StepContext, Folder, str], list[Note]]
AnswerStep = Callable[[StepContext, str, list[Note]], str]

STEP_NAMES = ("extract", "summarize", "route", "name_folder", "match", "consolidate", "merge", "relate", "select", "answer")


@dataclass(frozen=True)
class Steps:
    """A complete set of steps; every one defaults to the classic LLM implementation."""

    name: str = "custom"
    extract: ExtractStep = classic.extract
    summarize: SummarizeStep = classic.summarize
    route: RouteStep = classic.route
    name_folder: NameFolderStep = classic.name_folder
    match: MatchStep = classic.match
    consolidate: ConsolidateStep = classic.consolidate
    merge: MergeStep = classic.merge
    relate: RelateStep = classic.relate
    select: SelectStep = classic.select
    answer: AnswerStep = classic.answer

    @functools.cached_property  # the set is frozen and its source does not change while it runs
    def hash(self) -> str:
        """First 8 hex chars of a sha256 over the source of the ten functions, to tell sets apart in provenance.

        Best effort: a function whose source is unavailable counts by module and name. What a step calls (helpers,
        prompts, thresholds) and the values closed over or bound by `functools.partial` are NOT included.
        """
        parts = []
        for name in STEP_NAMES:
            fn = getattr(self, name)
            while isinstance(fn, functools.partial):  # hash the function it wraps, not the partial type
                fn = fn.func
            try:
                parts.append(inspect.getsource(fn))
            except (OSError, TypeError):
                parts.append(f"{getattr(fn, '__module__', '')}.{getattr(fn, '__qualname__', type(fn).__name__)}")
        return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:8]


CLASSIC = Steps(name="classic")
CROW = replace(
    CLASSIC, name="crow", route=crow.route, match=crow.match, consolidate=crow.consolidate, relate=crow.relate, select=crow.select
)


def decision_hash(steps: Steps, cfg: WikiConfig, prompts: Prompts) -> str:
    """First 8 hex chars of a sha256 over everything that decides where a note goes, to tell runs apart in provenance.

    The step code (`steps.hash`), the text of every prompt as `prompts` resolves it, the writing model, the classifier
    model (CROW only), temperature, seed, pinned providers, the CROW thresholds, `max_depth`, `max_links`, `mode`,
    `summarize`, the size of the state routing reads (`state_chars`, `STATE_VERSION`), how much one
    call reads and how long a note may be (`effective_read_chars`, `effective_note_chars`, and `note_length` unless fixed),
    `SUMMARY_VERSION`, and `relate_rare_values`, `answer_conflicts`, `strict_new_folders` and `answer_sources` when switched off,
    the template `answer_reasoning` reads when on, in CROW that of `answer_conflicts`
    when on, `answer_refute` when on with it, and the questions about update arcs with their threshold (`agents.arcs`),
    `link_scope` and `overflow_folder` when set. Keys, addresses, timeouts,
    `crow.joint_match_relate`, output caps (`crow.fallback_reply_tokens`), attempts, other sizes, concurrency and logs do not change the
    decisions: not in it.
    """
    decisive = {
        "steps": steps.hash,
        "prompts": prompts.fingerprint(),
        "model": cfg.llm.model,
        "classifier": cfg.classifier.model if cfg.mode == "crow" else None,
        "temperature": cfg.llm.temperature,
        "seed": cfg.llm.seed,
        "pin_provider": cfg.llm.pin_provider,
        # how many requests ask the questions decides nothing; an output cap neither, as for every call (see `models.llm`)
        "crow": cfg.crow.model_dump(exclude={"joint_match_relate", "fallback_reply_tokens"}),
        "fallback_menu_chars": crow.FALLBACK_MENU_CHARS,  # the menu limit is a constant outside the hashed step functions
        "match_top": crow.MATCH_TOP,  # so are the caps on the candidates of match and relate
        "relate_top": crow.RELATE_TOP,
        "rare_top": linking.RARE_TOP,
        "max_depth": cfg.max_depth,
        "max_links": cfg.max_links,
        "mode": cfg.mode,
        "summarize": cfg.summarize,
        "state_chars": cfg.classifier.state_chars,
        "state_version": STATE_VERSION,
        "read_chars": cfg.effective_read_chars,
        "note_chars": cfg.effective_note_chars,
        "summary_version": classic.SUMMARY_VERSION,
    }
    if cfg.note_length != "fixed":
        decisive["note_length"] = cfg.note_length  # only when set: the hash of a fixed length stays what it was
    if not cfg.relate_rare_values:
        decisive["relate_rare_values"] = False  # only when off: the hash of the default stays what it was
    if not cfg.answer_conflicts:
        decisive["answer_conflicts"] = False
    if not cfg.strict_new_folders:
        decisive["strict_new_folders"] = False
    if not cfg.answer_sources:
        decisive["answer_sources"] = False
    if cfg.short_source and cfg.mode == "crow" and cfg.summarize and steps.summarize is classic.summarize:
        decisive["short_source"] = cfg.short_source  # a source up to this size is its note, with no call
    if cfg.answer_reasoning:
        decisive["answer_reasoning"] = prompts.load(ANSWER_REASON)
    if cfg.mode == "crow" and cfg.answer_conflicts:
        decisive["answer_weigh"] = prompts.load(ANSWER_WEIGH)
        if cfg.answer_refute:
            decisive["answer_refute"] = True
    if cfg.mode == "crow":  # the update arcs CROW's match asks about: the questions, the threshold and the start of the document read
        decisive["updates"] = {"prompt": prompts.load(UPDATE), "tau": arcs.TAU, "source_chars": arcs.SOURCE_CHARS}
    if cfg.link_scope != "wiki":
        decisive["link_scope"] = cfg.link_scope
    if cfg.overflow_folder:
        decisive["overflow_folder"] = cfg.overflow_folder
    return hashlib.sha256(json.dumps(decisive, sort_keys=True).encode("utf-8")).hexdigest()[:8]


# -- output checks: StepError naming the step, before anything is written ---------------


def check_extract(text: object) -> str:
    if not isinstance(text, str):
        raise StepError("extract", f"must return a str, not {type(text).__name__}")
    return text


def _check_note_data(step: str, out: object, kind: type[Candidate] | type[NoteDraft]) -> None:
    if not isinstance(out, kind):
        raise StepError(step, f"must return a {kind.__name__}, not {type(out).__name__}")
    if not isinstance(out.title, str) or not out.title.strip():
        raise StepError(step, "the title is empty")
    if not isinstance(out.tags, list) or not all(isinstance(t, str) for t in out.tags):
        raise StepError(step, "tags must be a list of str")
    if not isinstance(out.fields, dict):
        raise StepError(step, "fields must be a dict")
    try:
        yaml.safe_dump(out.fields)
    except yaml.YAMLError as e:
        raise StepError(step, f"fields cannot be written to the note: {e}") from e


def check_summarize(cand: object) -> Candidate:
    _check_note_data("summarize", cand, Candidate)
    assert isinstance(cand, Candidate)
    if not isinstance(cand.state, str):
        raise StepError("summarize", "state must be a str")
    return cand


def check_merge(draft: object) -> NoteDraft:
    _check_note_data("merge", draft, NoteDraft)
    assert isinstance(draft, NoteDraft)
    return draft


def check_route(route: object, root: Folder, cfg: WikiConfig) -> Route:
    if not isinstance(route, Route):
        raise StepError("route", f"must return a Route, not {type(route).__name__}")
    known = {id(f) for f in root.walk()}
    if id(route.folder) not in known:
        raise StepError("route", "the folder is not in the wiki tree")
    if not isinstance(route.candidates, list) or any(id(f) not in known for f in route.candidates):
        raise StepError("route", "every candidate must be a folder of the wiki tree")
    create = route.create
    if not isinstance(create, list) or not all(
        isinstance(c, tuple) and len(c) == 2 and all(isinstance(x, str) for x in c) for c in create
    ):
        raise StepError("route", "create must be a list of (name, description) tuples of two str")
    if create and route.new:
        raise StepError("route", "new and create are alternatives: name the levels in create or let name_folder name one")
    if any(not slugify(name, max_len=40, fallback="") for name, _ in create):
        raise StepError("route", "a name in create is empty")
    if route.folder.depth + len(create) > cfg.max_depth:
        raise StepError("route", f"create goes beyond max_depth ({cfg.max_depth})")
    return route


def check_name_folder(out: object) -> tuple[str, str]:
    if not (isinstance(out, tuple) and len(out) == 2 and all(isinstance(x, str) for x in out)):
        raise StepError("name_folder", "must return a (name, description) tuple of two str")
    if not slugify(out[0], max_len=40, fallback=""):
        raise StepError("name_folder", "the name is empty")
    return out[0], out[1]


def check_match(match: object, pool: list[Note]) -> Note | None:
    if match is not None and not any(match is n for n in pool):
        raise StepError("match", "must return None or one of the notes it was given")
    return match  # type: ignore[return-value]


def check_consolidate(out: object) -> bool:
    if not isinstance(out, bool):
        raise StepError("consolidate", f"must return a bool, not {type(out).__name__}")
    return out


def check_relate(out: object, note: Note, others: list[Note]) -> list[Note]:
    if not isinstance(out, list):
        raise StepError("relate", f"must return a list of notes, not {type(out).__name__}")
    known = {id(n) for n in others}
    if any(n is note for n in out):
        raise StepError("relate", "a note cannot be related to itself")
    if any(id(n) not in known for n in out):
        raise StepError("relate", "must return only notes it was given")
    return out


def check_select(out: object, root: Folder | None, pending: Sequence[Note] = ()) -> list[Note]:
    """What a `select` step returned: notes of the wiki, or of `pending` (entries not filed yet, which the search may give, and the
    notes of the wiki read from their files). `root` None: the tree was not loaded, so only notes of `pending` can be returned."""
    if not isinstance(out, list):
        raise StepError("select", f"must return a list of notes, not {type(out).__name__}")
    known = ({id(n) for n in root.all_notes()} if root is not None else set()) | {id(n) for n in pending}
    if any(id(n) not in known for n in out):
        raise StepError("select", "must return only notes of the wiki")
    return out


def check_answer(out: object) -> str:
    if not isinstance(out, str):
        raise StepError("answer", f"must return a str, not {type(out).__name__}")
    return out
