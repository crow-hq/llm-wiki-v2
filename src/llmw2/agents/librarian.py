# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The Librarian files a source into the wiki.

    summarize → route → match → consolidate → merge | (name_folder →) write → relate → link

The flow is fixed; each step is a function of the `Steps` it is given (classic, CROW or custom), and the
output of every step is checked before it is used.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import logging
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from functools import cached_property, partial
from typing import Any, Literal

from llmw2.agents import arcs, echo, lexical, linking, note_checks, revisions, steps_classic, steps_crow
from llmw2.agents.ahead import AheadClassifier, AheadLLM, Answers
from llmw2.agents.base import Decision, clean_tags, fields_conflict, omitted_headings, unique_objects
from llmw2.agents.data import Candidate, NoteDraft, Route, Source
from llmw2.agents.prompts import Prompts
from llmw2.agents.steps import (
    StepContext,
    Steps,
    check_consolidate,
    check_match,
    check_merge,
    check_name_folder,
    check_relate,
    check_route,
    check_summarize,
    decision_hash,
)
from llmw2.bundle.document import OKFDocumentError
from llmw2.bundle.origin import content_hash
from llmw2.bundle.sheets import brief
from llmw2.bundle.sheets import parse as parse_sheet
from llmw2.bundle.store import WikiStore, current_author, raw_sources, utc_now
from llmw2.bundle.tree import Folder, Note, is_imported, is_raw, note_sources, slugify, within_area, within_folder
from llmw2.config import WikiConfig
from llmw2.errors import InputError, ModelError, ReplyInvalid, StepError
from llmw2.models.classifier import Classifier
from llmw2.models.llm import LLM
from llmw2.models.usage import UsageReport

log = logging.getLogger(__name__)


def _first_heading(text: str) -> str:
    """The first non-empty line of a text, without its Markdown heading marks."""
    return next((line.strip().lstrip("#").strip() for line in text.splitlines() if line.strip().lstrip("#").strip()), "")


_FALLBACK_PROMPTS = (*echo.SUMMARIZE_PROMPTS, "librarian/name_folder", "shared/folder_rules")


def _name_words(text: str | None) -> list[str]:
    """The first four words of a text for a folder named after its note, a leading count ("8", "26.") left out."""
    words = (text or "").split()
    while words and not slugify(words[0].strip(".,;:()"), fallback="").replace("-", "").isalpha():
        words.pop(0)
    return words[:4] if slugify(" ".join(words[:4]), max_len=40, fallback="") else []


def _first_line(text: str) -> str:
    """The first non-empty line of a text that is not a Markdown heading (a body opens with "# Overview")."""
    return next((line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")), "")


def _unusable_title(title: str, source: Source) -> bool:
    """A title that is only the source's file name as small writers copy it, numbering included ("26 new hire
    checklist" for 26-new-hire-checklist.md, "26-new-hire-checklist-md"; not "Contract" for contract.md), or a
    placeholder with no letter or digit ("...")."""
    name = (source.title or "").rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    if not any(c.isalnum() for c in title):
        return True
    if note_checks.copies_name(title, name):
        return True
    if note_checks.file_name_like(title):  # a line of the text that is a file name, whichever the source's own
        return True
    slug = slugify(title, fallback="")
    if slug.endswith("-md") and not any(c.isspace() for c in title.strip()):  # a file name: "26-new-hire-checklist-md"
        return True
    numbered = any(c.isdigit() for c in slug.split("-", 1)[0])
    return numbered and bool(stem) and slug in {slugify(name, fallback=""), slugify(stem, fallback="")}


_SENTENCES = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])")  # noqa: RUF001
_SUMMARY_CHARS, _TITLE_CHARS = 200, 120


def _cut(text: str, limit: int, mark: str = "") -> str:
    """`text` in at most `limit` characters: cut at the end of a word, when there is one, and then ending in `mark`."""
    if len(text) <= limit:
        return text
    head = text[: limit - len(mark) + 1]
    return (head.rsplit(None, 1)[0] if len(head.split()) > 1 else head[:-1]).rstrip() + mark


