# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The CROW steps: the typed classifier takes the decisions (CROW §5.1 ingest; retrieval reorders the search).

Routing is one Choice among every folder of the tree; the paper's per-level walk (a Choice per level, with a beam) only
decides where that Choice has no folder to name. Each step falls back to the LLM (the classic step) where the paper
prescribes an escape, or when the classifier fails. They need `ctx.classifier`: without one they raise `StepError`.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from llmw2.agents import arcs, lexical
from llmw2.agents import steps_classic as classic
from llmw2.agents.base import unique_objects
from llmw2.agents.data import Candidate, Route
from llmw2.agents.state import source_state
from llmw2.agents.steps_classic import CONSOLIDATE_SOURCE_MAX, HERE, MODIFY, NEW, NEW_NOTE, NONE, FallbackRoute
from llmw2.bundle.tree import Folder, Note, slugify
from llmw2.errors import ModelError, ReplyInvalid, StepError
from llmw2.models.classifier import MAX_OPTIONS, ChoiceAnswer
from llmw2.search import NoteSearch

if TYPE_CHECKING:
    from llmw2.agents.steps import StepContext

log = logging.getLogger(__name__)

SEARCH_K = 16  # notes the search offers to the retrieval Noul (the first stays in place, the other 15 are reordered)
PASSAGE_CHARS = 600  # the passage of a note's body that the retrieval Noul reads
PASSAGE_STEP = 300  # passages start every this many characters
MATCH_TOP = 24  # most notes `match` asks about: the folder's own first, then the ones closest to the document by BM25
RELATE_TOP = 24  # the same for `relate`; the notes that share rare values (linking.RARE_TOP) come on top of them
JOINT_OP = "match+relate"  # a request with the match questions (keys m*), the relate questions of the note to be (keys r*), and the
# questions about the notes the document may change (keys u* and v*)
FALLBACK_MENU_CHARS = 8000  # most characters of the folder menu the routing fallback shows the LLM
ROUTE_PROMPT = "classifier/route"  # the routing Choice; with `strict_new_folders` off, 0.3.0's text:
ROUTE_PROMPT_OPEN = "classifier/route_open"
ROUTE_DIRECT_PROMPT = "classifier/route_direct"  # the flat routing Choice over every folder
OPTION_CHARS = 8  # what an option adds to a request besides its name and text (JSON quotes, colon, comma)


@dataclass(frozen=True)
class _Path:
    folders: tuple[Folder, ...]
    probs: tuple[float, ...] = ()
    end: str = ""  # HERE or NEW once finished

    @property
    def score(self) -> float:
        """Geometric mean of the edge probabilities (1.0 when nothing had to be decided)."""
        if not self.probs:
            return 1.0
        return math.exp(sum(math.log(max(p, 1e-9)) for p in self.probs) / len(self.probs))


# -- ingest ---------------------------------------------------------------------------


def route(ctx: StepContext, root: Folder, cand: Candidate) -> Route:
    """Step 1: one Choice among every folder of the tree (full paths) and None of these; the note goes to the top folder.

    The per-level routing (`_route_by_levels`) decides when the tree has no folder, when the Choice ends in "None of
    these" and when the classifier fails. The Choice is asked once: `votes` apply to the per-level routing only.
    """
    ctx.need_classifier("route")
    try:
        flat = _flat_choice(ctx, root, cand)
    except ModelError as e:
        log.warning("classifier failed on the flat route, the per-level routing decides: %s", e)
        ctx.decide("route_direct", "classifier", "error", fallback=True)
        return _route_by_levels(ctx, root, cand)
    if flat is None:  # nothing laid out: the per-level routing may open the first folder
        return _route_by_levels(ctx, root, cand)
    if not flat.ranked:  # None of these on top, or no listed folder to name
        top = max(flat.answer.probabilities.items(), key=lambda kv: kv[1], default=(NONE, None))
        choice = NONE if flat.none else "error"
        ctx.decide("route_direct", "classifier", choice, top[1], fallback=not flat.none, scores=flat.answer.probabilities)
        return _route_by_levels(ctx, root, cand)
    (best, p), rest = flat.ranked[0], flat.ranked[1:]
    candidates = best.ancestors()
    if p < ctx.cfg.crow.tau_route and rest:  # unsure: the second folder's branch joins the pool the match step reads
        candidates += [f for f in rest[0][0].ancestors() if f not in candidates]
    ctx.decide("route", "classifier", best.label, p, scores=flat.answer.probabilities)
    return Route(best, False, candidates)


