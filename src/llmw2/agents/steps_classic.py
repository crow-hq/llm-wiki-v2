# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The classic steps: every decision of an ingest and of a question is taken by the LLM.

Public, so a custom step can reuse them: `replace(CLASSIC, summarize=lambda ctx, s: my_cleanup(classic.summarize(ctx, s)))`.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import difflib
import json
import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator

from llmw2.agents import lexical, note_checks
from llmw2.agents.base import clean_tags, list_folders, list_notes
from llmw2.agents.data import Candidate, NoteDraft, Route, Source
from llmw2.agents.state import source_state, split_blocks
from llmw2.bundle.files import extract_text
from llmw2.bundle.tree import Folder, Note, earlier, note_sources, source_day
from llmw2.config import PROMPT_ROOM
from llmw2.errors import InputError, ModelError, ReplyInvalid

if TYPE_CHECKING:
    from llmw2.agents.steps import StepContext

log = logging.getLogger(__name__)

# Bump when `split_blocks` or the map-reduce of `summarize` changes: it is part of the decision hash.
SUMMARY_VERSION = 7
MIN_PART = 500  # the least a part's notes may take, in characters, for a long source to be summarized at all
PART_REPLY_FACTOR = 1.3  # a part's reply may take this many times the characters kept of it (`cap`)
CONSOLIDATE_SOURCE_MAX = 2  # a source longer than this many times `effective_note_chars` is long: read as a state, merged from the text
DECIDE_CHARS = 2_000  # about how long a decision is: a short JSON with a reasoning line (it sets the output cap)
_SENTENCE_END = re.compile(r"\n|[.!?](?=\s)")
LOST_MAX = 0.1  # a merge may drop at most this share of the existing note's values before it is asked again
LOST_LISTED = 80  # most lost values named in that second request
MERGE_LOST_NOTE = (
    "\n\nThe previous version of the merged note dropped these values of the existing note; keep each of them, "
    'stating the newer value next to it ("previously …") where the incoming text replaces it:\n'
)
MERGE_UNCHANGED_NOTE = (
    "\n\nThe previous reply returned the note unchanged, but the source has these values the note lacks; "
    'update the note with each of them, stating the value it replaces ("previously …") where it replaces one:\n'
)
# after the incoming text of a merge, when it is older than every source of the note (`late_note`), and at the end of the two requests
# above: without it, what arrives last is taken for what holds
MERGE_LATE_NOTE = (
    "\n\nThe text above is of {day}, older than these sources of the existing note: {later}. Only where it conflicts with what the "
    "note says from them, keep the note's fact as current and state this one as past, with its day. The other facts of this text, and "
    "its updates to the rest of the note, are current.\n"
)
LATE_LISTED = 3  # most of those sources named, the latest
LATE_TITLE = 120  # most characters of the title of each
SOFT_CAP = 1.2 # a note body longer than the length asked for, times this, is logged, not cut

# Routing options of the paper (§5.1 step 1) and consolidation options (step 3).
HERE, NEW, NONE = "Here", "New subfolder", "None of these"
MODIFY, NEW_NOTE = "Modify", "New note"


def _lower(value: Any) -> Any:
    return value.strip().lower() if isinstance(value, str) else value


Lower = BeforeValidator(_lower)
NoneIsEmpty = BeforeValidator(lambda value: [] if value is None else value)  # `null` for "nothing" is a fair reply


# -- LLM reply schemas ----------------------------------------------------------


class RouteStep(BaseModel):
    reasoning: str = ""
    action: Annotated[Literal["here", "descend", "new"], Lower]
    subfolder: str | None = None


class FallbackRoute(BaseModel):
    reasoning: str = ""
    action: Annotated[Literal["select", "create"], Lower]
    folder: str


class FolderName(BaseModel):
    name: str
    description: str


class Match(BaseModel):
    reasoning: str = ""
    match: str | None = None


class Consolidation(BaseModel):
    reasoning: str = ""
    decision: Annotated[Literal["modify", "new"], Lower]


class Related(BaseModel):
    reasoning: str = ""
    related: Annotated[list[str], NoneIsEmpty] = []


class Navigation(BaseModel):
    reasoning: str = ""
    open: list[str] = []
    select: list[str] = []
    done: bool = False


# -- ingest ---------------------------------------------------------------------------


def extract(ctx: StepContext, data: bytes, filename: str) -> str:
    """The text of a .txt, .md or .pdf file."""
    return extract_text(data, filename)