def _short_source(read: Source, most: int, state_chars: int) -> Candidate | None:
    """The note of a source of at most `most` characters with a title of its own, made with no call: the source's text, its title
    (else, for a title that is a file name, the Markdown heading the text opens with) and its first sentences. None: the writer
    is asked."""
    title, text = (read.title or "").strip(), note_checks.without_frontmatter(read.text).strip()
    if not title or not text or len(read.text.strip()) > most or parse_sheet(read.text) is not None:
        return None

    def usable(line: str) -> bool:  # `_unusable_title` reads the file's name where the source has the title made from it
        return not note_checks.file_name_like(line) and not _unusable_title(line, replace(read, title=read.file_name or ""))

    if not usable(title) or note_checks.file_name_like(read.file_name or ""):
        title = _first_heading(text) if text.startswith("#") else ""
        if not title or not usable(title):
            return None
    lines = [bare for line in text.splitlines() if (bare := line.strip().lstrip("#").strip())]
    if lines and lines[0].casefold() == title.casefold():
        del lines[0]
    summary = ""
    for sentence in _SENTENCES.split(" ".join(" ".join(lines).split())):
        if summary and len(summary) + 1 + len(sentence) > _SUMMARY_CHARS:
            break
        summary = f"{summary} {sentence}".strip()
    cand = steps_classic._verbatim(replace(read, title=title), state_chars)
    return replace(cand, title=_cut(title, _TITLE_CHARS), summary=_cut(summary or title, _SUMMARY_CHARS, "…"))


__all__ = ["Candidate", "IngestResult", "Librarian", "NoteDraft", "Prepared", "Route", "Source"]


@dataclass
class IngestResult:
    action: Literal["created", "merged", "unchanged"]  # "unchanged": nothing was written
    note: str  # bundle path of the note written, where it is when the ingest returns ("" when unchanged and no note cites the source)
    title: str
    folder: str  # "/" or "/finance/pricing"
    created_folders: list[str]
    related: list[str]
    decisions: list[Decision]
    usage: UsageReport = field(default_factory=UsageReport)
    parts: list[IngestResult] = field(default_factory=list)  # the other sheets of a spreadsheet, filed with this one
    # set when the limit on top-level folders sent this new note to the likeliest root: p_none and p_root (absent when BM25 chose)
    overflow: dict[str, float] | None = None
    # the note's stable id (its frontmatter `id`): kept when the note moves later; "" for no note, or a note written before ids
    note_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "usage": self.usage.to_dict(), "parts": [p.to_dict() for p in self.parts]}


@dataclass
class Prepared:
    """A source summarized and waiting to be filed: what `Librarian.prepare` hands to `Librarian.file`."""

    source: Source
    candidate: Candidate
    usage: UsageReport  # the model calls made so far for this source
    decisions: list[Decision] = field(default_factory=list)