def cap_roots(ctx: StepContext, root: Folder, cand: Candidate, route: Route) -> Route:
    """A route that opens a top-level folder when the wiki has `cfg.max_top_folders` of them files the note in the likeliest one.

    Whatever step made the route (the per-level walk, its fallback, `name_folder` for a new folder, a custom step's
    `create`): the limit is the wiki's, not the step's. The folder is the top-level one the flat Choice gives most
    probability to, None of these left out (the same classifier, no LLM); the BM25 rank of the top-level folders
    against the note when the classifier fails or names no folder. A `create` that starts with a top-level folder
    there is already opens nothing.
    """
    if not (route.folder.is_root and (route.new or route.create)) or len(root.subfolders) < ctx.cfg.max_top_folders:
        return route
    if ctx.fixed and _all_closed(ctx, root):  # the notes are deleted already: one folder over the limit, and nothing is lost
        return route
    if route.create and any(f.name == slugify(route.create[0][0], max_len=40, fallback="") for f in root.subfolders):
        return route
    best, overflow = _likeliest_root(ctx, root, cand)
    ctx.decide("route", "code", f"{best.label} ({HERE})", fallback=True)
    return Route(best, False, [best], overflow=overflow)


def keep_folders(ctx: StepContext, root: Folder, cand: Candidate, route: Route) -> Route:
    """In a rebuild (`ctx.fixed`) a route that would open a folder files the note in the one it stands in.

    Whatever step made the route, as for `cap_roots`. At the root, which holds no notes, the likeliest top-level folder
    takes it; a tree with no open folder is left to the route, as there is nothing to file in.
    """
    if not (ctx.fixed and (route.new or route.create)):
        return route
    if not route.folder.is_root:
        return Route(route.folder, False, route.candidates)
    if _all_closed(ctx, root):
        return route
    best, overflow = _likeliest_root(ctx, root, cand)
    ctx.decide("route", "code", f"{best.label} ({HERE})", fallback=True)
    return Route(best, False, [best], overflow=overflow)


def _all_closed(ctx: StepContext, root: Folder) -> bool:
    return not any(f.routable for f in root.subfolders) and _declared_overflow(ctx, root) is None


def _declared_overflow(ctx: StepContext, root: Folder) -> Folder | None:
    """The folder `overflow_folder` names, when the wiki has it; a warning, and None, when it does not."""
    label = ctx.cfg.overflow_folder
    if not label:
        return None
    folder = root.find(label.strip().strip("/"))
    if folder is None or folder.is_root:
        log.warning("overflow_folder %s is not a folder of the wiki: the likeliest top-level folder takes the note", label)
        return None
    return folder


def _likeliest_root(ctx: StepContext, root: Folder, cand: Candidate) -> tuple[Folder, dict[str, float]]:
    """The top-level folder a note goes to when its route opened none, and the probabilities that chose it: None of these
    (`p_none`) and the folder (`p_root`, its likeliest folder's). Empty when BM25 chose.

    With `overflow_folder` set to a folder of the wiki, that folder, marked `declared`, and no classifier call. A top-level
    folder closed to automatic filing is never the likeliest: StepError when there is no other.
    """
    if (declared := _declared_overflow(ctx, root)) is not None:
        return declared, {"declared": 1.0}
    roots = [f for f in root.subfolders if f.routable]
    if not roots:
        raise StepError("route", "no top-level folder is open to automatic filing and no new one can be opened: set overflow_folder")
    try:
        flat = _flat_choice(ctx, root, cand)
    except ModelError as e:
        log.warning("classifier failed choosing among the top-level folders, BM25 decides: %s", e)
        flat = None
    if flat is not None:
        for option, p in sorted(flat.answer.probabilities.items(), key=lambda kv: kv[1], reverse=True):
            folder = root.find(option.strip("/")) if option != NONE else None
            if folder is not None and not folder.is_root:
                return folder.ancestors()[1], {"p_none": round(flat.answer.probabilities.get(NONE, 0.0), 3), "p_root": round(p, 3)}
    docs = {f.name: f"{f.name.replace('-', ' ')} {f.description}" for f in roots}
    return next(f for f in roots if f.name == lexical.rank(routing_state(ctx, cand), docs)[0]), {}


@dataclass(frozen=True)
class _Flat:
    answer: ChoiceAnswer
    ranked: list[tuple[Folder, float]]  # the folders by probability, best first; empty when None of these leads
    none: bool  # None of these is the top option