def summarize(ctx: StepContext, source: Source) -> Candidate:
    """CROW step 0: title, one-line summary, tags and body of the candidate note."""
    if not ctx.cfg.summarize:
        return _verbatim(source, ctx.cfg.classifier.state_chars)
    room = ctx.cfg.effective_read_chars - PROMPT_ROOM
    # a source the note copies (`llm.note_copy_words`, `llm.note_copy_parts`) is never split: no call on its parts
    llm = ctx.cfg.llm
    copied = llm.note_steps and (len(source.text.split()) < llm.note_copy_words or (llm.note_copy_parts and len(source.text) > room))
    if len(source.text) <= room or copied:
        draft = None
        if ctx.cfg.llm.note_steps:
            body_cap = max(ctx.cfg.effective_note_chars, len(source.text))
            draft = _in_two_calls(
                ctx, "librarian/summarize_body", {"source_text": note_checks.without_frontmatter(source.text)}, source, body_cap, exact=True
            )
        draft = draft or ctx.ask_json(
            "librarian/summarize",
            NoteDraft,
            source_title=source.label,
            source_resource=source.resource or "(none)",
            source_text=source.text,
            length_rule="",  # one call reads the whole source: no length rule (the output cap only stops runaways)
            language_of=source.text,
            # A summary has no reason to be longer than its source; capping at the note length would truncate long replies.
            reply_chars=max(ctx.cfg.effective_note_chars, len(source.text)),
        )
    else:
        draft = _summarize_in_parts(ctx, source, room)
    draft = _unquoted(ctx, draft, source.text)
    state = source_state(source.title, source.text, ctx.cfg.classifier.state_chars)
    cand = Candidate(draft.title.strip(), draft.summary.strip(), clean_tags(draft.tags), draft.body.strip(), state=state)
    _warn_if_long("summarize", cand.title, cand.body, ctx.cfg.target_note_chars(len(source.text)))
    return cand


class NoteMeta(BaseModel):
    title: str
    summary: str
    tags: list[str] = []


META_CHARS = 3_000  # how much of the body the metadata call reads
_FENCE = re.compile(r"\A\s*```[\w-]*[ \t]*\n(.*?)\n?```\s*\Z", re.DOTALL)
_TITLE_LINE = re.compile(r"\A\s*# [^\n]*\n")
_TOP_HEADING = re.compile(r"^# ", re.MULTILINE)


def _plain_body(reply: str) -> str:
    """A body reply without the tags of the prompt or the code fence a small model wraps it in, and without a lone top-level
    title heading."""
    text = note_checks.wrapper_free(reply)
    if (title := _TITLE_LINE.match(text)) and not _TOP_HEADING.search(text[title.end() :]):
        text = text[title.end() :].strip()
    return text


def _unwrapped(reply: str) -> str:
    """A body reply that is a JSON object anyway: its "note", "body" or "content" string; "" when it has none (the caller
    then makes the single JSON call). Any other reply as it is."""
    text = _plain_body(reply)
    if not text.startswith("{"):
        return reply
    try:
        data = json.loads(text)
    except ValueError:
        return reply
    if not isinstance(data, dict):
        return reply
    return next((data[k] for k in ("note", "body", "content") if isinstance(data.get(k), str)), "")