class Librarian:
    """One instance serves one ingest, so its trace of decisions is never shared."""

    def __init__(
        self,
        store: WikiStore,
        llm: LLM,
        prompts: Prompts,
        cfg: WikiConfig,
        steps: Steps,
        classifier: Classifier | None = None,
        *,
        fixed: bool = False,
        redact: Callable[[str], str] | None = None,
        lexical_index: lexical.Bm25Cache | None = None,
    ) -> None:
        self.store = store
        self.redact = redact
        self.cfg = cfg
        self.steps = steps
        self.ctx = StepContext(
            llm, classifier, prompts, cfg, system_prompt="librarian/system", fixed=fixed, lexical_index=lexical_index
        )
        # told the tree a section reads, once it has loaded it (the filer: `Filer.rehearse_next`); None: nobody
        self.on_tree: Callable[[Folder], None] | None = None

    def through(self, answers: Answers, *, ahead: bool) -> Librarian:
        """The models of this librarian's steps go through `answers` (see `agents.ahead`): `ahead`, they ask and keep each answer (a
        rehearsal); else they take the answer kept for the very request they make, and ask what was not kept (a section)."""
        self.ctx.llm = AheadLLM(self.ctx.llm, answers, ahead=ahead)  # type: ignore[assignment]
        if self.ctx.classifier is not None:
            self.ctx.classifier = AheadClassifier(self.ctx.classifier, answers, ahead=ahead)  # type: ignore[assignment]
        return self

    @property
    def local_writer(self) -> bool:
        """A writer on Ollama: a small model whose unusable reply (invalid, cut, or refused by a check) is worked around (the
        source text, a section, a name from the note) instead of stopping the ingest. A hosted writer's failure stops it,
        so a later run retries it, and so does an endpoint that fails (down, wrong model, timeout) on any provider."""
        return self.cfg.llm.provider == "ollama"

    @cached_property
    def hash(self) -> str:
        """What the provenance says decided: the steps, prompts and decision parameters (see `decision_hash`)."""
        return decision_hash(self.steps, self.cfg, self.ctx.prompts)

    def shown(self, text: str) -> str:
        """A text the wiki repeats outside the note's body (title, summary, a folder's name or description), through `redact`."""
        return self.redact(text) if self.redact is not None else text

    def _open_name(self, parent: Folder, name: str) -> str:
        """`name`, or the first "name 2", "name 3"... that is not the name of a folder of `parent` closed to automatic filing
        (a new folder with that name would be the closed one)."""
        pick, n = name, 2
        while (clash := parent.subfolder(slugify(pick, max_len=40, fallback="topics"))) is not None and not clash.routable:
            pick, n = f"{name} {n}", n + 1
        return pick

    def ingest(self, source: Source) -> IngestResult:
        return self.file(self.prepare(source))

    def prepare(self, source: Source) -> Prepared:
        """The part of an ingest that does not read the tree: summarize. Needs no lock, and may run in parallel."""
        read = _read(source)
        self.ctx.source = read
        short = None  # in place of CROW's own summarize only: a custom step decides for itself
        if self.cfg.mode == "crow" and self.cfg.summarize and self.steps.summarize is steps_classic.summarize:
            short = _short_source(read, self.cfg.short_source, self.cfg.classifier.state_chars)
        with self.ctx.llm.usage.span() as used:
            try:
                if short is not None:
                    self.ctx.decide("summarize", "code", "a short source: its text is the note")
                cand = short or check_summarize(self.steps.summarize(self.ctx, read))
            except (ReplyInvalid, StepError) as e:  # a local writer that cannot summarize it: the note keeps the source text
                if not self.local_writer:
                    raise
                log.warning("summarize failed (%s): the note keeps the source text", e)
                self.ctx.decide("summarize", "code", "verbatim")
                cand = steps_classic._verbatim(read, self.cfg.classifier.state_chars)
        if short is None and self.local_writer and self.cfg.summarize:  # a small writer copies the file name or the reply format
            if _unusable_title(cand.title, read):
                heading = _first_heading(read.text)[:120]
                if heading and not _unusable_title(heading, read):
                    log.warning("summarize: the title %r is the file name or empty: %r from the text instead", cand.title, heading)
                    cand = replace(cand, title=heading)
            if not any(c.isalnum() for c in cand.summary or ""):  # a placeholder summary ("..."): the opening of the body
                cand = replace(cand, summary=_first_line(cand.body or read.text)[:200])
            cand = self._own_title_and_summary(cand, read)
        return Prepared(source, cand, used, list(self.ctx.decisions))

    def _own_title_and_summary(self, cand: Candidate, read: Source) -> Candidate:
        """A title or summary made only of words of the summarize prompts ("<a specific title written from the content>",
        "Take notes from a source") gives way to the source's own first heading and first line, which routing and folder
        names read instead."""
        prompts = self.ctx.prompts

        def mine(text: str) -> bool:
            return bool(text) and not echo.copied(text, prompts, echo.SUMMARIZE_PROMPTS)

        if echo.copied(cand.title, prompts, echo.SUMMARIZE_PROMPTS):
            lines = (_first_heading(read.text)[:120], _first_line(read.text)[:120], _first_line(cand.body)[:120])
            title = next((t for t in lines if mine(t) and not _unusable_title(t, read)), "")
            if title:
                log.warning("summarize: the title %r is copied from the prompt: %r from the text instead", cand.title, title)
                cand = replace(cand, title=title)
        if echo.copied(cand.summary, prompts, echo.SUMMARIZE_PROMPTS):
            summary = next((t for t in (_first_line(cand.body)[:200], _first_line(read.text)[:200]) if mine(t)), "")
            if summary:
                log.warning("summarize: the summary %r is copied from the prompt: %r instead", cand.summary[:80], summary[:80])
                cand = replace(cand, summary=summary)
        return cand

    def file(self, prepared: Prepared, planned: str | None = None) -> IngestResult:
        """The rest: from a fresh `load()` to the log. The caller holds the wiki's lock.

        `planned`, a folder label, is where the batch plan put the document's group: it is filed there and not routed."""
        steps, ctx = self.steps, self.ctx
        source, cand = prepared.source, prepared.candidate
        if source.copy and not (self.store.root / source.copy.lstrip("/")).is_file():
            raise InputError(f"forgotten while the wiki was being filed again: {source.copy} is gone")
        read = _read(source)  # what the steps read; the raw copy keeps `source` whole
        ctx.source = read
        ctx.candidate = cand
        ctx.decisions = list(prepared.decisions)
        ctx.flat_answers = {}  # the flat Choice is asked once per document
        ctx.relate_ahead = None  # this librarian may have run part of a section before (`Wiki._file`)
        with ctx.llm.usage.span() as used:
            root = self.store.load()
            if ctx.lexical_index is not None and len(ctx.lexical_index):
                ctx.lexical_index.prune({n.rel for n in root.all_notes()})
            if self.on_tree is not None:
                self.on_tree(root)
            route, pool, theirs, match, same = self._route_and_match(root, cand, read, planned)
            created: list[str] = []
            draft: NoteDraft | None = None
            if same and match is not None:  # the note citing the origin: revised, or merged if consolidate agrees
                draft = revisions.revise(ctx, match, read) if self.cfg.revisions == "replace" else None
                merging = draft is not None or check_consolidate(steps.consolidate(ctx, match, cand))
                if merging:
                    ctx.decide("route", "code", f"/{match.folder.rel}" if match.folder else "/")
                    ctx.decide("match", "code", f"{match.rel}, the note that cites the origin")
                else:  # refused twice: the usual way, with no second question about that note
                    route, pool, theirs, match, _ = self._route_and_match(root, cand, read, planned, refused=match)
                    same = False
            if not same:
                merging = match is not None and check_consolidate(steps.consolidate(ctx, match, cand))
            if merging:
                ctx.relate_ahead = None  # the merged note reads otherwise: its relate asks its own questions
            revised, archived = False, ""
            deviated: dict[str, float] | None = None
            if match is not None and merging:
                if not same:
                    draft = revisions.revise(ctx, match, read) if self.cfg.revisions == "replace" else None
                # an earlier version of the document, which changes nothing in the note: neither its labels nor what it left out
                old = draft is not None and revisions.late(match, read)
                if draft is not None:
                    self.store.check_unchanged(match)  # the revision was made from the note as read: not over a hand edit
                    if draft.body != match.main_body():  # an earlier version of the document changes nothing in the note
                        archived, revised = self.store.archive_note(match), True
                else:
                    try:
                        draft = check_merge(steps.merge(ctx, match, read))
                    except (ReplyInvalid, StepError) as e:  # a local writer that cannot merge: the note becomes a section
                        if not self.local_writer:
                            raise
                        log.warning("merge into %s failed (%s): the incoming note is added as a section", match.rel, e)
                        ctx.decide("merge", "code", "appended")
                        draft = steps_classic._appended(match, match.main_body(), cand, read)
                    newer = revisions.revise(ctx, match, read, section=True) if self._in_a_section(draft, match, cand, read) else None
                    if newer is not None:
                        self.store.check_unchanged(match)
                        draft, old = newer, revisions.late(match, read)
                        if draft.body != match.main_body():
                            archived, revised = self.store.archive_note(match), True
                self.store.check_unchanged(match)  # the draft merges what was read: a note edited since is left as it is
                raw_slug, _ = self.store.declare_filing(
                    None, raw_title=self.raw_title(source, cand), note_title=None, arrived=source.arrived
                )
                raw, ref = self.save_source(source, cand, slug=raw_slug)
                note = self.store.update_note(
                    match,
                    title=self.shown(draft.title).strip() or "Untitled",
                    summary=self.shown(draft.summary),
                    body=draft.body,
                    tags=clean_tags(draft.tags),
                    source=ref,
                    fields=None if old else {**read.fields, **draft.fields},
                    previous_version=archived or None,
                    omitted=None if old else omitted_headings(read.text, draft.body, [] if revised else _earlier(match)),
                )
                action: Literal["created", "merged"] = "merged"
            else:
                folder = route.folder
                if route.create:
                    for name, description in route.create:
                        folder, is_new = self.store.create_folder(folder, name, description, filed=True)
                        created += [folder.label] if is_new else []
                elif route.new and ctx.can_create(folder):
                    failed: Exception | None = None
                    try:
                        name, description = check_name_folder(steps.name_folder(ctx, folder, cand))
                    except (ReplyInvalid, StepError) as e:  # a local writer that cannot name it: named after the note
                        if not self.local_writer:
                            raise
                        name, description, failed = "", "", e
                    # a small writer's name copied from the prompt ("suppliers" for a coffee roaster) or from the
                    # parent's path is no name of the note: named after the note too
                    shown = ctx.state(cand)
                    own = echo.own_name(name, shown, folder.label.replace("/", "-").split("-")) if self.local_writer else name
                    if not own:
                        stem = (read.title or "").rsplit("/", 1)[-1].rsplit(".", 1)[0]
                        texts = (cand.title, cand.summary, stem)
                        # the first four words, leading counts left out, and never a cut made only of prompt words
                        cuts = [_name_words(t) for t in texts]
                        words = next((c for c in cuts if c and not echo.copied(" ".join(c), ctx.prompts, _FALLBACK_PROMPTS)), [])
                        own = " ".join(words) or "notes"
                        log.warning("name_folder %s: the folder is named after the note, %r", failed or f"gave {name!r}", own)
                        ctx.decide("name_folder", "code", own)
                    if failed or (self.local_writer and not echo.own_text(description, shown, ctx.prompts, "librarian/name_folder")):
                        description = cand.summary
                    folder, is_new = self.store.create_folder(
                        folder, self._open_name(folder, self.shown(own)), self.shown(description), filed=True
                    )
                    created += [folder.label] if is_new else []
                note_title = self.shown(cand.title).strip() or "Untitled"
                raw_slug, note_slug = self.store.declare_filing(
                    folder, raw_title=self.raw_title(source, cand), note_title=note_title, arrived=source.arrived
                )
                raw, ref = self.save_source(source, cand, slug=raw_slug)
                note = self.store.write_note(
                    folder,
                    slug=note_slug,
                    title=note_title,
                    summary=self.shown(cand.summary),
                    body=cand.body,
                    tags=clean_tags(cand.tags),
                    source=ref,
                    fields=theirs,
                    overflow=route.overflow,
                    omitted=omitted_headings(read.text, cand.body),
                )
                deviated = route.overflow
                action = "created"
            others = [n for n in unique_objects([*pool, *note.folder.notes]) if n is not note] if note.folder else pool

            def in_area(other: Note) -> bool:
                return within_area(note, other) if self.cfg.link_scope == "root" else within_folder(note, other)

            near = None if self.cfg.link_scope == "wiki" else in_area  # links stay in the note's area, or its folder
            if ctx.classifier is not None and self.cfg.relate_rare_values:
                found = linking.rare_scores(root, note, {n.rel for n in others} | {note.rel}, near)
                others = [*others, *(n for n, _ in found)]
                if found:
                    ctx.decide("relate_candidates", "code", f"{len(found)} by rare values", scores={n.rel: round(s, 3) for n, s in found})
            if near is not None and (apart := [n for n in others if not near(n)]):
                others = [n for n in others if near(n)]
                scope = "area" if self.cfg.link_scope == "root" else "folder"
                ctx.decide("relate_candidates", "code", f"{len(apart)} left out, in another {scope}")
            try:
                related = check_relate(steps.relate(ctx, note, others), note, others) if others else []
            except ModelError as e:  # the note is written: a failure here costs its links, not the ingest
                log.warning("relate failed for %s, no See-also links added: %s", note.rel, e)
                ctx.decide("relate", "llm", "error")
                related = []
            ctx.relate_ahead = None  # the answers were for this note only
            related = related[: self.cfg.max_links]
            for other in related:
                self.store.link(note, other)
            updates, ctx.update_ahead = ctx.update_ahead, None
            # the arcs of the notes the document changes (`agents.arcs`)
            if updates is not None and updates.answers and (written := arcs.write(self.store, root, updates, note, ref["title"])):
                ctx.decide("arcs", "code", f"{written} update arcs written")
            # and those of the notes with a later document, filed before it; an external document changes external notes only
            asked = [n for n in ctx.newer if n.rel != note.rel and (note.external or not n.external)]
            if late := sum(self._changed_since(root, note, n, _arrived(read)) for n in asked):
                ctx.decide("arcs", "code", f"{late} update arcs written from later documents")
            verb = ("Revised" if revised else "Merged") if action == "merged" else "Created"
            via = f", via {','.join(self.cfg.llm.pin_provider)}" if self.cfg.llm.pin_provider else ""
            kept = f", previous version archived at {archived}" if revised else ""
            # CROW: the classifier did not settle the route and the LLM chose the folder (read by `Wiki.taxonomy_health`)
            llm_decides = self.cfg.mode == "crow"  # in classic the LLM routes every note: that is no fallback
            fallback = any(d.step == "route" and (d.fallback or (llm_decides and d.decider == "llm")) for d in ctx.decisions)
            routed = ", routed by fallback" if fallback else ""
            text = f"from {raw} ({steps.name} {self.hash}, {self.cfg.llm.model}{via}){kept}{routed}"
            self.store.append_log(verb, text, note.rel, note.title)
            if deviated is not None:
                why = "a text filed again opens none" if ctx.fixed else f"limit of {self.cfg.max_top_folders}"
                self.store.append_log("Deviated note", _overflow_text(note.rel, deviated, why), note.rel, note.title)
        total = prepared.usage.copy()
        total.merge(used)
        return IngestResult(
            action,
            note.rel,
            note.title,
            note.folder.label if note.folder else "/",
            created,
            [r.rel for r in related],
            ctx.decisions,
            total,
            overflow=deviated,
            note_id=note.id or "",
        )

    def _route_and_match(
        self, root: Folder, cand: Candidate, read: Source, planned: str | None, refused: Note | None = None
    ) -> tuple[Route, list[Note], dict[str, Any], Note | None, bool]:
        """The first steps of `file`, which read the tree and write nothing: the route, the notes the match looks at, the document's
        fields, the note it matches (None: a new note), and whether that note is the one that cites the document's origin: then it is
        revised, or merged if `file` asks consolidate and it agrees, whatever the folder the route would give.
        `refused`: the note of the origin that the revision and consolidate both turned down; it is not looked for again, and the match
        does not see it."""
        steps, ctx = self.steps, self.ctx
        ctx.update_ahead = None  # a new version of a document the wiki holds is no other document: no question about what it changes
        ctx.newer = []
        known = self._of_origin(root, read) if refused is None else None
        if known is not None and not _later(known, read):  # `file` records the decisions, once it is taken
            ctx.home = known.folder.rel if known.folder else ""
            route = Route(known.folder or root, False, [known.folder or root])
            if _arrived(read):
                self._update_ahead(root, route, read, cand)  # for `ctx.newer`
            return route, [known], {**read.fields, **cand.fields}, known, True
        placed = root.find(planned.strip("/")) if planned else None
        if placed is not None:
            ctx.decide("route", "code", placed.label)
            route = Route(placed, False, [placed])
        else:
            route = check_route(steps.route(ctx, root, cand), root, self.cfg)
            if self.cfg.mode == "crow":  # at most `cfg.max_top_folders` top-level folders, whoever opened one
                route = steps_crow.keep_folders(ctx, root, cand, route)  # a rebuild opens none at all
                route = steps_crow.cap_roots(ctx, root, cand, route)
        ctx.home = route.folder.rel
        pool = unique_objects(n for f in [*route.candidates, route.folder] for n in f.notes)
        pool = [n for n in pool if n is not refused and (n.folder is None or n.folder.is_routable)]  # nor into a closed folder
        theirs = {**read.fields, **cand.fields}  # the document's fields: its own, and what the summary made of them
        # an external text never changes a note that is not external, nor is one that is taken for the user's by a text of theirs in it;
        # and an imported note stays as somebody wrote it: a document gets a note of its own beside it
        alike = [n for n in pool if n.external == read.external and not is_imported(n.frontmatter)]
        if len(alike) < len(pool):
            ctx.decide("match", "code", f"{len(pool) - len(alike)} excluded by origin")
        agree = [n for n in alike if not fields_conflict(n.frontmatter.get("fields"), theirs)]
        if len(agree) < len(alike):  # a note whose fields differ from the document's on a shared key is not merged into
            ctx.decide("match", "code", f"{len(alike) - len(agree)} excluded by fields")
        mergeable = [n for n in agree if not _later(n, read)]
        ctx.relate_ahead = same = None
        if len(mergeable) < len(agree):
            ctx.decide("match", "code", f"{len(agree) - len(mergeable)} excluded by order of arrival")
            if steps.match is steps_crow.match and ctx.classifier is not None:  # one of them on its subject may change it
                same = steps.match(ctx, [n for n in agree if _later(n, read)], cand)
        ctx.relate_ahead = self._relate_ahead(root, route, pool, cand)
        ctx.update_ahead = self._update_ahead(root, route, read, cand)
        if same is not None and same not in ctx.newer:
            ctx.newer.append(same)
        return route, pool, theirs, check_match(steps.match(ctx, mergeable, cand), mergeable), False

    def _in_a_section(self, draft: NoteDraft, match: Note, cand: Candidate, read: Source) -> bool:
        """Whether the merge only added the incoming text after the old one (its draft could not be used, or the text did not fit the
        call), and the classifier has not already said that the source is another document."""
        if any(d.step == "revise" and d.decider == "classifier" for d in self.ctx.decisions):
            return False
        return draft.body == steps_classic._appended(match, match.main_body(), cand, read).body

    def _of_origin(self, root: Folder, read: Source) -> Note | None:
        """The note that already cites the document's origin key, in whatever folder it is: a new version of a document belongs to the
        note the earlier one made, and the route, which reads only the new text, may well choose another folder. The note that cites
        the latest copy, the imported ones left out; None for a document with no origin, one no note cites, a note that is not in the
        tree or is in a closed folder, one that is external when the document is not (or the reverse), or one whose `fields` conflict
        with the document's own (`Source.fields`, not what the summary made of them)."""
        record = self.store.find_origin(read.origin.key) if read.origin is not None else None
        if record is None or not record.notes:
            return None
        for rel in reversed(record.notes):  # first the note that cites the newest copy
            folder, _, name = rel.lstrip("/").rpartition("/")
            where = root.find(folder)
            note = where.note(name.removesuffix(".md")) if where is not None else None
            if note is None or not is_imported(note.frontmatter):
                break
        if note is None or where is None or not where.is_routable or note.external != read.external or is_imported(note.frontmatter):
            return None
        if fields_conflict(note.frontmatter.get("fields"), read.fields):
            return None
        return note

    def _relate_ahead(self, root: Folder, route: Route, pool: list[Note], cand: Candidate) -> steps_crow.RelateAhead | None:
        """The notes `file` gives `relate` for the note the document becomes if nothing is merged, found as `file` finds them
        but before the note is written: CROW's `match` asks their relate questions in its own request. None unless both steps
        are CROW's own and `crow.joint_match_relate` is on."""
        steps, ctx, cfg = self.steps, self.ctx, self.cfg
        if not cfg.crow.joint_match_relate or steps.match is not steps_crow.match or steps.relate is not steps_crow.relate:
            return None
        folder = route.folder
        opened = bool(route.create) or (route.new and ctx.can_create(folder))  # a folder opened for the note, with no note in it yet
        rel = f"{folder.rel}/.to-be/.to-be.md" if opened else f"{folder.rel}/.to-be.md"  # a path no note has, in the note's folder
        front = {"title": self.shown(cand.title).strip() or "Untitled", "description": self.shown(cand.summary)}
        to_be = Note(folder.path / ".to-be.md", rel.lstrip("/"), front, cand.body, folder)
        alone = opened and (cfg.link_scope == "folder" or folder.parent is None)  # in a folder, or an area, opened for it
        test = within_area if cfg.link_scope == "root" else within_folder

        def near(other: Note) -> bool:  # what `file` tests on the note once written
            return not alone and test(to_be, other)

        others = pool if opened else unique_objects([*pool, *folder.notes])
        rare: list[Note] = []
        if cfg.relate_rare_values:
            allow = None if cfg.link_scope == "wiki" else near
            rare = [n for n, _ in linking.rare_scores(root, to_be, {n.rel for n in others}, allow, ahead=True)]
        if cfg.link_scope != "wiki":
            others = [n for n in others if near(n)]
        return steps_crow.RelateAhead(list(others), None if opened else folder.rel, rare=rare)

    def _update_ahead(self, root: Folder, route: Route, read: Source, cand: Candidate) -> arcs.UpdateAhead | None:
        """The notes the document may change (`agents.arcs`), found on the tree as it is before the document is filed, in the reach of
        `link_scope` from the folder it is routed to: CROW's `match` asks about them. None unless the match is CROW's own and there is a
        classifier, or when no note shares a rare value with the document. An external document changes external notes only."""
        if self.steps.match is not steps_crow.match or self.ctx.classifier is None:
            return None
        allow: Callable[[Note], bool] | None = None
        if self.cfg.link_scope != "wiki":
            folder = route.folder
            here = Note(folder.path / ".to-be.md", f"{folder.rel}/.to-be.md".lstrip("/"), {}, "", folder)
            allow = partial(within_area if self.cfg.link_scope == "root" else within_folder, here)
        if read.external:
            near = allow
            allow = lambda n: (n.external or _later(n, read)) and (near is None or near(n))  # noqa: E731
        found, naming = arcs.candidates(root, read.title or cand.title, read.text, allow)
        ctx = self.ctx
        ctx.newer = [n for n in found if _later(n, read)]
        found = [n for n in found if not _later(n, read)]
        return arcs.ahead_of(found, read.event_day or _day(_arrived(read)) or utc_now().date().isoformat(), naming)

    def _changed_since(self, root: Folder, note: Note, newer: Note, arrived: str) -> int:
        """The arcs from `newer`, a note filed before `note` though it holds documents that came after it (`arrived`): asked as when it is
        the one being filed, on the texts of those documents alone when it holds earlier ones too."""
        sources = [s for s in note_sources(newer.frontmatter) if is_raw(s.get("resource"))]
        late = [s for s in sources if str(s["resource"])[5:20] > arrived]
        told = Candidate(newer.title, newer.summary, [], newer.main_body())
        if len(late) < len(sources):
            texts: list[str] = []
            for source in reversed(late):  # the state is cut at its end
                with contextlib.suppress(OSError, InputError, OKFDocumentError):  # a copy that cannot be read
                    texts.append(self.store.read_raw(str(source["resource"]))[1])
            told = Candidate(str(late[-1].get("title") or newer.title), "", [], "\n\n".join(texts))
        if not told.body:
            return 0
        ctx = self.ctx
        ctx.update_ahead = arcs.ahead_of([note], str(late[-1].get("event_day") or _day(str(late[-1]["resource"])[5:20])))
        self.steps.match(ctx, [], told)
        updates, ctx.update_ahead = ctx.update_ahead, None
        return arcs.write(self.store, root, updates, newer, newer.title) if updates is not None and updates.answers else 0

    def rehearse(self, prepared: Prepared, root: Folder) -> None:
        """What `file` would ask the models first for `prepared` on `root` (the route, its LLM fallback, the match, the consolidation),
        with nothing written and nothing decided: the models of this librarian go through the answers kept ahead (`through`, `ahead`),
        which the entry's section takes for the requests it makes the same (see `agents.ahead`). Raises what a step raises, and `Late`
        once the section has started."""
        source, cand = prepared.source, prepared.candidate
        read = _read(source)
        ctx = self.ctx
        ctx.source, ctx.candidate, ctx.decisions = read, cand, list(prepared.decisions)
        ctx.flat_answers = {}  # once per document here too: the section then asks, and takes, the same requests
        _, _, _, match, same = self._route_and_match(root, cand, read, None)
        if match is not None and not same:
            check_consolidate(self.steps.consolidate(ctx, match, cand))

    def raw_title(self, source: Source, cand: Candidate) -> str:
        """The title of the raw copy: the document's own; the note's, when it has none, as it is written."""
        return source.title or self.shown(cand.title)

    def save_source(self, source: Source, cand: Candidate, *, slug: str | None = None) -> tuple[str, dict[str, Any]]:
        """Keep the raw copy and build the note's source entry; called right before the note is written.

        Saved this late so an interrupted ingest leaves no raw copy that no note cites. `slug`: the file name `declare_filing` chose.
        """
        title = self.raw_title(source, cand)
        author = source.author or current_author()
        # filed again from its raw copy: that copy stands, with its time of arrival
        if source.copy and self.store.reuse_raw(source.copy, source.text, source.external):
            raw, author = source.copy, source.author
        else:
            raw = self.store.save_raw(
                source.text, title=title, resource=source.resource, origin=source.origin, slug=slug, event_at=source.event_at,
                event_day=source.event_day, external=source.external, author=author,
            )
        ref: dict[str, Any] = {"resource": raw, "title": title, "hash": content_hash(source.text)}
        if source.event_at:
            ref["event_at"] = source.event_at
        if source.event_day:
            ref["event_day"] = source.event_day
        if source.external:
            ref["external"] = True
        if author:
            ref["author"] = author
        if source.origin is not None:
            ref["origin"] = source.origin.to_dict()
        ref["steps"] = {"name": self.steps.name, "hash": self.hash}
        return raw, ref