def _flat_choice(ctx: StepContext, root: Folder, cand: Candidate) -> _Flat | None:
    """The flat Choice shared by `route`, `audit_route` and `_likeliest_root`: every folder but the root, and None of these always
    offered.

    None for a tree without folders. Raises ModelError when the classifier fails. A level wider than one request is cut
    by `_fitting` (the folders BM25 ranks first against the note), and None of these stays after them. Asked once per document:
    a request the same byte for byte as one already answered for it (`ctx.flat_answers`) takes that answer.
    """
    folders = [f for f in root.walk() if not f.is_root and f.is_routable]  # a closed folder is no option
    if not folders:
        return None
    text = ctx.prompts.render_sections(ROUTE_DIRECT_PROMPT)
    placement = {NONE: text[NONE]}
    state = routing_state(ctx, cand)
    options = {f.label: f.description or f.name for f in folders}
    options = _fitting(ctx, root, state, text["instructions"], options, placement) | placement
    classifier = ctx.need_classifier("route")
    key = (state, text["instructions"], tuple(options.items()))
    answer = ctx.flat_answers.get(key)
    if answer is None:  # an error is not kept: asked again
        answer = ctx.flat_answers[key] = classifier.choice(state, text["instructions"], options, op="route")
    probs = sorted(((o, p) for o, p in answer.probabilities.items() if o in options), key=lambda kv: kv[1], reverse=True)
    none = bool(probs) and probs[0][0] == NONE
    ranked = [] if none else [(f, p) for o, p in probs if o != NONE and (f := root.find(o.strip("/"))) is not None]
    return _Flat(answer, ranked, none)


def _route_by_levels(ctx: StepContext, root: Folder, cand: Candidate) -> Route:
    """The paper's routing: a Choice per level (subfolders, Here, New subfolder, None of these) with a beam."""
    crow = ctx.cfg.crow
    state = routing_state(ctx, cand)
    try:
        finished, visited = _decide_paths(ctx, root, state)
    except ModelError as e:
        log.warning("classifier failed while routing, the LLM decides: %s", e)
        ctx.decide("route", "classifier", "error", fallback=True)
        return classic.route(ctx, root, cand)
    best = max(finished, key=lambda p: p.score, default=None)
    if best is None or best.score < crow.tau_path:
        if ctx.fixed and root.subfolders:  # a rebuild: the best path's folder, no LLM; the likeliest top-level one when there is none
            overflow = None
            if best and not best.folders[-1].is_root:
                folder = best.folders[-1]
            else:
                folder, overflow = _likeliest_root(ctx, root, cand)
            ctx.decide("route", "classifier", f"{folder.label} ({HERE})", best.score if best else None, fallback=True)
            return Route(folder, False, folder.ancestors(), overflow=overflow)
        return _route_fallback(ctx, root, visited, cand, best.score if best else None, best.folders[-1] if best else None)
    candidates = unique_objects(f for p in finished for f in p.folders)
    end = HERE if ctx.fixed and best.end == NEW and not best.folders[-1].is_root else best.end  # a rebuild opens no folder
    ctx.decide("route", "classifier", f"{best.folders[-1].label} ({end})", best.score)
    return Route(best.folders[-1], end == NEW, candidates)


def _decide_paths(ctx: StepContext, root: Folder, state: str) -> tuple[list[_Path], list[Folder]]:
    """The classifier's part of `route`: the finished paths (with the votes' second pass when it applies), the folders visited.

    Raises ModelError when the classifier fails.
    """
    crow = ctx.cfg.crow
    mark = len(ctx.decisions)
    asked: dict[str, list[ChoiceAnswer]] = {}  # the answers obtained per folder, kept across passes
    finished, visited = _beam(ctx, root, state, asked, force=False)
    best = max(finished, key=lambda p: p.score, default=None)
    # A path score near tau_path decides between the classifier and the LLM: average every level of it, once.
    if (
        crow.votes > 1
        and best
        and abs(best.score - crow.tau_path) < crow.vote_band
        and any(len(asked.get(f.label, ())) == 1 for f in best.folders)
    ):
        del ctx.decisions[mark:]  # the trace keeps the final pass only
        finished, visited = _beam(ctx, root, state, asked, force=True)
    return finished, visited


def audit_route(ctx: StepContext, root: Folder, cand: Candidate) -> tuple[Folder, float] | None:
    """The folder `route` would file `cand` in and the probability the flat Choice gives it, by the classifier alone.

    The same Choice as `route` (`_flat_choice`). None where `route` would not settle on a folder from it: a tree with
    no folder, "None of these" on top, a classifier error. Makes no LLM call and never routes by levels.
    """
    ctx.need_classifier("route")
    try:
        flat = _flat_choice(ctx, root, cand)
    except ModelError as e:
        log.warning("classifier failed while auditing a route: %s", e)
        return None
    if flat is None or not flat.ranked:
        return None
    best, p = flat.ranked[0]
    ctx.decide("route", "classifier", best.label, p, scores=flat.answer.probabilities)
    return best, p


def _beam(
    ctx: StepContext, root: Folder, state: str, asked: dict[str, list[ChoiceAnswer]], *, force: bool
) -> tuple[list[_Path], list[Folder]]:
    """Level by level; at most `beam` open paths survive each level (by path score)."""
    level, finished, visited = [_Path((root,))], [], [root]
    while level:
        expanded: list[_Path] = []
        for path in level:
            finished += _expand(ctx, path, state, expanded, visited, asked, force)
        level = sorted(expanded, key=lambda p: p.score, reverse=True)[: ctx.cfg.crow.beam]
    return finished, visited