def _in_two_calls(
    ctx: StepContext,
    prompt: str,
    values: dict[str, Any],
    source: Source,
    reply_chars: int | None,
    *,
    exact: bool = False,
) -> NoteDraft | None:
    """`llm.note_steps`: the body as a plain-text reply, then title, summary and tags from its start. A small writer
    does each of the two better than both in one JSON reply. None when the body is empty or the metadata reply is
    invalid: the caller then makes the single JSON call.

    The body is written with the source's URLs, paths and identifiers listed when `exact`, and checked: a body in another
    language, or with such a string the source does not have, is asked for once more (the only retry of the note), and is the
    source text if it fails again. The title is written with the document's heading and names, and checked (see `note_checks`)."""
    language = lexical.language_of(source.text) or "the language of the document"
    listed = note_checks.items_rule(note_checks.exact_items(source.text, note_checks.ITEMS_MAX)) if exact else ""
    copy = len(source.text.split()) < ctx.cfg.llm.note_copy_words
    copy = copy or (ctx.cfg.llm.note_copy_parts and len(source.text) > ctx.cfg.effective_read_chars - PROMPT_ROOM)
    kept = note_checks.without_frontmatter(source.text)  # a Markdown file's YAML front matter is no part of its note
    body = kept if copy else ""

    def write(seed: int | None = None) -> str:
        # The librarian's system message asks for a JSON object, which a small model then answers with: this call has its own
        reply = ctx.ask_text(
            prompt, reply_chars=reply_chars, system_prompt="librarian/system_text", language=language, seed=seed, items=listed, **values
        )
        plain = note_checks.without_stray_tags(_plain_body(_unwrapped(reply)), source.text)
        text = note_checks.restored(note_checks.without_repeated_sections(plain, source.text), source.text)
        return text

    def problem(text: str) -> str:
        wanted, written = lexical.language_of(source.text), lexical.language_of(text)
        if wanted and written and wanted != written:  # a small writer now and then answers in another language
            return f"the body is in {written}, the source in {wanted}"
        if wrong := note_checks.altered(text, source.text):
            return f"the body has strings the source does not: {wrong[:3]}"
        if wrong := note_checks.misquoted(text, source.text):
            return f"the body quotes words the source does not have: {[q[:60] for q in wrong[:2]]}"
        if wrong := note_checks.misattributed(text, source.text):
            return f"the body gives a quotation to someone else than the source does: {[q[:60] for q in wrong[:2]]}"
        return ""

    if not body:
        body = write()
    if not body:
        return None
    if body != kept and (why := problem(body)):
        log.warning("summarize: %s: asking for it once more", why)
        ctx.decide("note_retry", "code", why)  # counted by whoever reads the trace (`IngestResult.decisions`)
        again = write((ctx.cfg.llm.seed or 0) + 1)
        # Wrong twice: the source as it is, in its own language, beats a note the reader cannot trust
        fixed = bool(again) and not problem(again)
        body = again if fixed else kept
        log.debug("summarize: retry %s", "fixed the body" if fixed else "kept the source text")
        if not fixed:
            ctx.decide("note_source", "code", "the body is the source text", fallback=True)
    def ask_meta(named: str) -> NoteMeta:
        return ctx.ask_json(
            "librarian/summarize_meta",
            NoteMeta,
            language=language,
            source_title=named,
            hints=note_checks.title_hints(note_checks.distinctive(source.text)),
            note_text=note_checks.without_file_name_line(body)[:META_CHARS],
        )

    try:
        meta = ask_meta(note_checks.heading_of(kept) or source.file_name or source.title or "(none)")
        title = note_checks.checked_title(meta.title, source.text, source.file_name, source.title)
        if note_checks.copies_name(title, source.file_name or source.title):  # the name it was shown: once more without it
            log.debug("summarize: title %r is the source's name: asking once more without it", title)
            meta = ask_meta("(none)")
            title = note_checks.checked_title(meta.title, source.text, source.file_name, source.title)
    except ReplyInvalid as e:
        log.warning("summarize: the metadata reply is invalid (%s): one JSON call writes the note", e)
        return None
    if title != " ".join(meta.title.split()):
        log.debug("summarize: title %r replaced by %r", meta.title, title)
    summary = meta.summary
    wanted, written = lexical.language_of(source.text), note_checks.short_language(summary)
    if wanted and written and wanted != written:
        log.debug("summarize: summary in %s, the source in %s: its first sentence from the body instead", written, wanted)
        summary = note_checks.first_sentence(body) or summary
    return NoteDraft(title=title, summary=summary, tags=meta.tags, body=body)