def _later(note: Note, read: Source) -> bool:
    """Whether `note` holds a text that arrived after `read`, which is filed again or was passed by others: by the second in the names of
    the copies."""
    mine = _arrived(read)
    return bool(mine) and any(r[5:20] > mine for r in raw_sources(note.frontmatter))


def _arrived(read: Source) -> str:
    """When a text filed out of its turn arrived ("YYYYMMDD-HHMMSS"); "" for one filed as it comes."""
    return read.copy[5:20] if read.copy else read.arrived or ""  # "/raw/YYYYMMDD-HHMMSS-…"


def _day(arrived: str) -> str:
    return f"{arrived[:4]}-{arrived[4:6]}-{arrived[6:8]}" if arrived else ""


def _earlier(note: Note) -> list[str]:
    """The headings an earlier source of the note left out (its `omitted`)."""
    held = note.frontmatter.get("omitted")
    return [str(h) for h in held] if isinstance(held, list) else []


def _overflow_text(rel: str, overflow: dict[str, float], why: str) -> str:
    """The log line of a note that no new top-level folder was opened for: the root it went to and the probabilities that chose it."""
    if "declared" in overflow:
        where = rel.rpartition("/")[0]
        return f"filed in /{where} (the declared overflow folder): no new top-level folder could be opened ({why})"
    odds = f"p_none {overflow['p_none']}, p_root {overflow['p_root']}" if "p_root" in overflow else "chosen by words, no probabilities"
    return f"filed in /{rel.split('/', 1)[0]} ({odds}): no new top-level folder could be opened ({why})"


def _read(source: Source) -> Source:
    """The source as the steps read it: a spreadsheet sheet by its first rows, the note catalogues it (`sheets.brief`)."""
    text = brief(source.text)
    return source if text is source.text else replace(source, text=text)