def _averaged(answers: list[ChoiceAnswer]) -> ChoiceAnswer:
    """The mean of several answers to one question: per option the mean probability (0.0 where missing), and the mean confidence."""
    if len(answers) == 1:
        return answers[0]
    probabilities = {
        o: sum(a.probabilities.get(o, 0.0) for a in answers) / len(answers) for o in {o for a in answers for o in a.probabilities}
    }
    return ChoiceAnswer(
        max(probabilities, key=lambda o: probabilities[o]), probabilities, sum(a.confidence for a in answers) / len(answers)
    )


def _borderline(answer: ChoiceAnswer, options: dict[str, str], threshold: float, band: float) -> bool:
    """Whether a decision may flip with the classifier's noise: the confidence is near `threshold`, or the top two options are close."""
    top = sorted((answer.probabilities.get(o, 0.0) for o in options), reverse=True)[:2]
    return abs(answer.confidence - threshold) < band or top[0] - top[1] < band


def _vote(ctx: StepContext, answers: list[ChoiceAnswer], ask: Callable[[], ChoiceAnswer]) -> ChoiceAnswer:
    """Asks again until `votes` answers are in `answers`, then returns their average."""
    while len(answers) < ctx.cfg.crow.votes:
        answers.append(ask())
    return _averaged(answers)


def _expand(
    ctx: StepContext,
    path: _Path,
    state: str,
    expanded: list[_Path],
    visited: list[Folder],
    asked: dict[str, list[ChoiceAnswer]],
    force: bool,
) -> list[_Path]:
    """One Choice at the end of `path`; returns the paths it finishes, appends those that go deeper.

    With `votes` above 1 a borderline Choice (or any, when `force`) is asked `votes` times in all and the average decides.
    """
    crow = ctx.cfg.crow
    strict = ctx.cfg.strict_new_folders
    folder = path.folders[-1]
    text = ctx.prompts.render_sections(ROUTE_PROMPT if strict else ROUTE_PROMPT_OPEN, folder=folder.label)
    placement: dict[str, str] = {}
    if not (folder.is_root and ctx.can_create(folder)):  # the root holds no notes, unless no folder can be made
        placement[HERE] = text[HERE]
    if ctx.can_create(folder):
        placement[NEW] = text[NEW]
    if not folder.is_root:
        placement[NONE] = text[NONE]
    children = ctx.children(folder)
    subfolders = {f.name: f.description or f.name for f in children}
    options = _fitting(ctx, folder, state, text["instructions"], subfolders, placement) | placement
    if len(options) == 1:  # one way only (a new folder in an empty wiki, or Here at max_depth 0): nothing to decide
        return [_Path(path.folders, path.probs, next(iter(options)))]
    classifier = ctx.need_classifier("route")

    def ask() -> ChoiceAnswer:
        return classifier.choice(state, text["instructions"], options, op="route")

    answers = asked.setdefault(folder.label, [])  # a folder never gets more than `votes` calls in one routing
    if not answers:
        answers.append(ask())
    if crow.votes > 1 and (force or len(answers) > 1 or _borderline(answers[0], options, crow.tau_route, crow.vote_band)):
        answer = _vote(ctx, answers, ask)
    else:
        answer = answers[0]
    votes = f" ({len(answers)} votes)" if len(answers) > 1 else ""
    if strict:
        probs, confidence = _without_weak_new(answer, options, crow.tau_route)
    else:
        probs, confidence = {o: answer.probabilities.get(o, 0.0) for o in options}, answer.confidence
    ranked = sorted(probs, key=lambda o: probs[o], reverse=True)
    kept = ranked[:1] if confidence >= crow.tau_route else ranked[: crow.beam]
    ctx.decide("route_step", "classifier", f"{folder.label}: {' | '.join(kept)}{votes}", answer.confidence, scores=answer.probabilities)
    finished = []
    for option in kept:
        p = probs[option]
        if option in (HERE, NEW):
            finished.append(_Path(path.folders, (*path.probs, p), option))
        elif option != NONE and (sub := folder.subfolder(option)) is not None:
            expanded.append(_Path((*path.folders, sub), (*path.probs, p)))
            visited.append(sub)
    return finished