def _summarize_in_parts(ctx: StepContext, source: Source, room: int) -> NoteDraft:
    """A source longer than one call: notes on each block (map), then one call writes the note from them (reduce).

    The blocks do not depend on each other: their calls are made at once as far as the wiki's `concurrency` and the writer's
    server allow (`StepContext.parallel`), and the notes come to the reduce in the order of the blocks. A failed part fails the step and
    the calls already made are lost.
    """
    cfg = ctx.cfg
    blocks = split_blocks(source.text, room)
    n = len(blocks)
    if room // n < MIN_PART:
        raise InputError(
            f"the source is too long to summarize with read_chars {cfg.effective_read_chars}: "
            f"it takes {n} parts and the notes of all of them must fit in one call; raise read_chars"
        )

    def part(i: int) -> str:
        k, block = i + 1, blocks[i]
        cap = min(room // n, len(block.text) // 2)  # proportional: the notes of all parts still fit in the combine call
        if cfg.note_length == "fixed":
            cap = min(cap, cfg.effective_note_chars // 2)
        reply_chars = max(MIN_PART, math.ceil(PART_REPLY_FACTOR * cap))  # close to what is kept; `cut_notes` trims below
        try:
            args: dict[str, Any] = {
                "source_title": source.label,
                "part": k,
                "parts": n,
                "heading": block.heading or "(no heading)",
                "block_text": block.text,
                "cap": cap,
                "keep_cut": True,  # only the first `cap` characters are kept anyway: a cut reply holds them
                "language_of": block.text,
            }
            cut: list[str] = []
            notes = ctx.ask_text("librarian/summarize_part", reply_chars=reply_chars, cut=cut, **args).strip()
            if cut and len(notes) < cap // 2 and reply_chars < cfg.effective_note_chars:
                # a reply cut that short (reasoning, or a runaway start) lost the notes: once more with the room of a note
                notes = ctx.ask_text("librarian/summarize_part", reply_chars=cfg.effective_note_chars, **args).strip()
        except ModelError as e:  # with the part named; still a ReplyInvalid when it was one (that document's failure)
            kind = ReplyInvalid if isinstance(e, ReplyInvalid) else ModelError
            raise kind(f"librarian/summarize_part: part {k} of {n}: {e}", status=e.status) from e
        if len(notes) > cap:
            kept = cut_notes(notes, cap)
            log.warning("summarize: part %d of %d: notes cut from %d to %d characters", k, n, len(notes), len(kept))
            notes = kept
        return notes

    written = ctx.parallel(part, n)
    headings = [block.heading or "(no heading)" for block in blocks]
    parts = [f"Part {k} of {n} — {heading}\n{notes}" for k, (heading, notes) in enumerate(zip(headings, written, strict=True), 1)]
    target = cfg.target_note_chars(len(source.text))
    part_notes = "\n\n".join(parts)
    combine_cap = {} if cfg.note_length == "fixed" else {"reply_chars": math.ceil(1.2 * target)}  # fixed: the default cap of a note
    draft = None
    if cfg.llm.note_steps:
        draft = _in_two_calls(
            ctx, "librarian/summarize_combine_body", {"part_notes": part_notes}, source, combine_cap.get("reply_chars")
        )
    draft = draft or ctx.ask_json(
        "librarian/summarize_combine",
        NoteDraft,
        source_title=source.label,
        source_resource=source.resource or "(none)",
        part_notes=part_notes,
        note_chars=target,
        language_of=source.text,
        **combine_cap,
    )
    wanted = incoming_values("\n\n".join(written))  # the notes only: a heading such as "Green Coffee" is not a value
    missing = wanted - incoming_values(draft.body)
    if missing:  # only logged: nothing is asked again
        log.warning("summarize: the note of %r lacks %d of %d values of its part notes", draft.title, len(missing), len(wanted))
    return draft.model_copy(
        update={
            "title": _without_part_labels(draft.title, source.text, line=False) or draft.title,
            "summary": _without_part_labels(draft.summary, source.text, line=False),
            "body": _without_part_labels(draft.body, source.text),
        }
    )


# the labels the parts of a long source carry (above, and in the prompt `summarize_part`), which a small writer copies
_PART_LINE = re.compile(r"(?im)^[ \t#>*_-]*(?:this is )?part \d+ of \d+\b.*(?:\n|\Z)")
_DASHES = "-\u2014\u2013:"
_PART_AT = re.compile(r"(?i)\bpart \d+ of \d+\b")
_PART_WORDS = re.compile(rf"(?i)\s{{0,8}}[{_DASHES}(]{{0,4}}\s{{0,8}}\bpart \d{{1,9}} of \d{{1,9}}\b\)?\s{{0,8}}[{_DASHES}]?\s{{0,8}}")


def _without_part_labels(text: str, source: str, *, line: bool = True) -> str:
    """`text` without the "Part k of n" labels of the parts, unless the source itself has such words: in a body the whole
    line goes (the label and the prompt's "This is part k of n, starting in: ..."), in a title or summary the words."""
    if _PART_AT.search(source):
        return text
    if line:
        return _PART_LINE.sub("", text).strip()
    return _PART_WORDS.sub(" ", text).strip(" " + _DASHES)


def cut_notes(notes: str, cap: int) -> str:
    """The notes of a part cut to at most `cap` characters: at a sentence end, else at a space, else hard.

    A cut point is used only if it keeps at least half of `cap`.
    """
    if cap <= 0:
        return ""
    if len(notes) <= cap:
        return notes
    half = cap // 2
    window = notes[: cap + 1]  # the whitespace after a sentence's punctuation may sit at index cap
    ends = [m.start() + (m.group() != "\n") for m in _SENTENCE_END.finditer(window) if m.start() < cap]
    spaces = [m.start() for m in re.finditer(r"\s", window)]
    for at in (max(ends, default=0), max(spaces, default=0)):
        if at >= half and notes[:at].strip():
            return notes[:at].rstrip()
    return notes[:cap].rstrip() or notes.lstrip()[:cap].rstrip()  # a start of only whitespace: the first words instead


def _warn_if_long(op: str, title: str, body: str, asked: int) -> None:
    """The length of a note is asked for, not enforced: a body well over the wish is only logged."""
    if len(body) > SOFT_CAP * asked:
        log.warning("%s: %r has a body of %d characters, over %.1f times the %d asked", op, title, len(body), SOFT_CAP, asked)


def _verbatim(source: Source, state_chars: int) -> Candidate:
    """CROW step 0 disabled: the note stores the source; title and summary come from its metadata."""
    text = source.text.strip()
    lines = [line.strip().lstrip("#").strip() for line in text.splitlines() if line.strip()]
    title = (source.title or (lines[0] if lines else "") or "Untitled source")[:120]
    rest = lines[1:] if not source.title else lines  # the first line already became the title
    sentence = re.split(r"(?<=[.!?])\s", " ".join(" ".join(rest).split()), maxsplit=1)[0]
    return Candidate(title, (sentence or title)[:200], [], text, state=source_state(source.title, source.text, state_chars))


def route(ctx: StepContext, root: Folder, cand: Candidate) -> Route:
    """Descend one level at a time: stay here, enter a subfolder, or open a new one."""
    folder = root
    while True:
        if not ctx.can_create(folder):  # at max_depth: nothing to enter, nothing to create
            ctx.decide("route", "rule", folder.label)
            return Route(folder, False, folder.ancestors())
        step = ctx.ask_json(
            "librarian/route",
            RouteStep,
            folder=folder.label,
            description=folder.description or "(root of the wiki)",
            subfolders=list_folders(ctx.children(folder)),
            note=ctx.state(cand),
            reply_chars=DECIDE_CHARS,
        )
        wanted = (step.subfolder or "").strip().strip("/").split("/")[-1]
        sub = next((f for f in ctx.children(folder) if f.name == wanted), None) if step.action == "descend" else None
        if sub is not None:
            ctx.decide("route", "llm", sub.label)
            folder = sub
            continue
        new = step.action == "new" or folder.is_root  # the root holds no notes (and here a folder can be made)
        ctx.decide("route", "llm", f"{folder.label} ({NEW if new else HERE})")
        return Route(folder, new, folder.ancestors())


def name_folder(ctx: StepContext, parent: Folder, cand: Candidate) -> tuple[str, str]:
    out = ctx.ask_json(
        "librarian/name_folder",
        FolderName,
        parent=parent.label,
        parent_description=parent.description or "(root of the wiki)",
        siblings=list_folders([f for f in parent.subfolders if f.routable]),
        note=ctx.state(cand),
        reply_chars=DECIDE_CHARS,
    )
    return out.name, out.description


def match(ctx: StepContext, pool: list[Note], cand: Candidate) -> Note | None:
    """CROW step 2: an existing note on the same subject, if any."""
    if not pool:
        return None
    out = ctx.ask_json("librarian/find_match", Match, note=ctx.state(cand), notes=list_notes(pool), reply_chars=DECIDE_CHARS)
    found = next((n for n in pool if n.rel == (out.match or "").strip().strip("/")), None)
    ctx.decide("match", "llm", found.rel if found else "none")
    return found


def consolidate(ctx: StepContext, note: Note, cand: Candidate) -> bool:
    """CROW step 3: modify the existing note, or write a new one next to it."""
    out = ctx.ask_json("librarian/consolidate", Consolidation, note=ctx.state(cand), existing=note.full_text(), reply_chars=DECIDE_CHARS)
    ctx.decide("consolidate", "llm", out.decision)
    return out.decision == "modify"


def merge(ctx: StepContext, note: Note, source: Source) -> NoteDraft:
    """CROW step 3, modify branch: rewrite the existing note with the incoming one (the candidate), or else with the source.

    When the incoming text does not fit what is left of the call after the existing note, no model is asked: the
    incoming body is added to the note as a section of its own, and the tags are joined, so nothing of it is lost.
    """
    existing = note.main_body()
    budget = max(0, ctx.cfg.effective_read_chars - PROMPT_ROOM - len(existing))
    cand = ctx.candidate
    if cand is not None:
        body, title, summary, tags = cand.body, cand.title, cand.summary or "(none)", ", ".join(cand.tags) or "(none)"
    else:
        body, title, summary, tags = source.text, source.title or "(none)", "(none)", "(none)"
    long_source = len(source.text) > CONSOLIDATE_SOURCE_MAX * ctx.cfg.effective_note_chars
    cut = len(source.text) if long_source else len(body)  # a long source is merged from its text, not from the candidate
    if cut > budget:
        log.warning("merge: the incoming text would be cut from %d to %d characters: added whole to %s instead", cut, budget, note.rel)
        return _appended(note, existing, cand, source)
    came = ", ".join(x for x in (source.title or title, source.resource) if x)
    reply_chars = len(existing) + ctx.cfg.target_note_chars(len(source.text))
    prompt, field = "librarian/merge", "incoming_body"
    late = late_note(note, source)
    values: dict[str, Any] = {
        "title": note.title,
        "summary": note.summary,
        "tags": ", ".join(note.tags) or "(none)",
        "body": existing,
        "incoming_title": title,
        "incoming_summary": summary,
        "incoming_tags": tags,
        "incoming_body": body[:budget] + late,
        "note_chars": ctx.cfg.target_note_chars(len(source.text), len(existing)),
        "incoming_from": f"written from {came}" if cand is not None else f"the source {came}",
        "source_text": "" if cand is not None else body[:budget],
        # The merge rewrites the whole existing note: its cap grows with it (a note of 36k characters failed at 3 times note_chars).
        "reply_chars": reply_chars,
        "language_of": source.text or existing,
    }
    if long_source:
        # A long source: the candidate is a summary of it and misses values; read the text itself (no guard, no candidate call).
        prompt, field, values = "librarian/merge_source", "source_text", _source_values(note, existing, source, budget, reply_chars)
        draft = ctx.ask_json(prompt, NoteDraft, **values)
        missing = incoming_values(source.text[:budget]) - incoming_values(existing)
        if draft.body.strip() == existing.strip() and missing:
            log.warning("merge: the draft of %s is unchanged although the source has new values: asking again", note.rel)
            listed = _lost_originals(source.text[:budget], missing)
            values["source_text"] += MERGE_UNCHANGED_NOTE + "\n".join(f"- {v}" for v in listed) + late
            again = ctx.ask_json(prompt, NoteDraft, **values)
            if not note_checks.echoes(again.body, MERGE_UNCHANGED_NOTE, existing + "\n" + source.text[:budget]):
                draft = again
    else:
        draft = ctx.ask_json(prompt, NoteDraft, **values)
        new = incoming_values(body[:budget]) - incoming_values(existing)
        kept = len(new & incoming_values(draft.body))
        if draft.body.strip() == existing.strip() or (new and kept * 2 < len(new)):
            log.warning(
                "merge: the draft of %s fails the guard (%d of %d new values kept, unchanged=%s): asking again from the source",
                note.rel,
                kept,
                len(new),
                draft.body.strip() == existing.strip(),
            )
            prompt, field, values = "librarian/merge_source", "source_text", _source_values(note, existing, source, budget, reply_chars)
            draft = ctx.ask_json(prompt, NoteDraft, **values)
    # The merge must keep the values of the existing note: where it drops too many, ask once more naming them.
    old = incoming_values(existing)
    lost = old - incoming_values(draft.body)
    if lost and len(lost) > LOST_MAX * len(old):
        log.warning("merge: the draft of %s drops %d of %d values of the existing note: asking again", note.rel, len(lost), len(old))
        listed = _lost_originals(existing, lost)
        values[field] = values[field] + MERGE_LOST_NOTE + "\n".join(f"- {v}" for v in listed) + late
        again = ctx.ask_json(prompt, NoteDraft, **values)
        if note_checks.echoes(again.body, MERGE_LOST_NOTE, existing + "\n" + body):
            log.warning("merge: the second draft of %s repeats the request instead of the note: the first is kept", note.rel)
        elif len(old - incoming_values(again.body)) < len(lost):
            draft = again
    # A small writer may copy the prompt's own words, its example included, as if they were facts of the note.
    told = "\n".join((ctx.prompts.load("librarian/merge"), ctx.prompts.load("librarian/merge_source"), MERGE_LOST_NOTE))
    told += MERGE_UNCHANGED_NOTE + (MERGE_LATE_NOTE if late else "")
    if note_checks.echoes(f"{draft.summary}\n{draft.body}", told, f"{existing}\n{body}\n{source.text}"):
        log.warning("merge: the draft of %s copies the prompt's own words: the incoming note is added as a section", note.rel)
        return _appended(note, existing, cand, source)
    _warn_if_long("merge", draft.title, draft.body, ctx.cfg.target_note_chars(len(source.text), len(existing)))
    return _unquoted(ctx, draft, f"{existing}\n{source.text}")


def _unquoted(ctx: StepContext, draft: NoteDraft, reference: str) -> NoteDraft:
    """The draft with the quotation marks taken off what it quotes and `reference` (the source, and the note a merge
    rewrites) does not have, in the body and the summary; a `quote_unquoted` decision says how many. No model call."""
    body, wrong = note_checks.unquoted(draft.body, reference)
    summary, wrong_summary = note_checks.unquoted(draft.summary, reference)
    if not (wrong or wrong_summary):
        return draft
    log.debug("quotations the source does not have, left without quotation marks: %s", [q[:60] for q in wrong + wrong_summary])
    ctx.decide("quote_unquoted", "code", f"{len(wrong) + len(wrong_summary)} quotations not in the source")
    return draft.model_copy(update={"body": body, "summary": summary})


def _appended(note: Note, existing: str, cand: Candidate | None, source: Source) -> NoteDraft:
    """The existing note with the incoming body after it as a section headed by its title, and the tags of both."""
    title = (cand.title if cand is not None else source.title) or "Added"
    body = cand.body if cand is not None else source.text
    tags = [*note.tags, *(cand.tags if cand is not None else [])]
    section = f"# {title.strip()}\n\n{body.strip()}"
    return NoteDraft(title=note.title, summary=note.summary, tags=list(dict.fromkeys(tags)), body=f"{existing.rstrip()}\n\n{section}")


@dataclass
class Change:
    before: str  # the old sentences ("" for a new paragraph)
    after: str  # the new ones


_LIST_ITEM = re.compile(r"\s*([-*+] |\d+[.)] )")
_HEADING = re.compile(r"#+\s")
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|(?<=[。！？｡])(?![。！？｡”’」』）】])\s*")  # noqa: RUF001
# Chinese characters, kana and full-width punctuation: written with no spaces, so each one counts as a word.
# Korean puts spaces between words and is read as the Latin scripts are.
_UNSPACED = "".join(
    f"{chr(a)}-{chr(b)}"
    for a, b in (
        (0x3001, 0x303F),
        (0x3040, 0x30FF),
        (0x3400, 0x4DBF),
        (0x4E00, 0x9FFF),
        (0xF900, 0xFAFF),
        (0xFF01, 0xFF0F),
        (0xFF1A, 0xFF20),
        (0xFF61, 0xFF9F),
        (0x20000, 0x323AF),
    )
)
_TOKEN = re.compile(rf"[{_UNSPACED}]|[^\s{_UNSPACED}]+")  # with none of those characters, the words of `str.split`


def _sentences(paragraphs: list[str]) -> list[str]:
    """A sentence ends at a newline, at `.`, `!`, `?` followed by space, or at a full-width stop; a table row is one sentence."""
    out: list[str] = []
    for par in paragraphs:
        for line in par.split("\n"):
            out += [s.strip() for s in ([line] if _row_cells(line) is not None else _SENTENCE_BREAK.split(line)) if s.strip()]
    return out


def _joined(sentences: list[str]) -> str:
    return ("\n" if any(_row_cells(s) is not None for s in sentences) else " ").join(sentences)


def _sentence_changes(old: str, new: str) -> list[Change]:
    """What the new text changes against the old: each new paragraph, and the sentences a changed paragraph replaces."""
    before, after = _paragraphs(old), _paragraphs(new)
    changes: list[Change] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if tag == "insert":
            changes += [Change("", par) for par in after[j1:j2]]
        elif tag == "replace":
            old_s, new_s = _sentences(before[i1:i2]), _sentences(after[j1:j2])
            for t, a1, a2, b1, b2 in difflib.SequenceMatcher(None, old_s, new_s, autojunk=False).get_opcodes():
                if t == "equal" or b1 == b2:  # a deleted sentence gives nothing
                    continue
                changes.append(Change(_joined(old_s[a1:a2]), _joined(new_s[b1:b2])))
    return changes


def _units(body: str) -> list[tuple[int, int]]:
    """Spans of the note's units: a block between blank lines, else each heading, table row or list item of it on its own."""
    spans: list[tuple[int, int]] = []
    at = 0
    for cut, resume in [*((m.start(), m.end()) for m in re.finditer(r"\n\s*\n", body)), (len(body), len(body))]:
        block = body[at:cut]
        lead = re.match(r"(?:[ \t]*\n)*", block)
        start, end = at + (lead.end() if lead else 0), at + len(block.rstrip())
        at = resume
        if end <= start:
            continue
        lines: list[tuple[int, int, str]] = []
        pos = start
        for line in body[start:end].split("\n"):
            lines.append((pos, pos + len(line), line))
            pos += len(line) + 1
        each = all(_row_cells(x) is not None or _LIST_ITEM.match(x) for _, _, x in lines[1:])
        group: tuple[int, int] | None = None
        for a, b, line in lines:
            if each or _HEADING.match(line):
                if group:
                    spans.append(group)
                    group = None
                spans.append((a, b))
            else:
                group = (group[0] if group else a, b)
        if group:
            spans.append(group)
    return spans


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = _TOKEN.findall(text.lower())
    return {tuple(words[i : i + 8]) for i in range(len(words) - 7)}


def _paragraphs(text: str) -> list[str]:
    return [p for p in re.split(r"\n\s*\n", text) if p.strip()]


def _row_cells(line: str) -> list[str] | None:
    """The cells of a markdown table row (a line that starts and ends with a pipe), else None."""
    s = line.strip()
    return s[1:-1].split("|") if len(s) > 1 and s.startswith("|") and s.endswith("|") else None


def late_note(note: Note, source: Source) -> str:
    """What a merge is told of a `source` older than every source of the note, of which it names the last LATE_LISTED: it arrives last, and
    is no news of what the note says. "" when one of them is not of a later day, or a day is not known: the writer cannot tell which
    facts of the note come from which source, and would take a real change for an old one."""
    mine = {"event_day": source.event_day, "event_at": source.event_at}
    held = note_sources(note.frontmatter)
    if not held or not all(earlier(mine, s) for s in held):
        return ""
    # a title is the text of others: one line, short and with no quotes of its own, so that it stays a name inside the sentence
    later = ", ".join(f'"{_name(s)}" ({source_day(s)})' for s in held[-LATE_LISTED:])
    return MERGE_LATE_NOTE.format(day=source_day(mine), later=later)


def _name(source: Mapping[str, Any]) -> str:
    """The title of a `source` entry of a note, as `late_note` names it."""
    return " ".join(str(source.get("title") or "").split()).replace('"', "'")[:LATE_TITLE]


def _source_values(note: Note, existing: str, source: Source, budget: int, reply_chars: int) -> dict[str, Any]:
    return {
        "title": note.title,
        "summary": note.summary,
        "tags": ", ".join(note.tags) or "(none)",
        "body": existing,
        "source_text": source.text[:budget] + late_note(note, source),
        "length_rule": "",
        "reply_chars": reply_chars,
        "language_of": source.text or existing,
    }


_CODE = re.compile(r"\b[A-Z]{2,4}-\d{3,5}\b")
_VALUE_NUMBER = re.compile(r"(?<![\w-])\d{1,3}(?:[ .,\u00a0\u202f]\d{3}(?!\d))+(?:[.,]\d+)?|\d+(?:[.,]\d+)?")
_NAME = re.compile(r"\b[A-Z][a-z]+ [A-Z][a-z]+\b")
_DROP = re.compile(r"[\s.,\u00a0\u202f$\u20ac\u00a3\u00a5]")


def _value_tokens(text: str) -> list[str]:
    found = [*_CODE.findall(text), *_NAME.findall(text)]
    found += [n for n in _VALUE_NUMBER.findall(text) if sum(c.isdigit() for c in n) >= 2]
    return found


def incoming_values(text: str) -> set[str]:
    """Normalised tokens of a text that identify a value: codes, numbers of two digits or more, two-word names."""
    return {_DROP.sub("", v.lower()) for v in _value_tokens(text)}


def _lost_originals(text: str, lost: set[str]) -> list[str]:
    """The lost values as they appear in the text (original substrings, in order of appearance, at most LOST_LISTED)."""
    spans = sorted(
        (m.start(), m.group())
        for rx in (_CODE, _NAME, _VALUE_NUMBER)
        for m in rx.finditer(text)
        if _DROP.sub("", m.group().lower()) in lost and (rx is not _VALUE_NUMBER or sum(c.isdigit() for c in m.group()) >= 2)
    )
    seen: set[str] = set()
    out: list[str] = []
    for _, raw in spans:
        norm = _DROP.sub("", raw.lower())
        if norm not in seen:
            seen.add(norm)
            out.append(raw)
    return out[:LOST_LISTED]


def relate(ctx: StepContext, note: Note, others: list[Note]) -> list[Note]:
    """Correlation: notes worth a See-also link from this one."""
    out = ctx.ask_json(
        "librarian/relate",
        Related,
        note=note.compact(ctx.cfg.classifier.state_chars),
        notes=list_notes(others),
        max_links=ctx.cfg.max_links,
        reply_chars=DECIDE_CHARS,
    )
    by_rel = {n.rel: n for n in others}
    wanted = dict.fromkeys(r.strip().strip("/") for r in out.related)  # "/a.md" and "a.md" are one note, one link
    related = [by_rel[r] for r in wanted if r in by_rel]
    ctx.decide("relate", "llm", ", ".join(n.rel for n in related) or "none")
    return related[: ctx.cfg.max_links]


# -- ask ------------------------------------------------------------------------------


def select(ctx: StepContext, root: Folder, question: str) -> list[Note]:
    """Classic navigation: open folders level by level, keep the notes that help, stop when enough."""
    k = ctx.cfg.max_notes
    frontier: list[Folder] = [root]
    visited: list[Folder] = []
    selected: list[Note] = []
    while frontier and len(visited) < ctx.cfg.max_steps and len(selected) < k:
        folder = frontier.pop(0)
        visited.append(folder)
        if not folder.subfolders and not folder.notes:
            continue
        step = ctx.ask_json(
            "researcher/navigate",
            Navigation,
            question=question,
            visited="\n".join(f"- {f.label}" for f in visited[:-1]) or "(none yet)",
            folder=folder.label,
            description=folder.description or "(root of the wiki)",
            subfolders=list_folders(folder.subfolders),
            notes=list_notes(folder.notes),
            selected=list_notes(selected),
            k=k,
            reply_chars=DECIDE_CHARS,
        )
        by_rel = {n.rel: n for n in folder.notes}
        picked = list(dict.fromkeys(by_rel[r] for r in (x.strip().strip("/") for x in step.select) if r in by_rel))
        selected += [n for n in picked if n not in selected]
        names = (name.strip().strip("/").split("/")[-1] for name in step.open)
        opened = list(dict.fromkeys(s for name in names if (s := folder.subfolder(name))))
        frontier += [s for s in opened if s not in visited and s not in frontier]
        ctx.decide("navigate", "llm", f"{folder.label}: open {[s.name for s in opened]} select {len(picked)}")
        if step.done and selected:  # an empty-handed "done" only means this folder: queued ones stay unseen by the model
            break
    return selected[:k]


def answer(ctx: StepContext, question: str, notes: list[Note]) -> str:
    """The LLM reads the selected notes in full and answers, in the language of the question (named for a small writer)."""
    return ctx.ask_text(
        "researcher/answer",
        language_of=question.split("\n\n", 1)[0],  # the question's own words: the hints the researcher adds are English
        question=question,
        notes="\n\n".join(f"### {n.rel}\n\n{n.full_text()}" for n in notes),
    )