def _fitting(
    ctx: StepContext, folder: Folder, state: str, instructions: str, subfolders: dict[str, str], placement: dict[str, str]
) -> dict[str, str]:
    """The subfolders one routing Choice can hold: all of them when they fit (at most MAX_OPTIONS options with the
    placement ones, and the request within the classifier's `request_chars`); else the ones BM25 ranks first against
    the note, as many as fit. A level wider than one request is thus decided among its likeliest subfolders."""
    classifier = ctx.need_classifier("route")

    def chars(opts: dict[str, str]) -> int:
        return sum(len(k) + len(v) + OPTION_CHARS for k, v in opts.items())

    room = classifier.request_chars - len(state) - len(instructions) - chars(placement)
    if len(subfolders) + len(placement) <= MAX_OPTIONS and chars(subfolders) <= room:
        return subfolders
    kept: dict[str, str] = {}
    for name in lexical.rank(state, {k: f"{k.replace('-', ' ')} {v}" for k, v in subfolders.items()}):
        if len(kept) + len(placement) >= MAX_OPTIONS or (kept and chars(kept) + len(name) + len(subfolders[name]) + OPTION_CHARS > room):
            break
        kept[name] = subfolders[name]
    ctx.decide("route_cut", "code", f"{folder.label}: {len(kept)} of {len(subfolders)} subfolders, by BM25")
    return kept


def _without_weak_new(answer: ChoiceAnswer, options: dict[str, str], tau: float) -> tuple[dict[str, float], float]:
    """`strict_new_folders`: the probabilities that decide a level, and the confidence that picks one or `beam` options.

    "New subfolder" under `tau` cannot end a path: it is dropped and its probability goes to Here (at the root, which has
    no Here, the rest is renormalised); the confidence is then the larger of the answer's and the top probability left.
    NEW at or over `tau`, or NEW as the only option: the answer as it is. The trace keeps the answer's own scores.
    """
    probs = {o: answer.probabilities.get(o, 0.0) for o in options}
    if NEW not in probs or len(options) == 1 or probs[NEW] >= tau:
        return probs, answer.confidence
    weak = probs.pop(NEW)
    if HERE in probs:
        probs[HERE] += weak
    elif (total := sum(probs.values())) > 0:
        probs = {o: p / total for o, p in probs.items()}
    return probs, max(answer.confidence, max(probs.values(), default=0.0))


def _route_fallback(
    ctx: StepContext,
    root: Folder,
    visited: list[Folder],
    cand: Candidate,
    score: float | None,
    guess: Folder | None = None,
) -> Route:
    """§5.3: the LLM chooses among the folders the classifier explored, or opens a new one.

    A writer on Ollama whose reply fails (see `Librarian.local_writer`) does not stop the ingest: the note goes where the
    classifier's best path ends (`guess`), or into a new top-level folder when there is none.
    The reply's output cap is the one of a decision, or `crow.fallback_reply_tokens` when set."""
    cap = ctx.cfg.crow.fallback_reply_tokens
    try:
        out = ctx.ask_json(
            "librarian/route_fallback",
            FallbackRoute,
            folders=_fallback_menu(ctx, root, visited),
            note=routing_state(ctx, cand),
            reply_chars=classic.DECIDE_CHARS if cap is None else None,
            max_tokens=cap,
        )
    except ModelError as e:
        if ctx.cfg.llm.provider != "ollama" or not isinstance(e, ReplyInvalid):
            raise
        folder = guess or root
        new = folder.is_root and ctx.can_create(folder)
        log.warning("route_fallback failed (%s): the classifier's best path decides, %s", e, folder.label)
        ctx.decide("route", "code", f"{folder.label} ({NEW if new else HERE})", score, fallback=True)
        return Route(folder, new, folder.ancestors())
    folder, unmade = _deepest(ctx, root, out.folder)
    # A path not made yet ("/finance/pricing" with no pricing) asks for a new subfolder of the deepest one that is.
    new = (out.action == "create" or unmade or folder.is_root) and ctx.can_create(folder)  # the root holds no notes
    ctx.decide("route", "llm", f"{folder.label} ({NEW if new else HERE})", score, fallback=True)
    return Route(folder, new, folder.ancestors())


def _fallback_menu(ctx: StepContext, root: Folder, visited: list[Folder]) -> str:
    """The folders the fallback shows the LLM: the visited ones; with `fallback_menu` tree the rest, up to the size limit."""

    def line(f: Folder) -> str:
        return f"- {f.label}: {f.description or '(no description)'}"

    lines = [line(f) for f in visited]
    crow = ctx.cfg.crow
    if crow.fallback_menu == "tree":
        seen = {f.label for f in visited}
        size = len("\n".join(lines))
        for f in root.walk():
            if f.label in seen or f.is_root or not f.is_routable:
                continue
            seen.add(f.label)
            if size + 1 + len(line(f)) <= FALLBACK_MENU_CHARS:  # the visited are never omitted, the others only while they fit
                lines.append(line(f))
                size += 1 + len(line(f))
    return "\n".join(lines)


def _deepest(ctx: StepContext, root: Folder, path: str) -> tuple[Folder, bool]:
    """The deepest folder of `path` that exists, explored or not, and whether `path` goes on below it."""
    folder = root
    for name in (n for n in path.strip().strip("/").split("/") if n):
        sub = next((f for f in ctx.children(folder) if f.name == name), None)
        if sub is None:
            return folder, True
        folder = sub
    return folder, False


def _closest(
    ctx: StepContext,
    notes: list[Note],
    text: str,
    top: int,
    home: str | None,
    step: str,
    given: dict[str, float] | None = None,
    *,
    quiet: bool = False,
) -> list[Note]:
    """At most `top` of `notes`, chosen by code: first the notes with a probability in `given`, the highest first; then
    the notes of the folder `home`, then the others, each group in the order BM25 over a note's text ranks it against
    `text`. The notes kept stay in their order. All of them when they fit: the request is then what it always was.
    A cut is the decision `<step>_cut` (none when `quiet`: a cut made ahead, which the step makes again)."""
    if len(notes) <= top:
        return notes
    given = given or {}
    first = [n.rel for n in sorted((n for n in notes if n.rel in given), key=lambda n: -given[n.rel])]
    rest = [n for n in notes if n.rel not in given]
    order = first[:top]
    if len(order) < top and rest:
        docs = {n.rel: n.full_text() for n in rest}
        ranked = ctx.lexical_index.rank(text, docs, prune=False) if ctx.lexical_index is not None else lexical.rank(text, docs)
        by_rel = {n.rel: n for n in rest}
        own = [r for r in ranked if home is not None and (folder := by_rel[r].folder) is not None and folder.rel == home]
        taken = set(own)
        order += (own + [r for r in ranked if r not in taken])[: top - len(order)]
    kept = set(order)
    if not quiet:
        how = "by match probability, then BM25" if first else "by BM25"
        ctx.decide(f"{step}_cut", "code", f"{len(kept)} of {len(notes)} notes, {how}")
    return [n for n in notes if n.rel in kept]


@dataclass
class RelateAhead:
    """The relate questions `match` asks in its own request (one request, op `JOINT_OP`), for the note the document becomes
    if nothing is merged: the librarian sets `notes` and `home` before `match`; `match` fills `state` and `answers`."""

    notes: list[Note]  # the notes `relate` will be given for that note, but those found by rare values
    home: str | None  # the folder that note goes in (None: a folder opened for it, with no note yet)
    rare: list[Note] = field(default_factory=list)  # the notes found by rare values, as they will be once the note is written
    state: str = ""  # what the questions were asked against
    answers: dict[tuple[str, str], float] = field(default_factory=dict)  # (note rel, question) -> probability


def match(ctx: StepContext, pool: list[Note], cand: Candidate) -> Note | None:
    """Step 2: one batched Noul per note; the best one above tau_ing is the candidate. A pool over `MATCH_TOP` notes is cut first.
    With `ctx.relate_ahead`, the same request also asks the relate questions of the note the document would become (keys `m*`
    for match, `r*` for relate): for a new note `relate` reads the same state, so it takes those answers instead of asking again.
    With `ctx.update_ahead`, it also asks whether the document changes each note there and how (keys `u*` and `v*`, `agents.arcs`),
    in a request of their own when there is no note to match."""
    classifier = ctx.need_classifier("match")
    updates = ctx.update_ahead
    if not pool and updates is None:
        return None
    state = ctx.state(cand)
    pool = _closest(ctx, pool, state, MATCH_TOP, ctx.home, "match")
    ahead = ctx.relate_ahead
    asked = _relate_questions(ctx, ahead, state, pool) if ahead is not None and pool else {}
    changes, how = arcs.questions(ctx.prompts, updates) if updates is not None else ({}, {})
    mark = "m" if asked or changes else "n"
    render = ctx.prompts.render
    questions = {f"{mark}{i}": render("classifier/note_relevance", title=n.title, summary=n.summary) for i, n in enumerate(pool)}
    joint = {f"r{j}": question for j, question in enumerate(asked.values())}
    try:
        if changes:
            probs, picked = classifier.nouls_and_choices(state, {**questions, **joint, **changes}, how, op=JOINT_OP)
        else:
            probs, picked = classifier.nouls(state, {**questions, **joint}, op=JOINT_OP if joint else "match"), {}
    except ModelError as e:
        log.warning("classifier failed on note relevance, the LLM decides: %s", e)
        ctx.decide("match", "classifier", "error", fallback=True)
        return classic.match(ctx, pool, cand) if pool else None
    if ahead is not None and joint:
        ahead.state = state
        ahead.answers = {key: probs[f"r{j}"] for j, key in enumerate(asked)}
    if updates is not None and changes:
        arcs.answered(ctx, updates, probs, picked)
    if not pool:
        return None
    p, best = max(((probs[f"{mark}{i}"], n) for i, n in enumerate(pool)), key=lambda x: x[0])
    found = best if p > ctx.cfg.crow.tau_ing else None
    scores = {n.rel: probs[f"{mark}{i}"] for i, n in enumerate(pool)}
    ctx.decide("match", "classifier", found.rel if found else "none", p, scores=scores)
    return found


def _relate_questions(ctx: StepContext, ahead: RelateAhead, state: str, pool: list[Note]) -> dict[tuple[str, str], str]:
    """The relate questions of `ahead.notes`, by (note rel, question), cut to `RELATE_TOP` as `relate` cuts them (the notes of
    `pool` first: all of them have a match probability, and they fit, MATCH_TOP <= RELATE_TOP; then BM25 against `state`),
    and of `ahead.rare`, all of them."""
    notes = ahead.notes
    if len(notes) > RELATE_TOP:
        notes = _closest(ctx, notes, state, RELATE_TOP, ahead.home, "relate", {n.rel: 1.0 for n in pool}, quiet=True)
    out: dict[tuple[str, str], str] = {}
    for n in [*notes, *ahead.rare]:
        question = ctx.prompts.render("classifier/relate", title=n.title, summary=n.summary)
        out[(n.rel, question)] = question
    return out


def consolidate_state(ctx: StepContext, cand: Candidate) -> str:
    """What the consolidation reads of the incoming document: the source state for a source up to twice `note_chars`
    (deterministic, and the decision is stable), the candidate's compact form for a longer one (a state of excerpts misses
    what the note holds)."""
    source = ctx.source
    if source is not None and len(source.text) <= CONSOLIDATE_SOURCE_MAX * ctx.cfg.effective_note_chars:
        return ctx.route_state(cand)
    return ctx.state(cand)


def routing_state(ctx: StepContext, cand: Candidate) -> str:
    """What routing reads: the source state; for a source longer than twice `note_chars` the same without the native
    summary (sections and openings only: a misleading summary weighs less). A state the summarize step set itself is kept."""
    source = ctx.source
    if source is not None and len(source.text) > CONSOLIDATE_SOURCE_MAX * ctx.cfg.effective_note_chars:
        chars = ctx.cfg.classifier.state_chars
        if not cand.state or cand.state == source_state(source.title, source.text, chars):
            return source_state(source.title, source.text, chars, native=False)
        return cand.state
    return ctx.route_state(cand)


def consolidate(ctx: StepContext, note: Note, cand: Candidate) -> bool:
    """Step 3: Choice between modifying the note and writing a new one; unsure → new note."""
    classifier = ctx.need_classifier("consolidate")
    room = max(classifier.request_chars // 2, 1)
    state = f"{consolidate_state(ctx, cand)}\n\n--- Existing note ---\n{note.full_text()[:room]}"
    text = ctx.prompts.render_sections("classifier/consolidate")
    try:
        answer = classifier.choice(state, text["instructions"], {MODIFY: text[MODIFY], NEW_NOTE: text[NEW_NOTE]}, op="consolidate")
    except ModelError as e:
        log.warning("classifier failed on consolidation, the LLM decides: %s", e)
        ctx.decide("consolidate", "classifier", "error", fallback=True)
        return classic.consolidate(ctx, note, cand)
    merged = answer.choice == MODIFY and answer.confidence >= ctx.cfg.crow.tau_cons
    ctx.decide("consolidate", "classifier", "modify" if merged else "new", answer.confidence, scores=answer.probabilities)
    return merged


def relate(ctx: StepContext, note: Note, others: list[Note]) -> list[Note]:
    """Correlation (an extension of the paper): one Noul per candidate, above tau_link. Over `RELATE_TOP` candidates the
    ones the code ranks first are asked about: those `match` gave a probability for this document (the highest first), then
    the others by BM25; the notes that share rare values (their own group, already capped) all are asked."""
    classifier = ctx.need_classifier("relate")
    rare = {rel for d in ctx.decisions if d.step == "relate_candidates" for rel in d.scores}
    common = [n for n in others if n.rel not in rare]
    if len(common) > RELATE_TOP:
        home = note.folder.rel if note.folder is not None else None
        matched = {rel: p for d in ctx.decisions if d.step == "match" for rel, p in d.scores.items()}  # none after a merge or a rebuild
        common = _closest(ctx, common, note.compact(ctx.cfg.classifier.state_chars), RELATE_TOP, home, "relate", matched)
        others = [*common, *(n for n in others if n.rel in rare)]
    questions = {f"n{i}": ctx.prompts.render("classifier/relate", title=n.title, summary=n.summary) for i, n in enumerate(others)}
    state = note.compact(ctx.cfg.classifier.state_chars)
    ahead = ctx.relate_ahead
    probs: dict[str, float] = {}
    if ahead is not None and ahead.state == state:  # asked with match: same state, same question, same answer
        probs = {k: ahead.answers[key] for k, n in zip(questions, others, strict=True) if (key := (n.rel, questions[k])) in ahead.answers}
    rest = {k: q for k, q in questions.items() if k not in probs}  # any note the request of match did not cover
    try:
        if rest:
            probs.update(classifier.nouls(state, rest, op="relate"))
    except ModelError as e:
        log.warning("classifier failed on relatedness, the LLM decides: %s", e)
        ctx.decide("relate", "classifier", "error", fallback=True)
        return classic.relate(ctx, note, others)
    scored = sorted(((probs[f"n{i}"], n) for i, n in enumerate(others)), key=lambda x: x[0], reverse=True)
    related = [n for p, n in scored if p > ctx.cfg.crow.tau_link][: ctx.cfg.max_links]
    scores = {n.rel: p for p, n in scored}
    ctx.decide("relate", "classifier", ", ".join(n.rel for n in related) or "none", scores=scores)
    return related


# -- ask ------------------------------------------------------------------------------


def select(ctx: StepContext, root: Folder, question: str) -> list[Note]:
    """Retrieval: the notes `Wiki.search` finds (BM25, and the embedder if there is one), the first kept in place and the
    others reordered by one batched Noul each (`crow.rerank`), the first `crow.k` read by the answer."""
    crow = ctx.cfg.crow
    if crow.rerank:
        ctx.need_classifier("select")
    found = _found(ctx, root, question)
    if not found and ctx.partial:
        # while the index is being built a note the search did not find may be there, and a walk of the folders would load the whole
        # tree (on a large wiki, the notes the build is reading) to answer what a search answers whole once the index is built
        ctx.decide("select", "code", "the search found no note while its index is being built: no navigation", fallback=True)
        return []
    if not found:  # the search matched nothing (no embedder, and no word in common): the LLM walks the folders, as in classic
        ctx.decide("select", "llm", "the search found no note: the LLM navigates the folders", fallback=True)
        return classic.select(ctx, root, question)[: crow.k]
    if crow.rerank and len(found) > 1:
        found = found[:1] + _reordered(ctx, found[1:], question)
    return found[: crow.k]


def _found(ctx: StepContext, root: Folder, question: str) -> list[Note]:
    """The notes the search finds for `select`. With `ctx.found_hook` they are given to it, with how many the answer reads, before
    `select` reorders them: the conflict question goes out then, beside the reordering (no wait), or in one request with it, whose
    probabilities are left in `StepContext.helps` for the reordering."""
    if ctx.search is not None:
        found = ctx.search(question, SEARCH_K)
    else:
        notes = root.all_notes()  # a context built without the wiki's search: BM25 alone
        found = NoteSearch(None).search(notes, notes, question, SEARCH_K)
    ctx.helps = ctx.found_hook(found, ctx.cfg.crow.k) if ctx.found_hook is not None and len(found) > 1 else None
    return found


def _reordered(ctx: StepContext, notes: list[Note], question: str) -> list[Note]:
    """`notes` by the probability that each helps answer the question, one classifier call; their order when it fails. None is
    made when the probabilities were asked already (`StepContext.helps`)."""
    if ctx.helps is None:
        classifier = ctx.need_classifier("select")
        questions = {
            f"n{i}": ctx.prompts.render("classifier/retrieval_note", title=n.title, summary=n.summary, passage=passage(n, question))
            for i, n in enumerate(notes)
        }
        try:
            probs = classifier.nouls(question, questions, op="retrieve_note")
        except ModelError as e:
            log.warning("classifier failed on retrieval, the order of the search is kept: %s", e)
            ctx.decide("retrieve_note", "classifier", "error", fallback=True)
            return notes
        helps = [probs[f"n{i}"] for i in range(len(notes))]
    elif ctx.helps:
        helps = [ctx.helps[n.rel] for n in notes]
    else:  # the request that was to tell failed
        ctx.decide("retrieve_note", "classifier", "error", fallback=True)
        return notes
    ranked = sorted(zip(helps, notes, strict=True), key=lambda x: x[0], reverse=True)
    ctx.decide("retrieve_note", "classifier", ", ".join(n.rel for _, n in ranked), scores={n.rel: p for p, n in ranked})
    return [n for _, n in ranked]


def passage(note: Note, question: str) -> str:
    """The `PASSAGE_CHARS` of the note's body (without See also) that match the question best by BM25; windows start every
    `PASSAGE_STEP` characters, spaces normalised."""
    body = " ".join(note.main_body().split())
    starts = list(range(0, max(len(body) - PASSAGE_CHARS, 0) + 1, PASSAGE_STEP))
    if starts[-1] + PASSAGE_CHARS < len(body):  # the last window ends where the body ends
        starts.append(len(body) - PASSAGE_CHARS)
    windows = {str(i): body[i : i + PASSAGE_CHARS] for i in starts}
    return windows[lexical.rank(question, windows)[0]]
