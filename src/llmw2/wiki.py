# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`Wiki`: the one object most users need.

    wiki = Wiki.from_env()                    # OKF_* variables, see .env.example
    wiki.init()
    wiki.ingest(text, title="…", resource="https://…")
    wiki.ingest_file(Path("minutes.pdf").read_bytes(), "minutes.pdf")
    wiki.ingest_file(data, "minutes.pdf", origin=Origin("onedrive", "me", item_id, version=etag))  # unchanged → no model call
    wiki.ingest_many([Item("a.md", text="…"), Item("b.pdf", fetch=read_b)], concurrency=4)   # prepared in parallel, filed in turn
    wiki.origin(key)                          # the latest raw copy cited by a note, and the notes, for one original
    wiki.mark_removed(key)                    # the original is gone at its source; the notes stay
    wiki.purge(key)                           # the original is to be forgotten: its raw copies, archive and notes go for good
    sync(wiki, LocalFolderSource(Path("~/OneDrive")))   # keep the wiki in step with a source
    wiki.ask("…").text
    wiki.create_folder("/", "finance", "Money in and out: budgets, invoices, pricing.")
    wiki.plan([(title, text), …])            # empty wiki: lay out its folders from the documents about to be filed
    wiki.move_note("finance/pricing.md", "/sourcing"); wiki.describe_folder("/finance", "Money in and out.")
    wiki.delete_note("finance/pricing.md"); wiki.delete_folder("/finance"); wiki.clear()
    wiki.audit_routes(0.7, apply=False)       # CROW: notes the classifier would file elsewhere today (no LLM call)
    wiki.taxonomy_health()                    # per folder and month, from log.md: new subfolders and fallbacks per note filed
    wiki.find_note(note_id)                   # a note by its stable `id`
    wiki.usage.to_dict()                      # {"llm": …, "classifier": …, "by_model": …}
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import collections
import concurrent.futures
import contextlib
import contextvars
import errno
import functools
import hashlib
import inspect
import itertools
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, date, datetime
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, ParamSpec, Self, TypeGuard, TypeVar

from llmw2 import filer as _filer
from llmw2.agents import arcs, dates, echo, grouping, lexical, linking, reading, steps_crow
from llmw2.agents.ahead import Answers, Kept, Late, Unanswered
from llmw2.agents.base import Decision
from llmw2.agents.data import Candidate, FolderPlan, Source, SplitPlan
from llmw2.agents.librarian import IngestResult, Librarian, Prepared
from llmw2.agents.prompts import Prompts
from llmw2.agents.researcher import Answer, Researcher
from llmw2.agents.steps import CLASSIC, CROW, StepContext, Steps, check_extract, holding
from llmw2.audit import (
    AUDIT_MIN,
    HEALTH_MAX_SHARE,
    HEALTH_MIN_FILED,
    PLAN_MARK,
    PLAN_MORE_MARK,
    SPLIT_MARK,
    SPLIT_VERB,
    FolderHealth,
    RouteProposal,
    taxonomy_health,
)
from llmw2.batch import BatchReport, Item
from llmw2.bundle import journal as J
from llmw2.bundle import txn
from llmw2.bundle.check import Problem, check
from llmw2.bundle.filelock import FileLock, WaitBudget
from llmw2.bundle.files import clean, html_as_it_was, is_spreadsheet, sheet_sources, title_of
from llmw2.bundle.origin import Origin, OriginRecord, content_hash, format_at, format_day
from llmw2.bundle.proposals import CONFIRMED, DISMISSED, OPEN, Proposal, notes_count, read_proposals, write_proposals
from llmw2.bundle.store import CACHE_FILE, Deleted, LockBusy, WikiStore, authored, current_author, raw_sources
from llmw2.bundle.tree import (
    AS_NOTES,
    CHANGED_BY,
    CHANGES,
    INDEX,
    LOG,
    Folder,
    Note,
    area_of,
    fields_match,
    is_imported,
    note_dir,
    note_sources,
    slugify,
    source_day,
)
from llmw2.config import PROMPT_ROOM, WikiConfig
from llmw2.errors import (
    ConfigError,
    DiskFull,
    FailedBacklog,
    FilerError,
    InputError,
    ModelError,
    NoteChanged,
    ReplyInvalid,
    SpendingCap,
    WikiError,
)
from llmw2.filer import PENDING, PENDING_SUMMARY, Filing, Hub, Pending, Receipt, hub_for, release, sha_key
from llmw2.models.cache import SqliteCache
from llmw2.models.classifier import Classifier
from llmw2.models.embedder import HttpEmbedder
from llmw2.models.llm import LLM, ollama_num_ctx, window_read_chars
from llmw2.models.usage import UsageReport, UsageTracker
from llmw2.passageindex import MAKING_S, Making, Sources
from llmw2.search import VECTORS_FILE, WORDS_ALONE, Embedder, Hit, Hits, NoteSearch, VectorCache
from llmw2.search import Pending as SearchPending
from llmw2.sources.local import LocalFolderSource
from llmw2.sources.sync import files_of, folder_cursors, save_cursor

if TYPE_CHECKING:
    from llmw2.searchindex import Linked

PLAN_DEPTH = 3  # levels `plan` may lay out (and never below max_depth)
SEARCH_PASSAGES = 3_000  # `search_passages`: the characters of the passages of its sources a hit of `search` carries at most
PLAN_OPENING = 220  # characters of each document's opening `plan` reads
PLAN_REPLY_CHARS = 8_000  # about 40 folders, each a path and a one-line description
PLAN_BATCH = 50  # documents per plan: the batch size the plan was measured with
# what `librarian/plan_more` is told about new top-level areas: open (fewer than max_top_folders) or fixed (the limit reached)
PLAN_ROOTS_OPEN = (
    "a new top-level area only for a broad area none of the existing ones\n"
    "covers (never a single client, supplier, project or product: that is a subfolder of the broad area it belongs to), a new"
)
PLAN_ROOTS_FIXED = "The top-level areas are fixed: never propose a new one; put every new folder under the area it belongs to. A new"
COUNT_CHARS = 600  # characters of a document the flat count of a plan reads (`Wiki._count`)
SPLIT_AT = 12  # direct notes that make a folder worth splitting: the structure limit the measures used
SPLIT_REPLY_CHARS = 6_000  # about 3000 tokens: a few subfolders, each with a description and the numbers of its notes

log = logging.getLogger(__name__)

_P = ParamSpec("_P")
_R = TypeVar("_R")


def by_author(method: Callable[_P, _R]) -> Callable[_P, _R]:
    """A method that changes the wiki: the log lines it writes end with ` · by <author>`.

    The author is the call's `author=` keyword, else the `Wiki`'s own; the method declares `author` and this reads it. It
    is set in the context of the call, so threads sharing one `Wiki` (the server's) never mix their authors, and the
    lanes of a batch, which run in a copy of the context, write the batch's. Declared by the caller, not verified.
    """

    @functools.wraps(method)
    def run(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        wiki: Wiki = args[0]  # type: ignore[assignment]
        # the call's own author, else the one already in force (a method calling another), else the Wiki's
        with authored(kwargs.get("author") or current_author() or wiki.author):  # type: ignore[arg-type]
            return method(*args, **kwargs)

    return run


def _origin_of(fm: dict[str, Any]) -> Origin | None:
    """The origin a raw copy's frontmatter names; None for a copy with none, or a broken one (filed as one with none)."""
    try:
        return Origin.from_dict(fm["origin"]) if isinstance(fm.get("origin"), dict) else None
    except InputError:
        return None


def _origin_base(origin: Origin) -> str | None:
    """For a sheet origin ("<id>#<sheet>"), the key of its workbook (`origin` with the id before the last "#")."""
    base_id, sep, _ = origin.id.rpartition("#")
    return replace(origin, id=base_id).key if sep and base_id else None


def _origin_in(origin: Origin | None, keys: Collection[str]) -> bool:
    """Whether `origin`'s key, or its base before the last "#" (a sheet's workbook), is in `keys`."""
    if origin is None or not keys:
        return False
    if origin.key in keys:
        return True
    base = _origin_base(origin)
    return base is not None and base in keys


def _named(item: Item) -> str:
    return item.origin.key if item.origin else item.filename


EXTERNAL_KEY = "external:"  # before the key `remember` is given for an external text
FIELDS_NAMED = 20  # the names of fields a search whose `where` no note meets gives at most
LABELLED_KEY = "fields:"  # the key of a text remembered with `fields` and no key: this and the hash of both
_REMEMBERED = Origin("remember", "", "").key  # "remember::": the origin of what `remember` was given a key for
# what keeps a purge from a step for now: another writer has the wiki, a program holds a file, an interrupted write cannot be undone yet
_NOT_NOW = (LockBusy, PermissionError, txn.RestoreBlocked)


class _NoRoom(Exception):
    """`remember` found no room under the journal's admission lock (another process took the last place): nothing was written."""


def _entry_key(key: str) -> str:
    """The key of an entry of the journal for a key `purge` is given: an origin of `remember` names the key it was remembered with."""
    return key.removeprefix(_REMEMBERED)



def _follow(report: BatchReport, moved: list[tuple[str, str]]) -> None:
    """Point the results of `report` at where `_tidy` moved their notes: `moved` holds (path before, path after), of a
    note or of a folder with all it holds, in the order they moved."""
    for _, result in report.results:
        if not isinstance(result, Exception):
            _repoint(result, moved)


def _repoint(result: IngestResult, moved: list[tuple[str, str]]) -> None:
    """Point `result` (and the sheets it holds) at where its note and the notes it links to went: `moved` holds (path before,
    path after), of a note or of a folder with all it holds, in the order they moved."""

    def follow(path: str) -> str:
        for before, after in moved:
            if path and (path == before or path.startswith(before + "/")):
                path = after + path[len(before) :]
        return path

    for r in [result, *result.parts]:
        if r.note and (note := follow(r.note)) != r.note:
            r.note, r.folder = note, "/" + note.rpartition("/")[0]
        r.related = [follow(p) for p in r.related]


def _as_ingested(fm: dict[str, Any], text: str) -> str:
    """The text of a raw copy as it was ingested. What is read back (`OKFDocument.read`) has no line break at the end if the text had one,
    since the file ends with one either way, and "\\n" where the text had "\\r\\n": of these forms, the one with the hash the copy keeps;
    `text` when none has it (a copy edited by hand, or saved before hashes were kept)."""
    windows = text.replace("\n", "\r\n")
    return next((t for t in (text, f"{text}\n", windows, f"{windows}\r\n") if fm.get("hash") == content_hash(t)), text)


@dataclass(frozen=True)
class _Copy(Item):
    """An item made from a raw copy of a wiki: filed again, its note cites that copy."""

    copy: str = ""  # "/raw/…"
    title: str = ""  # the copy's own, as it was given ("Decision M-04")
    root: Path | None = None  # the wiki it is in
    known: frozenset[str] = frozenset()  # the raw copies `raw_items` read with it


def _as_copy(root: Path, resource: str, fm: dict[str, Any], text: str, known: frozenset[str] = frozenset()) -> _Copy:
    made = _raw_item(fm, text)
    kept = {f.name: getattr(made, f.name) for f in fields(Item)}
    return _Copy(**kept, copy=resource, title=str(fm.get("title") or ""), root=root, known=known)


def _own(item: Item, root: Path) -> TypeGuard[_Copy]:
    """Whether `item` is a raw copy of the wiki at `root`, however its path is written."""
    with contextlib.suppress(OSError):
        return isinstance(item, _Copy) and item.root is not None and os.path.samefile(item.root, root)
    return False


def _filing_order(items: list[Item]) -> list[Item]:
    """The raw copies in the order they arrived (the second of the name, then the order given), then the rest as a batch."""
    copies = sorted((i for i in items if isinstance(i, _Copy)), key=lambda i: i.copy[:20])
    return copies + sorted((i for i in items if not isinstance(i, _Copy)), key=batch_order)


def _raw_item(fm: dict[str, Any], text: str) -> Item:
    """A raw copy as an item to file again: the text as it was ingested, with its title, origin, resource and event time."""
    text = _as_ingested(fm, text)
    filename = f"{str(fm.get('title') or 'untitled').replace('/', ' ')}.md"  # title_of(filename) loses its "-", "_" and "/": `_Copy.title`
    resource = fm.get("resource") if isinstance(fm.get("resource"), str) else None
    event_at = fm.get("event_at") if isinstance(fm.get("event_at"), str) else None
    event_day = fm.get("event_day") if isinstance(fm.get("event_day"), str) else None
    author = fm.get("author") if isinstance(fm.get("author"), str) else None
    return Item(
        filename, text=text, origin=_origin_of(fm), resource=resource, event_at=event_at, event_day=event_day,
        external=fm.get("external") is True, author=author,
    )


_SourceOf = Callable[[StepContext], Source]


def _when(at: datetime | None) -> Callable[[_SourceOf], _SourceOf]:
    """How a source gets the time of the event it tells of, `at`, as `remember` keeps it (`event_at` and `event_day`); none with no
    `at`. `InputError` here, before anything is read, for an `at` with no zone."""
    if at is None:
        return lambda source: source
    event_at, event_day = format_at(at), format_day(at)
    return lambda source: lambda ctx: replace(source(ctx), event_at=event_at, event_day=event_day)


def batch_order(item: Item) -> tuple[bool, str, str]:
    """Oldest original first, those with no date last, then by name: the same batch is always filed the same way."""
    modified = item.origin.modified if item.origin else None
    return modified is None, modified or "", item.filename


@dataclass
class Purged:
    """What `Wiki.purge` removed (or, with `dry_run`, would remove), and what it filed again."""

    notes: list[str] = field(default_factory=list)  # bundle paths of the notes deleted
    sources: list[str] = field(default_factory=list)  # raw copies deleted ("/raw/…"): the origin's, and the old copies of the refiled
    archived: list[str] = field(default_factory=list)  # archived versions deleted ("/.archive/…")
    unlinked: list[str] = field(default_factory=list)  # remaining notes that lost a link to a note deleted
    refiled: list[str] = field(default_factory=list)  # the other documents of the notes deleted, filed again from their raw copies
    filed: list[str] = field(default_factory=list)  # the notes those made or merged into
    log_lines: int = 0  # lines of log.md now saying "[purged]"
    folders: list[str] = field(default_factory=list)  # folders deleted with them ("/…"): made by filing the document, holding nothing else
    # folders that stay although a note of the document was in them: other notes are there, or a person made or described the folder, or an
    # earlier version made it (nothing says it was not a person). Their name or description may have been written from the document:
    # `describe_folder` replaces the description
    described: list[str] = field(default_factory=list)
    # folders that should have gone and could not (another program holds one open, or the system refuses): their files are deleted and
    # they are in no index, but the empty folder stays, and its name may be words of the document: delete it by hand
    left: list[str] = field(default_factory=list)
    # folders where the log and the images of an interrupted write are kept, as it could not be undone whole (`check` names them): they may
    # hold the text of a note deleted, and what a person needs to put others right, so they stay: look at them, then delete them by hand
    aside: list[str] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)  # (document, message) of those that could not be filed again
    stopped: str | None = None  # why filing them again ended before the last (a model failing); None when it ran to the end
    log_rewritten: bool = False  # log.md was written whole: a line was too short to be overwritten in place (it costs the whole file)
    entries: int = 0  # entries of the journal (`remember`) forgotten (with "files" pending: to be forgotten by whoever completes it)
    # what still holds some of it, to be emptied later (see `purge`): "files" (another writer held the wiki for all the wait, or what `held`
    # says: nothing was deleted yet, only the tombstone is written), "undo" (the undo log is not zeroed yet, or the file of conflicts may
    # still name a note), "journal" (the filer that holds the lease finishes), "index" (a reader or a writer of another process held the
    # index or the vectors: the next look empties it); [] when the text is in no file of the wiki, but for those of `aside`
    pending: list[str] = field(default_factory=list)
    held: str | None = None  # why "files" or "undo" cannot be done yet and what to do, when it is not that another writer has the wiki

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Planned:
    """A window of `ingest_many` read and planned, waiting to be filed."""

    reads: list[Read | Exception] = field(default_factory=list)  # CROW: what the read phase found, per item
    single: int | None = None  # the one document of the window to file, when there is just one
    placed: dict[int, str] = field(default_factory=dict)  # the batch plan's groups: item -> the folder (label) its note goes to
    fixed: bool = False  # a rebuild: the folders are the ones there are (see `StepContext.fixed`), and nothing splits


@dataclass
class Read:
    """A source read and checked for "unchanged", waiting to be summarized: the first half of preparing a document."""

    librarian: Librarian
    usage: UsageReport  # what reading it cost (an extract that asks a model)
    source: Source | None = None  # None when `known`
    known: IngestResult | None = None  # the origin is already filed with this content or version
    spilled: Path | None = None  # the file holding the source's whole text, when `source.text` is only its opening (`_spill`)


class Wiki:
    _client_filing = False  # True in `memory.ClientFiling`, which files the journal with the client's models (`_file`)
    _unanswered = False  # True in `Memory.writer`, whose models nobody answers: it files nothing, not even what a purge files again

    def __init__(
        self,
        cfg: WikiConfig,
        *,
        llm: LLM | None = None,
        classifier: Classifier | None = None,
        steps: Steps | None = None,
        author: str | None = None,
        embedder: Embedder | None = None,
        redact: Callable[[str], str] | None = None,
    ) -> None:
        """Models are built from `cfg` unless given; given ones must share one UsageTracker.

        Without `steps`, `cfg.mode` picks CLASSIC or CROW (it also decides whether the classifier is built).

        `author` is who the changes are made for: every log line a changing method writes ends with ` · by <author>`.
        A method's own `author=` wins. Declared, not verified. None writes the log as it always was.

        `embedder` (texts -> one vector each) is yours, and `search` and, in CROW mode, `ask` (which finds its notes with
        the search) call it. Without it, the one that `cfg.embedder` describes (`OKF_EMBEDDER_*`) is built; with neither,
        the search is BM25 alone.

        `redact` (text -> text) is yours: the texts the wiki derives from a document and repeats outside the note's body go
        through it before they are written: a note's title and summary (so also its file name, the lines of the indexes,
        of the See-also lists and of the log), and the names and descriptions of the folders it makes. The body of a note is
        never passed to it, nor are the texts a person gives (`create_folder`, `describe_folder`, `propose_area`). A
        redactor that raises stops the filing. Without it, nothing changes.
        """
        self.cfg = cfg
        self.redact = redact
        self.author = author
        self.steps = steps or (CROW if cfg.mode == "crow" else CLASSIC)
        self.tracker = llm.usage if llm else classifier.usage if classifier else UsageTracker(cfg.usage_log)
        if classifier is not None and classifier.usage is not self.tracker:
            raise ValueError("the llm and the classifier must record into the same UsageTracker")
        J.check_format(cfg.bundle)  # a folder in a newer format than this version knows is not opened (BundleFormatError)
        self.store = WikiStore(cfg.bundle, actor=cfg.actor)
        if cfg.link_scope != "wiki":  # code links nothing in a closed area, but a move does not take away the links it has
            place = area_of if cfg.link_scope == "root" else note_dir
            self.store.link_reach = lambda a, b: place(a.rel) == place(b.rel)
        self.prompts = Prompts(cfg.prompts_dir)
        self.llm = llm or LLM(cfg.llm, self.tracker)
        if llm is None and cfg.window_tokens is None and (num_ctx := ollama_num_ctx(cfg)):
            # a prompt over Ollama's window loses its start in silence: the answer's prompt is kept within it (`StepContext.window`)
            cfg._window_tokens = (cfg.llm.provider, cfg.llm.model, num_ctx)
            if cfg.llm.read_chars is None:
                cfg._window_chars = (cfg.llm.provider, cfg.llm.model, window_read_chars(cfg, num_ctx))
        self.classifier = classifier
        self._embedder: HttpEmbedder | None = None  # the one built from the settings, closed with the wiki
        if embedder is None and cfg.embedder.enabled:
            embedder = self._embedder = HttpEmbedder(cfg.embedder, self.tracker)
        model = cfg.embedder.model or "" if self._embedder is not None else ""  # a callable's model is not known
        from llmw2.searchindex import INDEX_FILE, SearchIndex  # not with the package: `import llmw2` stays light

        self._search = NoteSearch(
            VectorCache(cfg.bundle / VECTORS_FILE),
            embedder,
            model,
            SearchIndex(cfg.bundle / INDEX_FILE),
            query_prefix=cfg.embedder.query_prefix,
            document_prefix=cfg.embedder.document_prefix,
            fusion=cfg.embedder.fusion,
        )
        # what a section of this process writes goes into the search index before the call returns (and before the journal is told)
        self._sources = Sources(self.store.root)  # `answer_sources`, `search_passages`: the passages of the raw copies, on disk
        self._sources_owned = True  # False once borrowed (`_borrow_sources`): owner closes `_sources` and clears `_lexical`
        self._lexical = lexical.Bm25Cache()  # incremental BM25 index for CROW's `_closest`
        self._raw_days: dict[str, str | None] = {}  # event day of a raw copy ("/raw/…"), cached for `search` and MCP `read_note`
        self.store.on_written = self._written
        self._preparing = threading.BoundedSemaphore(cfg.concurrency)
        self._hub: Hub | None = None  # the journal of this bundle in this process, taken by the first `remember`, `status` or `drain`
        self._hub_lock = threading.Lock()  # threads that first use the wiki together take one reference to the hub, not one each
        self._closed = False
        self._filer_stopped = False  # `_stop_filer` was called: a `remember` here writes the entry and does not start a filer
        self._inited = False
        if cfg.mode == "crow" and classifier is None:
            cache = SqliteCache(cfg.bundle / CACHE_FILE) if cfg.classifier.cache else None
            self.classifier = Classifier(cfg.classifier, self.tracker, cache=cache)

    def _written(self, written: list[str] | None) -> None:
        """What a section of this process wrote: drop from the lexical index and update the search and passages' indexes before
        the call returns (and before the journal is told)."""
        if written is None:
            self._lexical.prune(())
            self._raw_days.clear()
        else:
            self._lexical.drop(written)
        self._search.written(self.store, written)
        if self.cfg.answer_sources or self.cfg.search_passages:  # with neither, the passages' index is never made
            self._sources.written(self.store, written)

    def close(self) -> None:
        """Stop the filer of this wiki (the section it is in is let to end; an entry it is still preparing, before the wiki's lock, is
        not waited for and nothing of it is written: the queue is not emptied, what is queued is filed by the next wiki or process that
        drains), complete the tombstones left open in the journal when this process can take the lease (what a delete or a purge of a
        process with no filer leaves to it: the seal and the reuse of the segments), refuse new entries, and release the models'
        connections (a model passed in is closed only if it made its own client). Can be called again."""
        if self._closed:
            return
        self._closed = True
        self._stop_filer()
        if self._hub is not None:
            with contextlib.suppress(Exception):  # what is left is completed by the next holder of the lease
                self._finish_journal()
            with self._hub_lock:
                hub, self._hub = self._hub, None
            if hub is not None:
                release(hub)
        self._search.close()
        if self._sources_owned:
            self._lexical.prune(())
            self._sources.close()
        self.llm.close()
        if self.classifier is not None:
            self.classifier.close()
        if self._embedder is not None:
            self._embedder.close()

    def _borrow_sources(self, owner: Wiki) -> None:
        """Read and keep in step the passages' index, parsed notes and lexical index of `owner` instead of this wiki's own
        (`memory.with_client`: none is rebuilt for each job); `close` leaves them to `owner`, which holds and closes them."""
        self._sources.close()
        self._sources = owner._sources
        self._sources_owned = False
        self.store.borrow_parsed(owner.store)
        self._lexical = owner._lexical

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _redacted(self, text: str) -> str:
        return self.redact(text) if self.redact is not None else text

    @classmethod
    def from_env(cls, **overrides: Any) -> Wiki:
        """The wiki of the OKF_* variables; `steps`, `author` and `redact` are those of `Wiki`, any other name a setting."""
        given = {name: overrides.pop(name) for name in ("steps", "author", "redact") if name in overrides}
        return cls(WikiConfig.from_env(**overrides), **given)

    def librarian(self, *, fixed: bool = False) -> Librarian:
        """A fresh Librarian for one ingest, running this wiki's steps; `fixed` for a rebuild (`StepContext.fixed`)."""
        return Librarian(
            self.store,
            self.llm,
            self.prompts,
            self.cfg,
            self.steps,
            self.classifier,
            fixed=fixed,
            redact=self.redact,
            lexical_index=self._lexical,
        )

    def researcher(self) -> Researcher:
        """A fresh Researcher for one question, running this wiki's steps."""
        return Researcher(
            self.store, self.llm, self.prompts, self.cfg, self.steps, self.classifier, self._search, self._sources, self.redact
        )

    def init(self) -> None:
        self.store.init()

    # -- remember: keep now, file in the background ---------------------------------------------------------------

    def _journal(self) -> Hub:
        hub = self._hub
        if hub is None:
            with self._hub_lock:
                if self._hub is None:
                    self._hub = hub_for(self.cfg.bundle)
                hub = self._hub
        return hub

    def _start_filer(self) -> None:
        """Start the thread that files the entries (a no-op if this process has one, or if `_stop_filer` was called)."""
        if not self._closed and not self._filer_stopped:
            self._journal().start_filer(self)

    def _stop_filer(self) -> None:
        """Stop this wiki's filer thread and wait for the section it is in; the server calls it on the wiki it replaces, so that the
        lease and the models of the old settings are let go. A `remember` on this wiki afterwards writes the entry and files nothing."""
        self._filer_stopped = True
        if self._hub is not None:
            self._hub.stop_filer(self)

    def _recover(self) -> txn.Restored:
        """Undo a filing a process died in, and write the `F` record it owed (the filer does it as it starts)."""
        return self.store.recover()

    def remember(
        self,
        text: str,
        *,
        title: str | None = None,
        key: str | None = None,
        fields: dict[str, Any] | None = None,
        author: str | None = None,
        at: datetime | None = None,
        external: bool = False,
        timeout: float | None = _filer.REMEMBER_WAIT,
    ) -> Receipt:
        """Keep a text now and file it in the background; returns when the entry is on the disk, before any model is called: from then on
        it is saved (`search` finds it as `pending:<id>`, in any process and after a restart), and it is filed (in its note) later, when
        the receipt's `state` says "filed".

        `key` names the memory: a new text for it is a new version of it. The same key with the same text is a retry (the receipt of
        the first is returned, nothing is written) while that text is the key's last version, or when `at` is the one given the first
        time and the journal still holds that first entry; else it is a new version: after A and then B, A again puts A back. So a retry
        that arrives after a later version of its key is taken as a new version with no `at`, and also with it once the journal has
        reused the segment of the first entry: do not send again a call that returned. Without a `key` it is the
        hash of the text, so that a retry of the same
        text is the same memory (with `fields`, the hash of both: the same text with other fields is another memory); a caller that wants
        a memory for every observation of the same text gives a `key` with the time in it.
        The duplicate of an entry is known when it is acknowledged among the entries this process has read of the journal; between
        processes it is known when it is filed (`Receipt.wait()` gives action "unchanged" and the note that holds the text).

        `at` is when the thing the text tells of happened (a datetime with a time zone, `InputError` without): it is kept in the raw
        copy as `event_at`, in UTC with microseconds, and its day where it happened (its own time zone) as `event_day`, which the
        passages of an answer name; it does not change the text's hash. The same text
        with another `at` is unchanged (no model is called): the new time is in the `F` record of its entry and in a "Seen again" line
        of the log.

        `external` declares that the user neither said nor wrote the text (a page, a mail, the output of a tool): the wiki cannot tell by
        itself, whoever calls it can. An external text never changes the title, summary, body or sources of a note that is not external: it
        is not merged into one, does not supersede one and adds no link to one (a folder that splits may still move a note, and its links
        follow). It makes, or updates, a note of its own, found and cited as any other and marked wherever it is read (`Note.external`,
        `Answer.external`, `Hit.external`). A model reads that mark, and may still believe the text. Its `key` gets the prefix
        "external:", so it is no new version of a memory of the user's (the receipt says the key). The same text given later without
        `external` is filed as the user's.

        The queue limit (`QUEUE_LIMIT`) counts the entries that are open and the ones given up (X, after three failures that belong to the
        entry): those are never filed again, so a system with no operator whose entries keep failing ends with a full queue and a memory
        that refuses new entries (`FailedBacklog`, a `QueueFull`; nothing is dropped silently). `purge("pending:<id>")` (or MCP `forget`
        with the id) removes one of them alone, and `status()` warns as they accumulate and names the first five. Entries open or given up
        that hold more than half a segment of text (8 MiB at 16 MiB segments) stop the reuse of the journal behind them (`status` and
        `check` say so) until it is done.

        `timeout` bounds the wait for room when the queue is full: `REMEMBER_WAIT` (0.2 s) by default, None to wait as long as entries are
        being filed. Then `QueueFull`: NOT saved, nothing written, with `queue`, `queue_limit`, `oldest_s` and `retry_after_s`. The room
        is checked and the entry written under the journal's admission lock, so the limits hold against every process. A writer that keeps
        `QUEUE_LIMIT // 8` entries of its own waiting does not get the last `QUEUE_LIMIT // 8` places (`filer.places`): they are kept for
        writers that keep few, so that a busy job, or several, never leaves a person with a full queue. A writer is a process, and in it
        its declared author (`author`, else the one in force for the call, as `X-Author` or the MCP client's name set it, else the
        Wiki's); the calls of a process that name none are one writer. A purge is never
        held by a full queue. `DiskFull` when the disk has less than the reserve filing needs. `InputError` for an empty text, a `fields`
        that is not JSON, an `at` with no zone."""
        if self._closed:
            raise WikiError("this wiki is closed")
        if not isinstance(text, str) or not text.strip():
            raise InputError("nothing to remember: the text is empty")
        text = clean(text)
        fields = dict(fields or {})
        try:
            said = json.loads(json.dumps(fields))
        except (TypeError, ValueError) as e:
            raise InputError(f"`fields` must be JSON: {e}") from e
        if key is None and said:  # the same text with other labels is another memory: taken for a retry, its labels would be lost
            key = LABELLED_KEY + sha_key(json.dumps([said, text], sort_keys=True)).removeprefix(_filer.TEXT_KEY)
        if key is not None and (not isinstance(key, str) or not key.strip()):
            raise InputError("`key` is a non-empty string")
        if key is not None and external != key.startswith(EXTERNAL_KEY):
            if not external:
                raise InputError(f"a key that starts with {EXTERNAL_KEY!r} is for a text given with external=True")
            key = EXTERNAL_KEY + key
        event_at = format_at(at) if at is not None else None
        event_day = format_day(at) if at is not None else None
        limit = self._journal().journal.segment_size // 2
        text_key = key if key is not None else sha_key(text)
        origin = Origin("remember", "", key).to_dict() if key is not None else None
        who = author or current_author() or self.author or ""
        size = J.entry_size(
            text, key=text_key, hash=content_hash(text), title=title, origin=origin, fields=fields, author=who, event_at=event_at,
            event_day=event_day, external=external, state={"new": True},
        )
        cost = Hub.entry_cost(size)  # the record as it will be written: text, title, fields, all of it
        if cost > limit:  # before anything is written: the journal keeps at most half a segment of live backlog
            raise InputError(
                f"the entry weighs {cost} bytes with its title and fields; the journal takes at most {limit} bytes (half a segment) of "
                "entries not done: give a document as a file (`ingest_file`, `remember_file`), which does not go through the journal, or "
                "in parts"
            )
        self._require_classifier()
        if not self._inited:
            self.store.init()
            self._inited = True
        hub = self._journal()
        name = who
        digest = content_hash(text)
        sig = (text_key, digest, event_at, external)
        deadline = None if timeout is None else time.monotonic() + timeout
        stalled = time.monotonic()
        closed = hub.closed_total

        def room() -> bool:
            failed = hub.failed_count()
            opened_bytes, given_bytes = hub.backlog_bytes()
            if failed >= _filer.QUEUE_LIMIT or given_bytes + cost > limit:
                # the entries given up fill the queue (in number or in bytes): waiting brings no room, and nothing is dropped silently
                raise FailedBacklog(
                    f"NOT saved: nothing was written. {failed} entries were given up ({given_bytes} bytes) and fill the queue; their "
                    "text stays in the journal; status() names the first five, and purge(\"pending:<id>\"), or forget with the id, takes "
                    "one out",
                    queue=hub.open_n + failed,
                    queue_limit=_filer.QUEUE_LIMIT,
                )
            return hub.open_n + failed < _filer.places(hub.own_open(name)) and opened_bytes + given_bytes + cost <= limit

        ident = secrets.token_hex(8)  # the entry's id: counted among this process's own entries as it is admitted
        busy = False  # the last attempt found the journal's admission held for the whole of its wait

        def check_room() -> None:
            # Under the journal's admission lock, which only the entries of `remember` take, the room is checked again against the tail,
            # so that callers of several processes never pass the check together; the filer's records never wait for it. No read when the
            # shared tail hint says nothing was written since this process's, or so little that there is room even if all of it were new
            # entries (a burst far from the limit); else the journal is read to its tail first (a writer the hint does not show is read
            # at its next look).
            if hub.journal.at_tail(hub.pos):
                if not room():
                    raise _NoRoom
                return
            grown = hub.journal.grown_since(hub.pos)
            if grown is not None:
                records, size = grown
                failed = hub.failed_count()
                opened_bytes, given_bytes = hub.backlog_bytes()
                if (
                    hub.open_n + failed + records < _filer.places(hub.own_open(name))
                    and opened_bytes + given_bytes + size + records * _filer.ENTRY_OVERHEAD + cost <= limit
                ):
                    return
            hub.refresh()
            if not room():
                raise _NoRoom

        def admit() -> None:
            check_room()
            hub.mine[ident] = name

        # the filer is told whose models to use before the entry is written: a filer of another wiki of this process, idle, that reads
        # the journal meanwhile would otherwise file it with that wiki's models
        self._start_filer()
        while True:
            word = hub.journal.tail_word()  # before the read: a move after it wakes the wait below
            hub.refresh()
            known = hub.find(sig)
            # the key got another text since: this one again is a new version of it, not a retry
            if known is not None and key is not None and event_at is None and hub.superseded(known, aside=True):
                known = None
            if known is not None:
                self._start_filer()
                return Receipt(known.id, known.key, known.at, known.event_at, hub)
            if room():
                if hub.disk_free() < _filer.DISK_RESERVE:
                    raise DiskFull(f"less than {_filer.DISK_RESERVE >> 20} MiB free on the disk of the wiki: nothing was kept")
                if not hub.prepared:
                    hub.journal.prepare_async()
                    hub.prepared = True
                stamp = format_at(datetime.now(UTC))
                try:
                    ref = hub.journal.append_entry(
                        text,
                        key=text_key,
                        hash=digest,
                        title=title,
                        origin=origin,
                        fields=fields,
                        author=name,
                        at=stamp,
                        event_at=event_at,
                        event_day=event_day,
                        external=external,
                        id=ident,
                        state={"new": True},  # written here, not a copy (`Hub._place`)
                        admit=admit,
                        admit_wait=None if deadline is None else max(0.0, deadline - time.monotonic()) + _filer.ADMIT_MARGIN,
                    )
                except J.AdmitBusy:
                    busy = True  # the admission was held all along by other writers: nothing written, a refusal at the deadline
                except _NoRoom:
                    pass  # another process took the last place since: waited for as a full queue
                except OSError as e:
                    hub.mine.pop(ident, None)
                    if isinstance(e, DiskFull) or e.errno == errno.ENOSPC:
                        raise DiskFull(f"the disk of the wiki is full: nothing was kept ({e})") from e
                    raise
                else:
                    self._start_filer()
                    hub.notify()
                    return Receipt(ref.id, text_key, stamp, event_at, hub, (ref.seg, ref.end))
            self._start_filer()
            if hub.closed_total != closed:
                closed, stalled = hub.closed_total, time.monotonic()
            nobody = time.monotonic() - stalled >= _filer.STALL and (
                hub.nobody_files() or (hub.filer is not None and hub.filer.state == "error")
            )  # a filer that is slow is not a stall
            if nobody:
                raise hub.queue_full("stall", limit=_filer.QUEUE_LIMIT)
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                taken = hub.open_n + hub.failed_count()
                share = _filer.places(hub.own_open(name)) <= taken < _filer.QUEUE_LIMIT  # room there is, not for a writer keeping this many
                why = "busy" if busy and taken < _filer.places(hub.own_open(name)) else ("share" if share else "full")
                raise hub.queue_full(why, limit=_filer.QUEUE_LIMIT, writer=name)
            hub.wait_moved(_filer.HINT_LOOK if left is None else min(left, _filer.HINT_LOOK), word)

    def drain(self, timeout: float | None = None) -> None:
        """Return when every entry written before the call (by any process) is done: filed, and its folder split if it had to be.

        Starts the filer of this process if nobody files. `TimeoutError` after `timeout` seconds (nothing is lost: what is queued stays);
        `FilerError` for the first error of an attempt made meanwhile, for an entry that was given up, or when nobody can file (this wiki
        was closed or its filer stopped, and no other process holds the lease)."""
        if self._closed:
            raise FilerError("this wiki is closed")
        hub = self._journal()
        hub.refresh()
        self._stuck(hub)
        wanted = [e.id for e in hub.open_entries()]
        if not wanted:
            return
        self._start_filer()
        errors_at = hub.error_seq
        deadline = None if timeout is None else time.monotonic() + timeout
        if hub.filer is not None:
            hub.filer.kick()
        while True:
            hub.refresh()
            self._stuck(hub)
            left = [hub.entries[i] for i in wanted if i in hub.entries and not hub.entries[i].closed]
            gave_up = [e for i in wanted if (e := hub.entries.get(i)) is not None and e.failed is not None and not e.secret]
            if gave_up:
                raise FilerError(f"entry {gave_up[0].id} was given up: {gave_up[0].failed}")
            if not left:
                return
            if hub.error_seq != errors_at:
                raise FilerError(f"filing failed: {hub.last_error}")
            if hub.nobody_files():
                if self._filer_stopped or self._closed:
                    raise FilerError("no filer is running: this wiki's filer was stopped")
                self._start_filer()
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"{len(left)} entries are not done yet")
            with hub.cond:
                hub.cond.wait(_filer.IDLE_POLL if deadline is None else max(0.0, min(_filer.IDLE_POLL, deadline - time.monotonic())))

    @staticmethod
    def _stuck(hub: Hub) -> None:
        """The journal stops at bytes that are not a valid record (a fault, or a record being written by another process, which a
        short wait tells apart): what lies past them is not read, so a drain cannot say it is done."""
        for _ in range(10):
            if hub.journal.stuck is None:
                return
            time.sleep(0.03)
            hub.refresh()
        if hub.journal.stuck is not None:
            seg, at = hub.journal.stuck
            raise FilerError(f"the journal cannot be read past byte {at} of segment {seg}: entries after it are not seen; see check()")

    def status(self) -> dict[str, Any]:
        """Where the queue is, as a dict of JSON values with these keys: `queue` (entries not done), `queue_limit`, `filing` (the id the
        filer of this process is on, or None), `failed` (entries given up), `oldest_s` (age of the oldest entry not done, or None),
        `filer` ("running", "idle", "error" for this process's filer; "other" when another process holds the lease; "none"),
        `last_error`, `journal_bytes`, `disk_free` and `warnings` (a list of sentences; among them, the notes of the filings this process
        has read that the limit on top-level folders sent to an existing root, and, while the search index is being built, how far it
        got). It reads what is new in the journal and nothing else (of the search index, one row and the 16 bytes of its build's
        lease): it does not take the append lock, does not read the journal from its start and does not run `check()`, and its time
        does not grow with the notes."""
        from llmw2.searchindex import build_state

        hub = self._journal()
        out = _filer.status(hub, self.cfg.bundle)
        path = self._search.index.path
        if path is not None and (building := build_state(path)) is not None:
            out["warnings"].append(building)
        if self._search.embedder_error:
            out["warnings"].append(f"{WORDS_ALONE}, and a search asks it again a minute after it failed: {self._search.embedder_error}")
        return out

    def receipt(self, ident: str) -> Receipt | None:
        """The receipt of the entry `remember` gave this id (`Receipt.id`), as this process reads the journal; None for an id the journal
        does not hold: never written, or done and gone from it since (the `key` of its receipt still names the memory, for `purge`). A
        wiki with no journal makes none."""
        if self._hub is None and not (self.cfg.bundle / J.JOURNAL_DIR).is_dir():
            return None
        hub = self._journal()
        hub.refresh()
        e = hub.entries.get(ident)
        return Receipt(e.id, e.key, e.at, e.event_at, hub) if e is not None and e.forget is None else None

    # -- the filer's side ------------------------------------------------------------------------------------------------

    def _work_on(self, entry: _filer.Entry, filer: _filer.Filer) -> None:
        """File one entry of the journal as `ingest` would (the same steps, the same order), then the split, then tell the journal."""
        with authored(entry.author or self.author):
            if entry.filed is None:
                # an earlier attempt may have committed and failed to say so: recovery writes its `F` record; look again before filing
                self.store.recover()
                filer.hub.refresh()
                entry = filer.hub.entries.get(entry.id, entry)
                if entry.closed:
                    return
            if entry.filed is None:
                try:
                    result = self._file_entry(entry, filer.hub)
                except _filer.Forgotten:
                    return  # a purge took it out meanwhile: its section wrote nothing, and the tombstone closed it
            else:  # filed before a crash, the split and `D` to do
                f = entry.filed
                result = IngestResult(
                    "unchanged" if f.get("action") == "unchanged" else "created",
                    str(f.get("note", "")),
                    str(f.get("title", "")),
                    str(f.get("folder", "/")),
                    list(f.get("created_folders") or []),
                    list(f.get("related") or []),
                    [],
                    note_id=str(f.get("note_id") or ""),
                )
            filed_in = result.note
            # a split that moved the note before a crash lost its `D` record: the id finds where the note went
            gone = bool(filed_in and result.note_id and not (self.store.root / filed_in).is_file())
            if gone and (found := self.find_note(result.note_id)) is not None:
                result.note, result.folder = found.rel, found.folder.label if found.folder else "/"
            self._split(result)
        # the split may have moved the note: the `D` record says where it is now, as the receipt reads it
        filer.done(entry, {"note": result.note, "folder": result.folder} if result.note != filed_in else None)

    def _file_entry(self, entry: _filer.Entry, hub: Hub) -> IngestResult:
        origin = Origin.from_dict(entry.origin) if entry.origin else None
        filing = Filing(entry, hub)
        filer = hub.filer if hub.filer is threading.current_thread() else None
        ahead = filer.prepared(entry) if filer is not None else None  # its model calls, made while the entries before it were filed
        seen = self.store.seen_text(entry.text) if origin is None else None  # before a model is called
        if seen is not None and not entry.external and self.store.read(seen[0]).external:
            seen = None  # known only as an external text: the user says it now, and it gets a note that is not
        if seen is not None:
            if ahead is not None:
                ahead.cancel()
            return self._settle(self._known(seen[0]), filing, seen[1])
        with filer.preparing_phase() if filer is not None else contextlib.nullcontext():
            # a close meanwhile does not wait for it (`Stopped`: nothing of the entry is written)
            ready = ahead.result() if ahead is not None else self._prepare_entry(entry)
            if isinstance(ready, IngestResult) and ahead is not None:
                ready = self._prepare_entry(entry)  # "unchanged" was said before the entries in front of it were filed: look again
        if isinstance(ready, IngestResult):
            return self._settle(ready, filing, self._raw_of(origin))
        ready.source.arrived = entry.aside
        return self._file(ready, filing=filing)

    def _prepare_entry(self, entry: _filer.Entry) -> Prepared | IngestResult:
        """The model calls of an entry before the wiki's lock (`_prepare`), under its author, at most `cfg.concurrency` at once in the
        process: by the filer for the entry it files, or ahead, in a thread of its own, for the ones that follow (`Filer._prefetch`).
        Files nothing; the one write is `_adopt`, which gives a raw copy saved without an origin its origin."""
        origin = Origin.from_dict(entry.origin) if entry.origin else None
        text, title, fields, event_at = entry.text, entry.title or None, dict(entry.fields), entry.event_at

        def source(ctx: StepContext) -> Source:
            return Source(text, title, None, origin, fields, event_at=event_at, event_day=entry.event_day, external=entry.external)

        with authored(entry.author or self.author), holding(self._preparing):
            return self._prepare(source)

    def _known(self, note_rel: str) -> IngestResult:
        note = self.store.read(note_rel) if note_rel else None
        title, note_id = (note.title, note.id or "") if note is not None else ("", "")
        return IngestResult("unchanged", note_rel, title, "/" + note_rel.rpartition("/")[0], [], [], [], UsageReport(), note_id=note_id)

    def _raw_of(self, origin: Origin | None) -> str | None:
        record = self.store.find_origin(origin.key) if origin is not None else None
        return record.raw if record is not None else None

    def _settle(self, known: IngestResult, filing: Filing, raw: str | None) -> IngestResult:
        """An entry whose text the wiki holds already: nothing is filed; the journal is told, with a section of its own so that the `F`
        record has the same durability as for a note that was made."""
        done: list[dict[str, Any]] = []
        with self.store.lock(id=filing.entry.id, after_commit=lambda: filing.put(done[0])):
            filing.check()
            done.append(self._seen_again(known, filing, raw))
        return known

    def _seen_again(self, known: IngestResult, filing: Filing, raw: str | None) -> dict[str, Any]:
        """The lock is held: the `F` record of an entry that turned out to be unchanged. If it came with an `at` the first copy does not
        have, the log says the text was seen again then (the raw copy keeps the first time)."""
        event_at = filing.entry.event_at
        if event_at and known.note and raw and self.store.raw_event_at(raw) != event_at:
            self.store.append_log("Seen again", f"at {event_at}", known.note, known.title)
        record = _filer.frecord(known, filing, [])
        if (section := txn.current()) is not None:
            section.set_result(record)
        return record

    # -- ingest ------------------------------------------------------------------------------------------------------------

    @by_author
    def ingest(
        self,
        text: str,
        *,
        title: str | None = None,
        resource: str | None = None,
        origin: Origin | None = None,
        fields: dict[str, Any] | None = None,
        author: str | None = None,
        at: datetime | None = None,
        external: bool = False,
    ) -> IngestResult:
        """File a text. With an `origin` already ingested with the same hash or version, nothing is done.

        That case returns action "unchanged" (no model call, no file written) with the note that cites the copy, and an `at` is not
        kept. `at` is when the thing the text tells of happened, kept in the raw copy as `remember` keeps it (`event_at`, `event_day`).
        `external`: the user neither said nor wrote it, as in `remember`.
        `fields` is user data the steps may read (`ctx.source.fields`). Called from several threads, up to `cfg.concurrency`
        of them read and summarize at once and the rest wait; filing is one at a time, under the bundle's lock.

        In CROW mode, a document that makes a folder hold `SPLIT_AT` direct notes or more (and a new multiple of it
        since the last attempt) is followed by one attempt to split that folder (see `_split`).
        """
        given = Source(clean(text), title, resource, origin, dict(fields or {}), external=external)
        return self._ingest(_when(at)(lambda ctx: self._not_purged(given)))

    @by_author
    def ingest_file(
        self,
        data: bytes,
        filename: str,
        *,
        resource: str | None = None,
        origin: Origin | None = None,
        fields: dict[str, Any] | None = None,
        author: str | None = None,
        at: datetime | None = None,
        external: bool = False,
    ) -> IngestResult:
        """Ingest a file (see `files.READABLE` for the types the default `extract` step reads); its name is the title. `at` and
        `external` as in `ingest` (every sheet of a spreadsheet gets them).

        A spreadsheet gives one note per sheet: the result is the first sheet's, the others are in its `parts`.
        """
        when = _when(at)
        item = Item(filename, data=data, resource=resource, origin=origin, fields=dict(fields or {}), external=external)
        items = self._sheet_items(item)
        if items == [item]:
            return self._ingest(when(self._source_of(item)))
        results: list[IngestResult] = []
        for one in items:  # the split after a sheet may move the notes of the sheets before it
            results.append(self._ingest(when(self._source_of(one)), results))
        self._after_sheets(item, items, results)
        first = results[0]
        first.parts = results[1:]
        return first

    @by_author
    def ingest_many(
        self,
        items: Iterable[Item],
        *,
        concurrency: int | None = None,
        on_result: Callable[[Item, IngestResult | Exception], None] | None = None,
        plan: bool = True,
        author: str | None = None,
    ) -> BatchReport:
        """File a batch: up to `concurrency` documents (default `cfg.concurrency`) are prepared at once, and filed in turn.

        Items go in order of their origin's `modified` (those without one last), then filename, and are taken in windows
        of `PLAN_BATCH` of them in that order. A window goes through these phases, the next one starting when it is filed:

        1. read: each document is fetched and extracted, and checked for "unchanged", on worker threads (in classic
           mode this is part of preparing it);
        2. plan (CROW only): when two or more documents of the window are to be filed, `plan` lays out the folders they
           need, from their titles and openings (an empty wiki gets its folders; any other, the new ones it needs). With
           `cfg.plan` set to "groups" on a wiki that had no folders when the batch began, `plan_groups` plans every window
           instead, with no model call. A plan that fails (a model error, a reply that is no plan) is logged
           as a warning and the window goes on with the folders there are;
        3. prepare: each is summarized, on worker threads;
        4. file: one document at a time in that order, under the lock, so the wiki is what `ingest_file` called in turn
           would make of it. At most `concurrency` documents are being prepared or wait to be filed.

        In CROW mode, with more than one window and no group plan, the phases go in two rounds: every window is read and
        planned first (1, 2), and only then are they prepared and filed (3, 4), on the folders of all the plans, so a
        document is routed among the folders the whole batch needs and not only among those the windows before it made.
        No note exists yet when a plan is made, so it is shown how full each folder would be: the folder BM25 ranks first
        for each document of the windows already planned (`_count`; no model is asked). The documents read stay in memory
        until their window is filed, but their text, which waits in files of a temporary folder (`_spill`). A batch that
        stops (a spending cap, a failing model) leaves the notes filed so far with their folders; the next run plans the
        documents it is given, on that tree. However a batch ends, it takes back the folders of its plans that are still
        empty, the deepest first (`_drop_empty`). A CROW batch that finished then tidies those folders (`_tidy`): one with
        a single note and no subfolder gives the note to the folder above, and a top-level one with a single subfolder
        and no note of its own takes the subfolder's contents; a stopped batch does not, as the next run plans on its tree.
        With `plan` False no plan is made (`rebuild`): the documents go in the folders there are.

        A window with one document to file (the others "unchanged") makes no plan: it goes as `ingest_file` would, with
        the attempt to split its folder. A window of several never splits.

        An item that cannot be read (InputError), or whose model replies stay unusable after the retry (ReplyInvalid:
        invalid JSON, no content), is a result and the batch goes on; two ReplyInvalid in a row, in filing order, are the
        model's fault, not the documents', and stop the batch as below. Any other failure to prepare one (an endpoint
        that keeps failing, a step that returns what it should not) starts no new item: those in flight finish, the
        documents before the failed one are filed, and everything from it on is in `not_done` with `stopped` saying
        why. A failure while filing stops at once, the same way. `on_result` is called after each item is filed or fails.

        The batch is one session of the store (`WikiStore.session`): the tree is listed whole once (a note whose file is as the
        last parse left it is not parsed again, even if that was in an earlier session), then only the folders that changed. A note
        another program or Wiki wrote or edited meanwhile is seen by the next document; one the batch was
        to merge into is never overwritten: that document is a `NoteChanged` result (counted in the report's `conflicts`)
        and the next run files it again.

        A spreadsheet is read first (on worker threads) and spread into one item per sheet ("plan, Budget.csv"):
        those are the items the report and `on_result` give, each with its own result.
        """
        try:
            # one look at the tree, then only what changed (`WikiStore.session`); the index takes what the batch wrote once, at its end
            with self.store.session(), self.store.written_later():
                return self._ingest_many(items, concurrency, on_result, plan)
        finally:
            self.store.tell_written(None)

    def _ingest_many(
        self,
        items: Iterable[Item],
        concurrency: int | None,
        on_result: Callable[[Item, IngestResult | Exception], None] | None,
        plan: bool,
    ) -> BatchReport:
        workers = self.cfg.concurrency if concurrency is None else concurrency
        if not 1 <= workers <= 16:
            raise InputError("concurrency must be from 1 to 16")
        given = list(items)
        self._journal().look()  # for `_not_purged`, once: then only the documents that are written look again, with the lock held
        with concurrent.futures.ThreadPoolExecutor(workers, thread_name_prefix="llmw2-sheets") as readers:
            groups = list(zip(given, readers.map(self._sheet_items, given), strict=True))
        ordered = _filing_order([one for _, many in groups for one in many])  # a later text of the wiki has the last word
        report = BatchReport()
        if not ordered:
            return report
        self._require_classifier()
        self.store.init()
        # with `plan` "groups", a batch on an empty wiki is planned by groups (`_file_window`)
        fresh = self.cfg.mode == "crow" and self.cfg.plan == "groups" and not self.store.load().subfolders
        seen: dict[str, Any] = {}  # what the batch's group plans have read, for the next window's (`plan_groups`)
        apart = self.cfg.mode == "crow" and not fresh and len(ordered) > PLAN_BATCH  # every plan before the first filing
        counts: dict[str, int] = {}  # apart: notes per folder (label) the windows planned would hold, for the next plan
        made: list[Folder] = []  # the folders the plans of this batch made
        waiting: collections.deque[tuple[int, list[Item], Planned]] = collections.deque()
        # apart: the text of the documents read goes to files here until they are filed, whatever ends the batch
        spill = Path(tempfile.mkdtemp(prefix="llmw2-batch-")) if apart else None
        try:
            for start in range(0, len(ordered), PLAN_BATCH):
                window = ordered[start : start + PLAN_BATCH]
                last = start + PLAN_BATCH >= len(ordered)
                try:
                    ready = self._plan_window(window, workers, fresh, seen, counts if apart and plan else None, plan, last, spill, made)
                except SpendingCap as e:  # nothing of this window is filed; the next run plans it again
                    report.not_done, report.stopped = ordered[start:], str(e)
                    break
                waiting.append((start, window, ready))
                while waiting and not apart:
                    at, one, planned = waiting.popleft()
                    if not self._file_window(one, planned, workers, report, on_result):
                        report.not_done += ordered[at + PLAN_BATCH :]
                        break
                if report.stopped is not None:
                    break
            while waiting and report.stopped is None:  # apart: all the windows are planned, now they are filed
                at, one, planned = waiting.popleft()
                if not self._file_window(one, planned, workers, report, on_result):
                    report.not_done += ordered[at + PLAN_BATCH :]
            waiting.clear()
        finally:
            if spill is not None:
                shutil.rmtree(spill, ignore_errors=True)
        self._drop_empty(made)
        if report.stopped is None:
            done = {id(i): r for i, r in report.results}
            for item, many in groups:
                if len(many) > 1 or many[0] is not item:
                    self._after_sheets(item, many, [done.get(id(one)) for one in many])
            if self.cfg.mode == "crow":
                _follow(report, self._tidy(made))
        return report

    def _plan_window(
        self,
        window: list[Item],
        workers: int,
        fresh: bool,
        seen: dict[str, Any],
        counts: dict[str, int] | None,
        plan: bool,
        last: bool,
        spill: Path | None = None,
        made: list[Folder] | None = None,
    ) -> Planned:
        """Phases 1 and 2 of one window of `ingest_many` (see there): read it and, in CROW mode, plan its folders.

        `fresh`: a batch with `cfg.plan` "groups" that began on a wiki with no folders. Only then are the documents grouped
        in code (`plan_groups`): a small writer plans a tree poorly, and a small classifier routes poorly among many
        folders. A wiki that has folders is extended by the writer's plan, as its folders were not made from groups and a
        group compared with them by words lands in the wrong one; with `plan` "writer" the writer always plans.

        `counts`, when given, is shown to the plan and then (unless this is the `last` window) gets this window's documents
        added (`_count`). `spill`, when given, is the folder where the text of the documents read goes once planned and counted
        (`_spill`): a batch planned apart would hold all of them in memory. `made`, when given, gets the folders the plan makes."""
        planned = Planned(fixed=not plan)
        if self.cfg.mode != "crow":
            return planned

        def read(i: int) -> Read | Exception:
            try:
                return self._read(self._source_of(window[i]))
            except Exception as e:  # the item's turn to be prepared raises it again, and decides what it means
                return e

        # a context of its own per item: usage spans are context variables
        with concurrent.futures.ThreadPoolExecutor(workers, thread_name_prefix="llmw2-read") as pool:
            started = [pool.submit(contextvars.copy_context().run, read, i) for i in range(len(window))]
            planned.reads = [f.result() for f in started]
        filing = [r for r in planned.reads if isinstance(r, Read) and r.known is None]
        if len(filing) == 1:
            planned.single = next(i for i, r in enumerate(planned.reads) if r is filing[0])
        elif filing and plan:
            documents = [(r.source.title, r.source.text) for r in filing if r.source is not None]
            self._read_ahead()  # before the plan reads the tree: the notes it reads are then the ones every document takes
            try:
                if fresh:
                    at = [i for i, r in enumerate(planned.reads) if isinstance(r, Read) and r.known is None and r.source is not None]
                    planned.placed.update({at[j]: label for j, label in self.plan_groups(documents, seen, made).items()})
                else:
                    folders = self.plan(documents, counts)
                    if made is not None:
                        made.extend(folders)
            except SpendingCap:
                raise
            except Exception as e:
                log.warning("the plan of %d documents failed, they are filed in the folders there are: %s", len(documents), e)
        if counts is not None and not last:
            self._count([r.source for r in filing if r.source is not None], counts)
        if spill is not None:
            for r in filing:
                self._spill(r, spill)
        return planned

    def _drop_empty(self, made: list[Folder]) -> None:
        """A batch takes back, when it ends, the folders its plans made that are still empty, the deepest first: a stopped
        batch leaves the next run the tree it would have found had this one never run, and a finished one no folder the
        documents did not use. A folder with a note, or one made by anyone else, stays."""
        if not made:  # nothing to take back: the lock is not taken (a purge filing again waits for it only within its wait)
            return
        with self.store.lock():
            for folder in sorted(made, key=lambda f: f.rel.count("/"), reverse=True):
                self.store.remove_empty_folder(folder.rel, "empty, planned by a batch and not used")

    def _tidy(self, made: list[Folder]) -> list[tuple[str, str]]:
        """A CROW batch that finished tidies, when it ends, the folders its plans made, the deepest first. A folder that is
        not a top-level one, with no subfolder and a single note, is no folder worth having: the note goes to the folder
        above (links and archived copies follow, "Moved" in `log.md`) and the folder is removed. A top-level folder with no
        note of its own and a single subfolder, itself made by the plans, is a wrapper: the subfolder's notes and subfolders
        go up into it and the subfolder is removed; the top-level folder keeps its name and description. A folder that was
        there before the batch, one the routing made, and a top-level folder with one note stay. No model is asked. Each folder
        is a section of its own, done whole or not at all: one that cannot be tidied now stays as it is, with a warning.
        Returns what moved, in order, as (path before, path after): a note's, or a folder's with all it holds."""
        planned = {f.rel for f in made}
        moved: list[tuple[str, str]] = []
        if not planned:
            return moved
        while planned:
            rel, step, after = "", list[tuple[str, str]](), planned
            try:
                with self.store.lock():
                    root = self.store.load()
                    for rel in sorted(planned, key=lambda r: r.count("/"), reverse=True):
                        folder = root.find(rel)
                        if folder is None or folder.is_root:
                            planned.discard(rel)
                            continue
                        if folder.depth >= 2 and not folder.subfolders and len(folder.notes) == 1 and folder.parent is not None:
                            note = folder.notes[0].rel
                            step = [(note, self.store.move_note(note, folder.parent.rel).rel)]
                            self.store.remove_empty_folder(folder.rel, "one note, which moved to the folder above")
                            planned.discard(rel)
                            break
                        if folder.depth == 1 and not folder.notes and len(folder.subfolders) == 1 and folder.subfolders[0].rel in planned:
                            step = self._lift(folder, folder.subfolders[0], after := set(planned))
                            break
                    else:
                        return moved
            except (InputError, OSError) as e:  # another program took a note or a folder away, or holds one: undone, go on with the rest
                log.warning("%s not tidied: %s", f"/{rel} is" if rel else "the folders of the batch are", e)
                if not rel:  # not of a folder: the wiki cannot be written now
                    return moved
                planned.discard(rel)
                continue
            moved, planned = moved + step, after
        return moved

    def _lift(self, top: Folder, child: Folder, planned: set[str]) -> list[tuple[str, str]]:
        """Move the notes and subfolders of `child` up into `top` and remove `child`, as `_tidy` says; `planned` follows
        the folders that moved. A subfolder with the child's own name stays: the folder is not a wrapper then. Returns
        what moved, as `_tidy` does."""
        if any(s.name == child.name for s in child.subfolders):
            planned.discard(top.rel)
            return []
        moved = [(note.rel, self.store.move_note(note.rel, top.rel).rel) for note in list(child.notes)]
        for sub in list(child.subfolders):
            new = f"{top.rel}/{sub.name}"
            self.store.move_folder(sub.rel, new)
            moved.append((sub.rel, new))
            self.store.append_log("Moved folder", f"from {sub.label} to /{new}, out of a wrapper folder")
            for rel in [p for p in planned if p == sub.rel or p.startswith(sub.rel + "/")]:
                planned.discard(rel)
                planned.add(new + rel[len(sub.rel) :])
        self.store.remove_empty_folder(child.rel, "wrapper folder, its notes and subfolders moved up")
        planned.discard(child.rel)
        return moved

    @staticmethod
    def _spill(read: Read, folder: Path) -> None:
        """Move the text of a source read to a file in `folder`, keeping in memory its opening (all the plan and the count
        read) and the file's path: `_summarize` reads it back. The text stays as it is, whatever characters it holds."""
        source = read.source
        if source is None:
            return
        fd, name = tempfile.mkstemp(dir=folder, suffix=".txt")
        with os.fdopen(fd, "wb") as out:
            out.write(source.text.encode("utf-8", errors="surrogatepass"))
        read.spilled = Path(name)
        read.source = replace(source, text=source.text[: max(PLAN_OPENING, COUNT_CHARS)])

    def _count(self, sources: list[Source], counts: dict[str, int]) -> None:
        """Add to `counts` the folder each source would go to: the folder (at any depth) whose name and description BM25
        ranks first against the document's title and opening, on the tree as it is. No model is asked: the counts only show
        the next plan how full the folders are."""
        folders = [f for f in self.store.load().walk() if not f.is_root]
        if not folders:
            return
        docs = {f.label: f"{f.label.replace('-', ' ')} {f.description}" for f in folders}
        for source in sources:
            label = lexical.rank(f"{source.title or ''} {source.text[:COUNT_CHARS]}", docs)[0]
            counts[label] = counts.get(label, 0) + 1

    def _file_window(
        self,
        window: list[Item],
        planned: Planned,
        workers: int,
        report: BatchReport,
        on_result: Callable[[Item, IngestResult | Exception], None] | None,
    ) -> bool:
        """Phases 3 and 4 of one window of `ingest_many` (see there), after `_plan_window`; False when it stopped the batch,
        `report` saying why."""
        halt = [len(window)]  # the first item that failed for a reason that is not its own: none after it starts
        halting = threading.Lock()
        reads, single, placed, fixed = planned.reads, planned.single, planned.placed, planned.fixed
        slots = threading.BoundedSemaphore(workers)  # one per document being prepared; a summary's parts borrow the free ones

        def prepare(i: int) -> Prepared | IngestResult | None:
            if i > halt[0]:  # items before the failed one still run: they are filed
                return None
            try:
                with holding(slots):
                    if not reads:
                        return self._prepare(self._source_of(window[i]))
                    got = reads[i]
                    if isinstance(got, Exception):
                        raise got
                    return self._summarize(got)
            except (InputError, ReplyInvalid):  # the item's own: `settle` gives it as its result
                raise
            except Exception:
                with halting:
                    halt[0] = min(halt[0], i)
                raise

        futures: list[concurrent.futures.Future[Prepared | IngestResult | None]] = []

        done = {x.origin.key for x, _ in report.results if x.origin}  # the origins filed, or tried, earlier in this batch

        def settle(i: int) -> IngestResult | InputError | ReplyInvalid:
            """Wait for item `i` to be prepared, then file it; its own InputError or ReplyInvalid is its result."""
            try:
                ready = futures[i].result()
                if isinstance(ready, IngestResult) and (origin := window[i].origin) is not None and origin.key in done:
                    ready = self._prepare(self._source_of(window[i]))  # "unchanged" was said before that one was filed: look again
            except (InputError, ReplyInvalid) as e:
                return e
            assert ready is not None  # only items after a failure are skipped, and the loop stops at that one
            if isinstance(ready, IngestResult):
                return ready
            self.tracker.check()  # a spending cap reached while this document was prepared: it is not filed, the next run redoes it
            try:
                return self._file(ready, placed.get(i), fixed)
            except NoteChanged as e:  # a note it needed changed meanwhile: nothing of it is written, the next run files it
                log.warning("%s is not filed, the next run files it: %s", window[i].filename, e)
                return e
            except InputError as e:
                if not ready.source.copy or (self.store.root / ready.source.copy.lstrip("/")).is_file():
                    raise
                return e  # its raw copy was forgotten meanwhile: the others are filed

        with concurrent.futures.ThreadPoolExecutor(workers, thread_name_prefix="llmw2-prepare") as pool:
            try:
                for i, item in enumerate(window):
                    while len(futures) < min(len(window), halt[0] + 1) and len(futures) - i < workers:
                        futures.append(pool.submit(contextvars.copy_context().run, prepare, len(futures)))
                    try:
                        result = settle(i)
                        if isinstance(result, ReplyInvalid) and report.results and isinstance(report.results[-1][1], ReplyInvalid):
                            raise result  # two documents in a row: the model, not them; stop before paying for the rest
                    except Exception as e:  # a failure that is not the item's: nothing from here on is filed
                        report.not_done, report.stopped = window[i:], f"{item.filename}: {e}"
                        return False
                    if i == single and isinstance(result, IngestResult) and not fixed:
                        _follow(report, self._split(result))  # it may move the notes of the windows before
                    report.results.append((item, result))
                    if item.origin is not None:
                        done.add(item.origin.key)
                    if on_result is not None:
                        on_result(item, result)
            finally:
                halt[0] = -1  # whatever ends the loop, items still queued start nothing
        return True

    def _source_of(self, item: Item) -> Callable[[StepContext], Source]:
        """How to get an item's Source, given the context of the preparation: files go through the `extract` step."""
        link = item.resource or (item.origin.link if item.origin else None) or item.filename

        def source(ctx: StepContext) -> Source:
            before = None
            if item.text is not None:
                text = item.text if isinstance(item, _Copy) else clean(item.text)  # a copy is filed again as it is
            else:
                data = item.data
                if data is None:
                    assert item.fetch is not None  # an Item holds exactly one of text, data and fetch
                    data = item.fetch()
                before = html_as_it_was(data, item.filename)
                text = check_extract(self.steps.extract(ctx, data, item.filename))
            name = PurePath(item.filename).name if item.text is None else None  # a sheet or a text is shown as before
            external = item.external
            if not external and item.external_markers is not None:
                hashes, keys = item.external_markers
                external = any(content_hash(t) in hashes for t in (text, before) if t) or _origin_in(item.origin, keys)
            title = item.title if isinstance(item, _Copy) and item.title else title_of(item.filename)
            return self._not_purged(Source(
                text, title, link, item.origin, dict(item.fields), name, event_at=item.event_at,
                event_day=item.event_day, external=external, author=item.author,
                copy=item.copy if _own(item, self.store.root) else None, before=before,
            ))

        return source

    def _sheet_items(self, item: Item) -> list[Item]:
        """A spreadsheet as one item per sheet (its text the sheet as CSV, its origin id "<id>#<sheet>"); others as they are.

        The file is read here, on the caller's thread. A failure to fetch or read it is kept for the item's own turn,
        so that it ends where any other item's failure would.
        """
        if item.text is not None or not is_spreadsheet(item.filename):
            return [item]
        try:
            data = item.data if item.data is not None else item.fetch() if item.fetch is not None else b""
            found = sheet_sources(data, item.filename)
        except Exception as e:  # raised again when the item is prepared: an InputError is its result, others stop
            error = e

            def fail() -> bytes:
                raise error

            return [replace(item, data=None, fetch=fail)]
        stem = PurePath(item.filename).stem
        return [
            Item(
                f"{stem}, {name}.csv",  # the title is the name less its suffix: a sheet "v1.2" keeps its dot
                text=text,
                origin=replace(item.origin, id=f"{item.origin.id}#{name}") if item.origin else None,
                resource=item.resource or (item.origin.link if item.origin else None) or item.filename,
                fields=dict(item.fields),
                event_at=item.event_at,
                event_day=item.event_day,
                external=item.external,
                external_markers=item.external_markers,
            )
            for name, text in found
        ]

    def _after_sheets(self, item: Item, sheets: list[Item], results: Sequence[IngestResult | Exception | None]) -> None:
        """After the sheets of a spreadsheet are filed: link their notes, and mark the sheets no longer there removed."""
        notes = list(dict.fromkeys(r.note for r in results if isinstance(r, IngestResult) and r.note))
        with self.store.lock():
            for before, after in itertools.pairwise(notes):  # each sheet to the next: a chain, two links at most
                self.store.link(self.store.read(before), self.store.read(after))
            if item.origin is not None and all(isinstance(r, IngestResult) for r in results):
                present = {one.origin.key for one in sheets if one.origin is not None}
                for key in sorted(self.store.origin_keys(item.origin.key + "#") - present):
                    self.store.mark_origin_removed(key)

    def _ingest(self, source: Callable[[StepContext], Source], before: Sequence[IngestResult] = ()) -> IngestResult:
        """Prepare and file one source, then the split of its folder; `before`: results given earlier in the same call (the sheets
        before this one), pointed at where the split moved their notes too."""
        self._journal().look()  # for `_not_purged`
        with holding(self._preparing):  # at most `cfg.concurrency` calls prepare at once; they wait here, not for the lock
            ready = self._prepare(source)
        if isinstance(ready, IngestResult):
            return ready
        result = self._file(ready)
        moved = self._split(result)
        for earlier in before:
            _repoint(earlier, moved)
        return result

    def _prepare(self, source: Callable[[StepContext], Source]) -> Prepared | IngestResult:
        """Everything an ingest does before it reads the tree: no lock, and safe to run on several threads at once.

        Reads the source (`_read`) and summarizes it (`_summarize`). Gives the result right away when the origin is
        already filed with this content or version.
        """
        return self._summarize(self._read(source))

    def _not_purged(self, src: Source) -> Source:
        """A document given again while a purge of it has files to delete still: filed now, or "unchanged", it would go with them. Not asked
        of the journal's entries, which the filer keeps behind such a purge."""
        if self._purging(src.origin.key if src.origin is not None else _filer.sha_key(src.text)):
            raise NoteChanged("a purge of this document has files to delete still (see `status`): it can be filed again once they are gone")
        return src

    def _purging(self, key: str) -> bool:
        """Whether a purge of this key, or of the spreadsheet it is a sheet of, has files to delete still, at the last look at the journal.
        It finds them by their key: before a copy is given another origin, or taken for filed, this is asked."""
        return any(self._journal().deletes(_entry_key(k)) for k in files_of({key}))

    def _read(self, source: Callable[[StepContext], Source]) -> Read:
        """Extract the source and check "unchanged"."""
        librarian = self.librarian()
        with self.tracker.span() as used:
            src = source(librarian.ctx)
            if not (src.text.strip() or src.before):
                raise InputError("nothing to ingest: the source is empty")
            self._require_classifier()
            self.store.init()
            for text in (src.text, src.before):
                if src.origin is None or not text:
                    continue
                if known := self._unchanged(src.origin, text, src) or self._adopt(src.origin, text, src.external):
                    return Read(librarian, used, known=known)
            if not src.text.strip():
                raise InputError("nothing to ingest: the source is empty")
        return Read(librarian, used, replace(src, before=None))

    def _summarize(self, read: Read) -> Prepared | IngestResult:
        """What follows `_read`: the result of an unchanged document, or the summarized source ready to be filed."""
        if read.known is not None:
            read.known.usage = read.usage
            return read.known
        assert read.source is not None
        source = read.source
        if read.spilled is not None:
            source = replace(source, text=read.spilled.read_bytes().decode("utf-8", errors="surrogatepass"))
        with self.tracker.span() as used:
            ready = read.librarian.prepare(source)
        used.merge(read.usage)  # extract and summarize both
        ready.usage = used
        return ready

    def _read_ahead(self) -> None:
        """`WikiStore.read_ahead`, with the values `linking.rare_scores` compares where it runs: with a classifier."""
        self.store.read_ahead(self._search.index.notes, linking.warm if self.classifier is not None else lambda root: None)

    def _file(self, prepared: Prepared, folder: str | None = None, fixed: bool = False, *, filing: Filing | None = None) -> IngestResult:
        """File what `_prepare` made, one writer at a time; the origin is checked again, as it may have been filed meanwhile.

        `folder` (a label) is where a group of the batch plan goes: the note is filed there without routing. `fixed`: a
        rebuild, which opens no folder. `filing`: the entry of the journal this is the filing of: its id goes in the commit record, with
        what was done, and the `F` record is written once the section is durable (and, if the process dies before, by whoever recovers).

        When the client answers the models, the section of an entry of the journal does not wait for it with the lock held (`ahead.Kept`):
        it is filed in the filer's own thread, where there is an undo log to go back with. Any other filing keeps the lock while it asks."""
        kept = Kept() if filing is not None and self._client_filing else None
        librarian: Librarian | None = None
        asked = UsageReport()  # of the calls made between two passes of the section
        self._read_ahead()
        while True:
            told: list[dict[str, Any]] = []
            hook = (lambda told=told: filing.put(told[0])) if filing is not None else None
            try:
                with self.store.lock(id=filing.entry.id if filing is not None else None, after_commit=hook), self.tracker.filing():
                    if filing is not None:
                        filing.check()  # forgotten by a purge while it was prepared: nothing is written
                    origin = prepared.source.origin  # the librarian reads the tree, then writes on what it read
                    if filing is None:
                        self._journal().look()
                        self._not_purged(prepared.source)
                    text = prepared.source.text
                    if origin is not None and (known := self._unchanged(origin, text, prepared.source)
                                               # the same text filed with no origin meanwhile (`_adopt`, again with the lock held)
                                               or self._adopt_held(origin, text, prepared.source.external)) is not None:
                        known.usage = prepared.usage
                        known.usage.merge(asked)
                        if filing is not None:
                            told.append(self._seen_again(known, filing, self._raw_of(origin)))
                        return known
                    if librarian is None:
                        librarian = self._librarian_for(filing, fixed)
                        if kept is not None:
                            librarian.through(kept, ahead=False)  # type: ignore[arg-type]  # not ahead: only `take`, which both have
                    if kept is not None:
                        kept.start()
                    try:
                        result = librarian.file(prepared, planned=folder)
                    except Unanswered:  # undone by the store, which forgets only what was written
                        raise
                    except BaseException:
                        self.store.forget(origins=kept is None)  # what a batch kept of the tree may not be what is on disk now
                        raise
                    result.usage.merge(asked)
                    if filing is not None:
                        related = [i for rel in result.related if (i := self._note_id(rel))]
                        told.append(_filer.frecord(result, filing, related))
                        if (section := txn.current()) is not None:
                            section.set_result(told[0])
                    return result
            except Unanswered:  # the section is undone and the lock let go
                assert kept is not None
                with self.tracker.filing(), self.tracker.span() as used:
                    kept.ask()
                asked.merge(used)

    def _librarian_for(self, filing: Filing | None, fixed: bool) -> Librarian:
        """The librarian of a section. For an entry the filer files in CROW, it takes the answers asked ahead for the entry's requests
        (`Filer.answers`), and it tells the filer the tree it read, so that the route of the next entry is asked meanwhile
        (`Filer.rehearse_next`)."""
        librarian = self.librarian(fixed=fixed)
        if filing is None:
            return librarian
        filer = filing.hub.filer
        if filer is None or filer is not threading.current_thread() or not self._rehearses():
            return librarian
        if (answers := filer.answers(filing.entry)) is not None:
            librarian.through(answers, ahead=False)
        librarian.on_tree = filer.rehearse_next
        return librarian

    def _held_back(self, entry: _filer.Entry) -> bool:
        """Whether `entry` is not to be filed, so no model is asked about it (`memory.ClientFiling`)."""
        return False

    def _rehearses(self) -> bool:
        """Whether the filer asks the route of the next entry ahead: in CROW, while it prepares entries ahead (`cfg.concurrency` > 1)."""
        return self.cfg.mode == "crow" and self.classifier is not None and int(self.cfg.concurrency) > 1

    def _rehearse(self, entry: _filer.Entry, prepared: Prepared, root: Folder, answers: Answers) -> None:
        """`Librarian.rehearse` of `entry` on `root`, in a thread of the filer (`Filer.rehearse_next`): its answers kept in `answers`,
        whatever it raises dropped (the section asks again)."""
        try:
            with authored(entry.author or self.author):
                self.librarian().through(answers, ahead=True).rehearse(prepared, root)
        except Late:
            pass
        except Exception as e:  # the section asks for itself what was not kept
            log.debug("rehearsing the route of entry %s failed: %s", entry.id, e)

    def _note_id(self, rel: str) -> str | None:
        """The stable id of a note (None for a note written before ids, or one that cannot be read)."""
        with contextlib.suppress(OSError, WikiError, ValueError):
            return self.store.read(rel).id
        return None

    def origin(self, key: str) -> OriginRecord | None:
        """The latest raw copy cited by a note for an origin key (`Origin.key`), or None if no note cites one.

        A spreadsheet has none under its own key: its sheets are filed as "<key>#<sheet>". So a sync fetches it again
        whenever it is listed, and each sheet whose text is unchanged costs no model call.
        """
        return self.store.find_origin(key)

    @by_author
    def mark_removed(self, key: str, *, author: str | None = None) -> OriginRecord | None:
        """The original was deleted at its source: its raw copies are marked, its notes stay. None if unknown.

        A spreadsheet's sheets ("<key>#<sheet>") are marked with it.
        """
        self._not_held(key)
        with self.store.lock():
            record = self.store.mark_origin_removed(key)
            for sheet in sorted(self.store.origin_keys(key + "#")) if is_spreadsheet(key) else []:
                record = self.store.mark_origin_removed(sheet) or record
            return record

    def _not_held(self, key: str) -> None:
        """The document of `key` is gone: a rebuild that stopped, run again, does not follow a file at its path that the rules leave out."""
        gone = {key, *(key[:i] for i, char in enumerate(key) if char == "#")}  # a sheet too, with its file
        if gone & txn.read_rebuild(self.store.root)[2]:
            with self.store.lock():
                if held := txn.read_rebuild(self.store.root)[2]:
                    txn.mark_rebuild(self.store.root, held=held - gone)

    def _filed_again(self) -> None:
        """Called in a section that deletes notes, before it deletes: the files that a rebuild that stopped has filed are no longer due. A
        hidden file whose copies go now is then not followed by the next sync or rebuild."""
        held = txn.read_rebuild(self.store.root)[2]
        if held and (done := held & files_of(self.store.origin_keys(f"{LocalFolderSource.name}:"))):
            txn.mark_rebuild(self.store.root, held=held - done)

    def _adopt(self, origin: Origin, text: str, external: bool) -> IngestResult | None:
        """The result of an origin no raw copy has, when a copy with this text was filed without one (a single ingest).

        The copy takes the origin, so the next sync recognises it: nothing is filed again.
        """
        # looked first without the lock: a preparation does not wait for the document being filed when there is nothing to adopt
        if self.store.find_origin(origin.key) is not None or self.store.seen_text(text) is None:
            return None
        with self.store.lock():
            return self._adopt_held(origin, text, external)

    def _adopt_held(self, origin: Origin, text: str, external: bool) -> IngestResult | None:
        """`_adopt`, the lock held; not a copy that a purge is to delete."""
        if origin.id.removeprefix(EXTERNAL_KEY).startswith(LABELLED_KEY):  # the copy has no fields: "unchanged" would lose these
            return None
        if self.store.find_origin(origin.key) is not None or self.store.seen_text(text) is None:
            return None
        self._journal().look()
        if self._purging(_filer.sha_key(text)) or not self.store.adopt_raw(origin, text, external):
            return None
        return self._unchanged(origin, text)

    def _unchanged(self, origin: Origin, text: str, source: Source | None = None) -> IngestResult | None:
        """The result to give back when this origin is already filed with the same content or version, or, for a text filed again
        from its raw copy (`source.copy`), with one that arrived later."""
        record = self.store.find_origin(origin.key)
        if record is None or record.removed:
            return None
        copy = source.copy if source is not None else None
        later = copy is not None and record.raw[:20] > copy[:20]
        same_version = bool(origin.version) and origin.version == record.version
        if not later and record.hash != content_hash(text) and not same_version:
            return None
        rel = record.notes[-1] if record.notes else ""
        note = self.store.read(rel) if rel else None
        if note is not None and source is not None and not (copy or same_version) and self._back_to(origin.key, record.raw, note, source):
            return None
        title, note_id = (note.title, note.id or "") if note is not None else ("", "")
        folder = "/" + rel.rpartition("/")[0]
        return IngestResult("unchanged", rel, title, folder, [], [], [], UsageReport(), note_id=note_id)

    def _back_to(self, key: str, raw: str, note: Note, source: Source) -> bool:
        """Whether the version of `key` that arrived last (`raw`) is one of an earlier day than another the note holds, which it left in
        force, and `source` gives its text again as of a later day, or of now: a return to it, not the same document again."""
        cited = {str(s.get("resource")): s for s in note_sources(note.frontmatter)}
        last, day = cited.get(raw, {}), source_day({"event_day": source.event_day, "event_at": source.event_at})
        if not source_day(last) or (day and day <= source_day(last)):
            return False
        return any(source_day(last) < source_day(cited[r]) for r in self.store.origins_raws([key]).get(key, ()) if r in cited)

    def ask(
        self, question: str, where: dict[str, Any] | None = None, *, at: datetime | date | None = None, translation: str = ""
    ) -> Answer:
        """Answer a question from the wiki. `where` (field -> value) restricts it to the notes whose `fields` hold all of
        them, compared as text. It filters what is read: the rest of the wiki (its pages, links and index) shows every note.

        `at` is when the question is asked (a datetime with a time zone, its day in that zone; or a date): the answer is told that day.
        The search does not read that day. `translation`: the question in the other language of a wiki with notes in two (`languages`),
        which the caller translates: the notes are found and chosen by both, the answer is to `question`.

        In CROW mode, what `remember` keeps is read before it is filed, as `search` finds it: an entry of the journal whose note the
        index does not have yet may be read and cited as `pending:<id>` (`Answer.citations`, `read_note`), until the index has its
        note or a purge forgets it. With no `where`, CROW reads only the notes the search finds, from their files: the tree of the wiki is
        loaded only when the search finds none and the answer navigates the folders, which it does not while the search index is being
        built (`Answer.partial`: none found, the answer says so), and with `answer_sources` (on by default), once, for the sources the
        wiki's notes cite, whose passages the answer reads too (ranked in the passages' index on disk, `passageindex.PassageIndex`; while
        it is being made, MAKING_S seconds of the answer at most, or when its file fails, the passages of the copies of the notes found,
        read then, a fallback in the trace). In classic mode the answer navigates the folders, and does not see what `remember` keeps."""
        if not question.strip():
            raise InputError("empty question")
        self._require_classifier()
        if isinstance(at, datetime):
            day: date | None = date.fromisoformat(format_day(at))
        elif at is None or isinstance(at, date):
            day = at
        else:
            raise InputError("`at` is a datetime with a time zone, or a date")
        chars = self.cfg.effective_note_chars  # an entry is read as long as a note may be
        waiting = self._pending(where) if self.cfg.mode == "crow" else []
        pending = [(self._pending_hit(p), self._pending_note(p, chars)) for p in waiting]
        for p, (_, note) in zip(waiting, pending, strict=True):
            if p.note:  # filed: the search of the answer may find that note, and the entry is then left out
                note.frontmatter["filed_in"] = p.note
        # as before: a Researcher whose `ask` takes no `day`, or no `translation`, still answers
        more: dict[str, Any] = {k: v for k, v in (("day", day), ("translation", translation.strip())) if v}
        researcher = self.researcher()
        try:  # the clients of a wiki in two languages always fill `translation`
            inspect.signature(researcher.ask).bind(question, where, pending, **more)
        except TypeError:
            more.pop("translation", None)
        return researcher.ask(question, where, pending, **more)

    def search(
        self,
        query: str,
        k: int = 8,
        where: dict[str, Any] | None = None,
        passages: int | None = None,
        in_force: bool = False,
        external: bool = True,
        translation: str = "",
    ) -> Hits:
        """The best `k` notes for `query` (8 by default, as the command line, the HTTP API and the MCP tool), with no model call
        of the library. `where` restricts it as in `ask`. `in_force=True` omits fully superseded notes and `external=False` omits
        external notes and pending entries, both applied before the top-`k` cut. `translation`: the words of `query` in the other
        language of a wiki with notes in two (`languages`), which the caller translates: it is one search with the words of both, so which
        of the two arguments holds which language does not matter.

        With `search_passages` (on by default; `passages`, when given, says how many characters, 0 for none), each hit also carries in
        `Hit.passages` at most SEARCH_PASSAGES characters of the sources its note cites, word for word: the passages of its latest raw
        copies (`reading.windows`) that match the query best by BM25 over those copies, best first, none its note already says word for
        word, as `answer_sources` reads them (the same index on disk, `passageindex.PassageIndex`, which a search gives MAKING_S seconds
        at most to be made or brought up to the raw folder: past them, or when its file fails, the copies of the hits are read then), each
        through `redact` as the hit's title and summary. A note rewrites its sources: a caller that reads the hits instead of asking gets
        the facts the rewriting left out. The order of the hits does not change, and no model is called; a pending entry has none.

        BM25 on each note (title, summary and body, without See also). With an `embedder`, word and meaning rankings are combined
        by Reciprocal Rank Fusion (`fusion="rrf"`, the default), priming the top word and meaning hits; with `fusion="slots"`, the
        first `k - 1` come from the nearest by meaning and one from BM25, no note twice, the rest filled in the order of meaning.
        The vectors are kept in the bundle under the hash of the note, so a search embeds only the notes new or changed since. While the
        embedder does not answer the notes are found by their words alone (`Hits.words_alone`), and it is asked again after a minute.

        The words of the notes are kept in an index file of the bundle (`.llmw2/cache/search-v<schema>.sqlite`), shared by every process on
        the wiki: a search lists the wiki's files and reads only the notes new or changed since. The file is a cache, never the
        notes themselves: delete it, or let it be damaged, and the next search builds it again, in the background: one process of the
        machine builds it, by lots each durable once written. Every search waits for the build until `BUILD_WINDOW` (4.75 s) after it
        began, in any process of the machine (on its lease, never on the write lock of the file), and never past that long after the
        search itself began (here, once the wiki is open), so a small wiki is answered whole and the wait ends at most 4.75 s after
        the search began, the rest of the 5 s a first search may take left to its answer. The searches of one process run one at a
        time: one queued behind others adds their answers to its time. Past that wait, until it is built whole, a search answers at
        once from the notes its lots hold, the notes this process wrote since and the entries not filed, and the list it returns
        (`Hits`, a list of `Hit`) says so in `partial` (`Partial`: notes indexed so far, of the notes listed); once it is built,
        `partial` is None and the answers are those of the index whole. `status` says how far the build got. A caller that does not
        look at `partial` takes such a list for a whole one: notes may be missing from it, and its order is that of the notes indexed
        so far.

        What `remember` keeps is found before it is filed, by every process: an entry of the journal whose note the index does not
        have yet is a hit of path `pending:<id>` (`read_note` reads it), titled by its title or first line, its first 200 characters
        for summary, scored by its words as a note of the index would be (`where` on its `fields`); at the same score a note comes
        first, then the entries in the order they were acknowledged. It goes once the index has its note, or when a purge forgets
        it. Nothing of it is written in the index. `ask` reads it in CROW mode. Between the moment a filing puts its note in the index and
        the moment this process reads that it did, the entry and its note may both be hits.
        """
        if not query.strip():
            raise InputError("empty question")
        if translation.strip():
            query = f"{query}\n{translation}"
        began = time.monotonic_ns()  # the wait on a build in the background counts from here (`NoteSearch._building`)
        pending_by_path: dict[str, Pending] = {}

        def queue(building: bool) -> list[SearchPending]:
            pending_by_path.clear()
            out: list[SearchPending] = []
            for p in self._pending(where, building):
                if not external and (entry := self._journal().entries.get(p.id)) is not None and entry.external:
                    continue
                pending_by_path[p.path] = p
                out.append(self._pending_hit(p))
            return out

        judged: dict[str, Note] = {}  # the notes `allow` read, not read again for the hits

        def allow(rel: str) -> bool:  # `in_force`, `external`: judged on the note's file, for the notes the ranking comes to
            note = self.store.note_at(rel)
            if note is not None:
                judged[rel] = note
            if note is None or (not external and note.external):
                return False
            return not (in_force and arcs.status(note.frontmatter, note.rel, self._note_exists).startswith("Status: superseded"))

        with self._search.index.looked():  # one look at the index's file for the queue (`_pending`) and the search
            # the queue once the index is synced (and the wait on a build over): the file says which of the entries' notes it has
            found = self._search.find(self.store, query, k, where, queue, began, allow if in_force or not external else None)
        hits, notes = self._enrich_hits(found, pending_by_path, judged, arcs.shown_by(where, self.store.note_at))
        chars = (SEARCH_PASSAGES if self.cfg.search_passages else 0) if passages is None else passages
        if chars > 0 and hits:
            try:  # the index made, or brought up to the raw folder, in MAKING_S seconds at most
                best = self._sources.best(self.store, time.monotonic() + MAKING_S)
                copies = functools.partial(self._sources.copies, sync=False)  # `best` just looked at the raw folder: once a search
                hits = Hits(
                    replace(h, passages=self._passages(query, notes[h.path], chars, best, copies))
                    if h.path in notes and not h.path.startswith(PENDING)
                    else h
                    for h in hits
                )
            except (sqlite3.Error, Making) as e:  # being made, or its file failed (locked past its wait, a full disk): copies read now
                level = logging.INFO if isinstance(e, Making) else logging.WARNING
                log.log(level, "the search reads the sources of its hits without the passages' index: %s", e)
                read = self._sources.read
                hits = Hits(
                    replace(h, passages=self._passages(query, notes[h.path], chars, reading.best_passages, read))
                    if h.path in notes and not h.path.startswith(PENDING)
                    else h
                    for h in hits
                )
        hits.partial, hits.words_alone = found.partial, found.words_alone
        if where and not hits and hits.partial is None:
            hits.unmet = self._unmet(where)
        return hits

    def _unmet(self, where: dict[str, Any]) -> str:
        """Why `where` keeps no note, for who asked with it: a field no note has, with the names of the fields there are (FIELDS_NAMED at
        most, those of more notes first), or values no note has; "" when a note has them, and it is the words that found nothing."""
        waiting = self._pending()
        names = self._search.index.field_names() + collections.Counter(str(name) for p in waiting for name in p.fields)
        if none := [name for name in where if str(name) not in names]:
            there = ", ".join(self._redacted(name)[:40] for name, _ in names.most_common(FIELDS_NAMED))
            return f"No note has the field {', '.join(none)}. " + (f"Fields there are: {there}." if there else "No note has any field.")
        if self._search.index.rels(where) or any(fields_match(p.fields, where) for p in waiting):
            return ""
        return f"No note has {', '.join(f'{k}={v}' for k, v in where.items())}: a value is compared whole."

    def languages(self) -> list[str]:
        """The languages the notes are written in, by their English names (Italian, English, French, German, Spanish, Portuguese): those of
        at least one note in twenty, from the search index and with no model call; none until the index is built."""
        return self._search.index.languages()

    def _enrich_hits(
        self, found: Sequence[tuple[str, str, str]], pending: dict[str, Pending], read: dict[str, Note],
        shown: Callable[[str], bool] | None = None,
    ) -> tuple[Hits, dict[str, Note]]:
        """Fill `external`, `day` (latest source's event day only) and `status` (`shown`: `arcs.status`) for the `k` hits returned after
        ranking."""
        there: dict[str, bool] = {}

        def exists(rel: str) -> bool:
            if rel not in there:
                there[rel] = self._note_exists(rel)
            return there[rel]

        hits = Hits()
        notes: dict[str, Note] = {}
        for i, (rel, title, summary) in enumerate(found, 1):
            if rel.startswith(PENDING):
                p = pending.get(rel)
                note = self._pending_note(p, 0) if p is not None else None
            else:
                note = read.get(rel) or self.store.note_at(rel)
            if note is None:
                hits.append(Hit(rel, title, summary, i))
                continue
            notes[rel] = note
            day = self._event_day(note)
            status = _hit_status(arcs.status(note.frontmatter, note.rel, exists, shown))
            hits.append(Hit(rel, title, summary, i, external=note.external, day=day, status=status))
        return hits, notes

    def _event_day(self, note: Note) -> str:
        """Event day of `note`'s latest source ("YYYY-MM-DD"), or "" when it has none."""
        line = reading.note_day(note, self._raw_day)
        return line.removeprefix("Day: ") if line.startswith("Day: ") else ""

    def _raw_day(self, raw: str) -> str | None:
        """The event day of a raw copy ("/raw/…") from its frontmatter (`raw_day`, else `raw_event_at`), cached on this Wiki."""
        if raw not in self._raw_days:
            day = self.store.raw_day(raw)
            if dates.day_of(day) is None:
                day = self.store.raw_event_at(raw)
            self._raw_days[raw] = day
        return self._raw_days[raw]

    def _note_exists(self, rel: str) -> bool:
        """Whether `rel` is a note file currently on disk in the wiki."""
        return self.store.is_note_path(rel) and ".." not in rel.split("/") and (self.store.root / rel).is_file()

    def _passages(
        self, query: str, note: Note, chars: int, best: Callable[..., list[tuple[Any, int, str]]], sourced: Callable[..., Any]
    ) -> tuple[str, ...]:
        """`search` with passages: those of the sources of `note` (`sourced`: `Sources.copies`, or `Sources.read` without
        the index) that match `query` best, in at most `chars` characters (`best`: `Sources.best`, or `reading.best_passages`), each
        through `redact` as the hit's title and summary."""
        copies, _ = sourced(self.store, [note])
        return tuple(self._redacted(text) for _, _, text in best(query, copies, chars))

    def build_index(self) -> None:
        """Build the search index and return once it is whole, however long that takes. The step to run before a wiki is opened to
        many users (`llmwiki2 index`): after an upgrade that changed the index's format, on a fresh copy of a wiki, or once the index
        file is lost; from then on no search is partial and none waits for a build. It is the build the first search starts in the
        background (`search`), never a second one: this process builds the file, or waits for the process of the machine that builds
        it, and goes on from its lots if that one stops. Run while users search, it only ends their partial answers sooner. With the
        index already whole, it returns at once. `OSError` when the index file cannot be written (a folder that cannot be written, a
        full disk, a file where the folder goes): the index would be kept in memory only. With `answer_sources` or `search_passages`, the
        passages' index of the raw copies (`passageindex.PassageIndex`) is brought up to the raw folder too, with what each note says of
        its copies, so that no first answer splits them or reads them. Last, with an `embedder`, the notes whose vector the file of
        vectors does not have are embedded (`NoteSearch.embed_notes`), so that the first search embeds its query alone; without one
        nothing is embedded. When that fails (the embedder down, the file of vectors not writable), `ModelError` once the rest is done:
        the indexes are whole, the vectors made so far are kept, and a search embeds the others."""
        self._search.complete(self.store)
        if self.cfg.answer_sources or self.cfg.search_passages:
            self._sources.passages.sync(self.store, again=True)
            self._sources.prime(self.store, self.store.load().all_notes(), sync=False)
        try:
            self._search.embed_notes(self.store)
        except (ModelError, ConfigError, OSError, sqlite3.Error) as e:
            raise ModelError(f"the notes' vectors were not made, a search makes them: {e}") from e

    def _pending(self, where: dict[str, Any] | None = None, building: bool | None = None) -> list[Pending]:
        """The entries of the journal a search shows (`Hub.searchable`), less those whose note the index has, and those done whose note
        is no longer on disk; none, and no file made, when the bundle has no journal. `building`: whether the index is being built
        (None: whether its file is not complete now); only then are the entries done that no search showed among them."""
        journal = self.cfg.bundle / J.JOURNAL_DIR
        if self._hub is None and not (journal.is_dir() and any(journal.glob("*.wal"))):
            return []
        from llmw2.searchindex import LISTING_LOOK

        hub = self._journal()
        if building is None:
            building = not self._search.index.ready()
        shown = hub.searchable(LISTING_LOOK, building)  # the journal is looked at as often as the files of the wiki
        notes = [p.note for p in shown if p.note]
        if notes:
            have = self._search.indexed(notes)
            if have:
                hub.unshow([p.id for p in shown if p.note in have])
                shown = [p for p in shown if p.note not in have]
            gone = [p.id for p in shown if p.note and not (self.store.root / p.note).is_file()]  # deleted, or moved since
            if gone:
                dropped = hub.unshow_gone(gone)
                shown = [p for p in shown if p.id not in dropped]
        if shown:  # of a key kept twice before filing, its last version alone
            latest = hub.latest()
            shown = [p for p in shown if (e := hub.entries.get(p.id)) is None or latest.get((e.key, e.external), p.id) == p.id]
        return [p for p in shown if not where or fields_match(p.fields, where)]

    def _pending_hit(self, p: Pending) -> SearchPending:
        """An entry as the search takes it: path, title, summary (both passed through `redact`, as a filed note's are), its words."""
        return p.path, self._redacted(p.title), self._redacted(p.text[:PENDING_SUMMARY]), p.words

    def _pending_note(self, p: Pending, body_chars: int | None = None) -> Note:
        """An entry as a note with no folder, whose file is none (a name in the journal's folder that no file has); `body_chars`: it
        holds at most this much of the text (an answer reads it as it reads a note). Made only for `ask` and `read_note`."""
        _, title, summary, _ = self._pending_hit(p)
        meta: dict[str, Any] = {"title": title, "description": summary, "fields": p.fields}
        entry = self._journal().entries.get(p.id) if self._hub is not None or (self.cfg.bundle / J.JOURNAL_DIR).is_dir() else None
        source: dict[str, Any] = {}
        if entry is not None:
            if entry.event_at:
                source["event_at"] = entry.event_at
            if entry.event_day:
                source["event_day"] = entry.event_day
            if entry.external:
                source["external"] = True
        if source:
            meta["sources"] = [source]
        return Note(self.cfg.bundle / J.JOURNAL_DIR / p.id, p.path, meta, p.text[:body_chars])

    def read_note(self, path: str) -> Note:
        """The note at a bundle path, or an entry that `search` or `ask` gave as `pending:<id>`: while it is not filed, the entry as a
        note with no folder; once filed, the note it went in (the `F` record of the journal says which). One given up, which no search
        gives (`status` names it), says in its `status` what it was given with and what to do. FileNotFoundError, as for a path with no
        note, for an entry forgotten by a purge, one this process does not know, and a note gone since."""
        if not path.startswith(PENDING):
            return self.store.read(path)
        found = next((p for p in self._pending() if p.path == path), None)
        if found is not None:
            return self._pending_note(found)
        ident = path.removeprefix(PENDING)
        if (filed := self._filed_note(ident)) is not None:
            return self.store.read(filed)
        hub = self._hub
        e = hub.entries.get(ident) if hub is not None else None
        if hub is None or e is None or e.forgotten:
            raise FileNotFoundError(path)
        if e.secret:  # neither its text nor its title, whoever asks
            gone = _filer.Pending.of(e.id, "Set aside", "", {}, "", e.at)
            note = self._pending_note(gone)
            note.status = f"Set aside, in no note ({path}, {hub.given(e)}). {_filer.SECRET_HOW}.\n"
            return note
        if e.given_up:
            note = self._pending_note(hub.as_pending(e))
            note.status = f"Set aside, in no note ({hub.given(e)}). {_filer.ASIDE_HOW}.\n"
            return note
        if (newer := hub.latest().get((e.key, e.external), ident)) != ident:  # replaced before it was filed: the new version
            return self.read_note(PENDING + newer)
        raise FileNotFoundError(path)

    def _set_aside(self) -> str | None:
        """The line that a search or an answer ends with, over MCP and on the command line, when there are memories given up, as neither
        shows them; None with none."""
        if not self._has_journal():
            return None
        hub = self._journal()
        hub.refresh()
        n = hub.failed_count()
        return f"{n} memories set aside are in no note and not in these results: status names them" if n else None

    def _filed_note(self, ident: str) -> str | None:
        """The note an entry of the journal went in, from its `F` record; None for an entry forgotten, not filed or not known."""
        if self._hub is None and not (self.cfg.bundle / J.JOURNAL_DIR).is_dir():
            return None
        hub = self._journal()
        hub.refresh()
        e = hub.entries.get(ident)
        if e is None or e.forgotten or e.forget is not None or not e.filed:
            return None
        return str(e.filed.get("note") or "") or None

    def _require_classifier(self) -> None:
        """In CROW mode, a classifier without its key stops here, before any model call or file."""
        if self.cfg.mode == "crow" and self.classifier is not None:
            self.classifier.require_key()

    def tree(self) -> Folder:
        return self.store.load()

    @by_author
    def create_folder(
        self, parent: str, name: str, description: str, *, routable: bool = True, author: str | None = None
    ) -> Folder:
        """Create a folder by hand under `parent` ("/" or "/finance"), named and described as the librarian would.

        With `routable` false the folder is closed to automatic filing: neither routing, plans nor consolidation offer it or
        what is below it (see `set_routable`), and with `link_scope` "root" it gives and gets no automatic link.

        Both are required: the description is the line the librarian routes by. A top-level folder made by hand counts in
        `cfg.max_top_folders`, and is never refused for it: with as many as the limit the wiki is closed, and no other is opened.
        InputError for a missing name or description, a name already taken, or a parent at max_depth (the librarian would
        never file below it); FileNotFoundError for no parent.
        """
        return self._create_folder(parent, name, description, routable=routable)

    def _create_folder(
        self, parent: str, name: str, description: str, *, limit: bool = False, over_limit: bool = False, routable: bool = True
    ) -> Folder:
        """`create_folder`, with the check on the limit of top-level folders (`limit`) made under the same lock as the creation."""
        if not slugify(name, max_len=40, fallback=""):
            raise InputError("a folder needs a name, in letters or digits")
        if not description.strip():
            raise InputError("a folder needs a description: one line saying what belongs in it")
        self.store.init()
        with self.store.lock():
            at = self.store.load().find(parent)
            if at is None:
                raise FileNotFoundError(parent)
            if at.depth >= self.cfg.max_depth:
                raise InputError(f"no folder under {at.label}: the librarian files at most {self.cfg.max_depth} levels deep (max_depth)")
            if limit:
                self._room_for_area(over_limit)
            folder, created = self.store.create_folder(at, name, description, routable=routable)
            if not created:
                raise InputError(f"{folder.label} already exists")
            return folder

    @by_author
    def set_routable(self, path: str, value: bool, *, author: str | None = None) -> Folder:
        """Open (`value` true) or close a folder ("/finance") to automatic filing. A closed folder, and every folder below it,
        is never an option of the routing (CROW and classic), of `plan` and `plan_groups`, of the audit, nor a source of
        notes to merge into; with `link_scope` "root" its area gives and gets no automatic See-also link. A person or the code
        can still file there (`move_note`), and `overflow_folder` may name it. InputError for the root or no such folder."""
        with self.store.lock():
            return self.store.set_routable(path, value)

    @by_author
    def plan(
        self, documents: Iterable[tuple[str | None, str]], counts: dict[str, int] | None = None, *, author: str | None = None
    ) -> list[Folder]:
        """Lay out the folders the documents about to be filed need, as (title, text); the folders made.

        One LLM call reads each document's title and opening. In an empty wiki it proposes a few broad areas and the
        specific subjects several documents share; the folders are made empty, and filing then routes into them (each
        would otherwise be made, and described, from the one document that opened it). In a wiki that has folders it is
        shown them, with how many notes each holds, and proposes only the new ones: an existing folder is never
        renamed, moved or described again, and no note moves. Nothing is done for fewer than two documents. Openings
        are sampled evenly when they do not all fit in one call (`effective_read_chars`).

        A top-level folder the plan proposes when the wiki already has `cfg.max_top_folders` of them is left out, and with it its
        subfolders; the prompt then says the top-level areas are fixed. Top-level folders made by hand (`create_folder`) count in the
        limit: as many as the limit closes the wiki to new ones. `counts` (label -> number) adds to each folder's notes the
        ones about to be filed there: `ingest_many` plans all the windows of a batch before filing any, so the tree shows none of them.

        A reply that is no plan raises (ReplyInvalid), as does a model that fails; `ingest_many` calls this for every
        window of a batch and goes on without the folders, logging a warning. The log line of each folder made ends
        with ", by plan" or ", by plan_more".
        """
        lines = [f"- {(title or '').strip() or '(untitled)'}: {' '.join(text.split())[:PLAN_OPENING]}" for title, text in documents]
        self.store.init()
        if len(lines) < 2:
            return []
        room = self.cfg.effective_read_chars - PROMPT_ROOM
        while len(lines) > 2 and sum(len(line) + 1 for line in lines) > room:
            lines = lines[::2]
        depth = min(PLAN_DEPTH, self.cfg.max_depth)
        librarian = self.librarian()
        ctx = librarian.ctx
        existing = [f for f in self.store.load().walk() if not f.is_root]
        if existing:
            held = counts or {}
            tree = "\n".join(
                f"- {f.label}: {f.description or '(no description)'}; {len(f.notes) + held.get(f.label, 0)} notes"
                for f in existing
                if f.is_routable  # a closed folder is not shown, and nothing is planned under it
            ) or "(none)"
            fixed = len(self.store.load().subfolders) >= self.cfg.max_top_folders
            plan = ctx.ask_json(
                "librarian/plan_more",
                FolderPlan,
                tree=tree,
                documents="\n".join(lines),
                roots=PLAN_ROOTS_FIXED if fixed else PLAN_ROOTS_OPEN,
                depth=depth,
                reply_chars=PLAN_REPLY_CHARS,
            )
        else:
            plan = ctx.ask_json(
                "librarian/plan",
                FolderPlan,
                documents="\n".join(lines),
                top=self.cfg.max_top_folders,
                depth=depth,
                reply_chars=PLAN_REPLY_CHARS,
            )
        made: list[Folder] = []
        mark = PLAN_MORE_MARK if existing else PLAN_MARK
        prompt, shown = ("librarian/plan_more" if existing else "librarian/plan"), "\n".join(lines)
        with self.store.lock():
            tree_now = self.store.load()
            if not existing and tree_now.subfolders:  # a document was filed meanwhile: its folders stand
                return []
            for planned in plan.folders:  # parents first; one under a folder not made, or too deep, is left out
                parts = [slugify(p, max_len=40, fallback="") for p in planned.path.strip().strip("/").split("/") if p.strip()]
                if not parts or "" in parts or len(parts) > depth or not planned.description.strip():
                    continue
                if librarian.local_writer:  # a small writer copies its prompt ("/area/subject", "new-top-level-area")
                    parts = [echo.own_name(p, shown) or p for p in parts[:-1]] + [echo.own_name(parts[-1], shown)]
                    if not parts[-1] or not echo.own_text(planned.description, shown, ctx.prompts, prompt):
                        log.warning("plan: folder %s is not named or described from the documents, left out", planned.path)
                        continue
                parent = tree_now.find("/".join(parts[:-1]))
                full = parent is not None and parent.is_root and len(parent.subfolders) >= self.cfg.max_top_folders
                if parent is None or not parent.is_routable or (full and parent.subfolder(parts[-1]) is None):
                    continue  # its parent is not made (or is closed), or it would be the top-level folder after the limit
                folder, created = self.store.create_folder(
                    parent, self._redacted(parts[-1]), self._redacted(planned.description), mark
                )
                if created:
                    made.append(folder)
        return made

    @by_author
    def plan_groups(
        self,
        documents: list[tuple[str | None, str]],
        seen: dict[str, Any] | None = None,
        made: list[Folder] | None = None,
        *,
        author: str | None = None,
    ) -> dict[int, str]:
        """The batch plan for `cfg.plan` "groups" (see `_file_window`): the documents that share a subject, grouped in code
        (`grouping.groups`), each group filed together; the folder (label) for each document of a group, by its index in
        `documents`. No model call.

        A group goes to the folder (already there before this plan) whose notes' sources it resembles
        (`grouping.closest`), else to a new top-level folder named from the group's own words (`grouping.name`) and
        described by the titles of its first three documents; the log line of the folder ends with ", by plan". A
        document in no group, or in a group whose documents share no word to name it by, is routed as usual.

        `seen`: what earlier plans of the same batch read (the raw copies, the words of each text), kept in it for the next
        one: every window compares its groups with all the folders' sources, which it would otherwise read and split again.
        `made`, when given, gets the folders it makes."""
        texts = [text for _, text in documents]
        found = grouping.groups(texts)
        if not found:
            return {}
        self.store.init()
        placed: dict[int, str] = {}
        with self.store.lock():
            root = self.store.load()
            # the folders' documents as ingested, not their notes: a group is compared with texts of the same kind
            memo = {} if seen is None else seen
            bodies: dict[str, str] = memo.setdefault("bodies", {})
            split: dict[str, list[str]] = memo.setdefault("words", {})

            def words(text: str) -> list[str]:
                if text not in split:
                    split[text] = lexical.words(text)
                return split[text]

            existing = {
                f.label: [self.store.source_text(n, bodies) for n in f.notes] for f in root.walk() if not f.is_root and f.is_routable
            }
            # every group against the folders there before this plan (one made below is not joined by the next group)
            joins = grouping.closest_each([[texts[i] for i in group] for group in found], existing, words=words)
            for group, label in zip(found, joins, strict=True):
                if label is None:
                    name = grouping.name(texts, group)
                    if not name or len(self.store.load().subfolders) >= self.cfg.max_top_folders:
                        continue  # no word to name it by, or the wiki has its top-level folders: routed as usual
                    description = "; ".join((documents[i][0] or "").strip() or " ".join(texts[i].split()[:8]) for i in group[:3])
                    folder, created = self.store.create_folder(
                        self.store.load(), self._redacted(name), self._redacted(description), PLAN_MARK
                    )
                    if not folder.is_routable:  # the name is that of a closed folder: routed as usual
                        continue
                    if created and made is not None:
                        made.append(folder)
                    label = folder.label
                for i in group:
                    placed[i] = label
        return placed

    def _split(self, result: IngestResult) -> list[tuple[str, str]]:
        """CROW: after one document filed alone, one attempt to split its folder when it holds too many notes directly.

        The folder is not the root, is above the depth `plan` lays out (`PLAN_DEPTH`, and `max_depth`), holds `SPLIT_AT`
        notes or more, and a new multiple of `SPLIT_AT` of them since the last attempt (the "Split" lines of `log.md`,
        read only then). One LLM call lists the notes and the subfolders and proposes subfolders with the notes that go
        there; they are made and the notes moved, links and archived copies following. The attempt is logged with the
        multiple tried, also when it opens nothing or fails, so a new `Wiki` on the same bundle does not try again at
        that multiple, only at the next. A folder renamed or moved, or a deleted `log.md`, gets one more attempt. A
        failure never reaches the caller: it is logged as a warning and traced as the decision "split" of `result`.
        `result` is pointed at where its note, and the notes it links to, went; the moves are returned, as (path before, path after),
        for the results the caller gave before (none when nothing moved).
        """
        if self.cfg.mode != "crow" or result.action == "unchanged":
            return []
        rel = result.folder.strip("/")
        if not rel or rel.count("/") + 1 >= min(PLAN_DEPTH, self.cfg.max_depth) or self.store.note_files(rel) < SPLIT_AT:
            return []  # what the folder's own listing says: the tree is loaded only when a split may be tried
        folder = self.store.load().find(result.folder)
        if folder is None or folder.is_root or folder.depth >= min(PLAN_DEPTH, self.cfg.max_depth) or len(folder.notes) < SPLIT_AT:
            return []
        multiple = len(folder.notes) // SPLIT_AT
        if multiple <= self.store.last_split_at(folder.rel) // SPLIT_AT:
            return []
        opened: list[str] = []
        moved: list[tuple[str, str]] = []
        try:
            with self.tracker.filing():  # part of filing the document: the cap waits for it
                plan = self._split_plan(folder)
                # the moves and the "Split" line are one section: a failure in it undoes all, and the line then says nothing opened
                with self.store.lock():
                    self._split_folder(folder, plan, opened, moved)
                    self.store.append_log(SPLIT_VERB, self._split_text(folder, multiple, opened), f"{folder.rel}/index.md", folder.label)
            _repoint(result, moved)  # the document's note, and the notes it links to, may be among the ones moved
            result.decisions.append(Decision("split", "llm", f"{folder.label}: {len(opened)} opened"))
            return moved
        except Exception as e:
            log.warning("splitting %s failed: %s", folder.label, e)
            result.decisions.append(Decision("split", "llm", f"{folder.label}: error", fallback=True))
        with self.store.lock():
            self.store.append_log(SPLIT_VERB, self._split_text(folder, multiple, []), f"{folder.rel}/index.md", folder.label)
        return []  # the section was undone: nothing moved

    @staticmethod
    def _split_text(folder: Folder, multiple: int, opened: list[str]) -> str:
        return f"at {multiple * SPLIT_AT} notes, {len(opened)} opened" + (f": {', '.join(opened)}" if opened else "")

    def _split_plan(self, folder: Folder) -> SplitPlan:
        """Ask for the subfolders of `folder` (one LLM call, no lock)."""
        notes = list(folder.notes)
        listing = "\n".join(f"{i}. {n.title}: {' '.join((n.summary or '').split())[:200]}" for i, n in enumerate(notes, start=1))
        subfolders = "\n".join(f"- {c.label}: {c.description}" for c in folder.subfolders) or "(none)"
        return self.librarian().ctx.ask_json(
            "librarian/split",
            SplitPlan,
            notes=listing,
            folder=folder.label,
            description=folder.description or "(no description)",
            subfolders=subfolders,
            reply_chars=SPLIT_REPLY_CHARS,
        )

    def _split_folder(self, folder: Folder, plan: SplitPlan, opened: list[str], moved: list[tuple[str, str]]) -> None:
        """Make the subfolders `plan` proposes for `folder` and move the notes; the labels made are appended to `opened`, the
        moves to `moved` as (path before, path after). The caller holds the bundle's lock."""
        notes = list(folder.notes)
        listing = "\n".join(f"{i}. {n.title}: {' '.join((n.summary or '').split())[:200]}" for i, n in enumerate(notes, start=1))
        librarian = self.librarian()
        ctx = librarian.ctx
        taken: set[int] = set()
        here = self.store.load().find(folder.label)
        if here is None:
            return
        parent_words = set(re.split(r"[/-]", folder.label))
        for proposed in plan.folders:
            name = slugify(proposed.name, max_len=40, fallback="")
            numbers = sorted({i for i in proposed.notes if 1 <= i <= len(notes)} - taken)
            if not name or not proposed.description.strip() or len(numbers) < 2:
                continue
            # a small writer's name made of the folder's own path ("benefits-benefits") or of the prompt is no subject
            if librarian.local_writer:
                name = echo.own_name(proposed.name, listing, parent_words)
                if not name or not echo.own_text(proposed.description, listing, ctx.prompts, "librarian/split"):
                    continue
            sub, created = self.store.create_folder(here, self._redacted(name), self._redacted(proposed.description), SPLIT_MARK)
            if not created:  # an existing subfolder is never moved into
                continue
            opened.append(sub.label)
            taken.update(numbers)
            for i in numbers:
                try:
                    moved.append((notes[i - 1].rel, self.store.move_note(notes[i - 1].rel, sub.rel).rel))
                except InputError:  # the note went meanwhile: the others go on
                    continue

    @by_author
    def move_note(self, path: str, folder: str, *, author: str | None = None) -> Note:
        """Move a note ("finance/pricing.md") into a folder ("/sourcing" or "sourcing"; "/" is the root).

        Every link to and from it follows, and so do its archived copies. InputError for no such note or folder, a
        path that is not a note, or a note already in that folder.
        """
        _not_pending(path)
        with self.store.lock():
            return self.store.move_note(path, folder)

    @by_author
    def set_arc(self, path: str, later: str, value: bool, *, of: str = "", author: str | None = None) -> Note:
        """Take the update arc between two notes off (`value` false) or put back one taken off: the note at `path` is, or is not,
        amended, replaced or withdrawn by the one at `later` (the same path, with `of` the raw copy of the earlier document, for an arc
        inside one note). No text changes. An arc taken off stays off when the later document is filed again.

        InputError when there is no note at `path` or it has no such arc to take off or to put back; a `later` note that is gone is fine.
        """
        _not_pending(path)
        with self.store.lock():
            try:
                note = self.store.read(path)
            except FileNotFoundError:
                raise InputError(f"no note at {path}") from None
            later, kind = later.strip().lstrip("/"), ""
            try:
                other = self.store.read(later) if later != note.rel else None
            except (OSError, ValueError):  # gone, or a file that cannot be read
                other = None

            def turned(fm: dict[str, Any]) -> bool:
                nonlocal kind
                kind = arcs.turn(fm, CHANGED_BY, later, of, value)
                return bool(kind)

            if not self.store.change_frontmatter(note, turned):
                raise InputError(f"/{note.rel} has no {'arc taken off' if value else 'update arc'} from /{later}{of and f' about {of}'}")
            if other is not None:
                self.store.change_frontmatter(other, lambda fm: bool(arcs.turn(fm, CHANGES, note.rel, "", value)))
            past = {"amends": "amended", "replaces": "replaced", "withdraws": "withdrawn"}[kind]
            text = f"{past} by /{later} again" if value else f"no longer {past} by /{later}"
            self.store.append_log("Changed", text, note.rel, note.title)
            return note

    @by_author
    def move_notes(self, moves: Sequence[tuple[str, str]], *, author: str | None = None) -> list[Note]:
        """Move many notes at once, as (note path, folder) pairs, each as `move_note` does; InputError (nothing moved)
        when a note or folder is missing or a note is already in its folder.

        With `link_scope` "root" the See-also entries are judged once, after all the moves: two linked notes that end in
        the same area stay linked, whatever the order of the pairs.
        """
        with self.store.lock():
            moved = self.store.move_notes(moves)
            for (path, _), note in zip(moves, moved, strict=True):
                self.store.append_log("Moved", f"from /{path.strip().lstrip('/')} to /{note.rel}", note.rel, note.title)
            return moved

    @by_author
    def describe_folder(self, path: str, description: str, *, author: str | None = None) -> Folder:
        """Change the one-line description of a folder ("/finance"), the line the librarian routes by."""
        with self.store.lock():
            return self.store.describe_folder(path, description)

    # -- the top-level areas: made, proposed, renamed and merged by users, never by the wiki ------------------

    @by_author
    def create_area(self, name: str, description: str, *, over_limit: bool = False, author: str | None = None) -> Folder:
        """Create a top-level folder by hand, counted in `cfg.max_top_folders`: InputError when the wiki has that many,
        unless `over_limit`. Otherwise as `create_folder` at "/"."""
        return self._create_folder("/", name, description, limit=True, over_limit=over_limit)

    def _room_for_area(self, over_limit: bool) -> None:
        roots = len(self.store.load().subfolders)
        if roots >= self.cfg.max_top_folders and not over_limit:
            raise InputError(
                f"the wiki already has {roots} top-level folders, the limit (max_top_folders): "
                "merge two of them, or confirm it over the limit"
            )

    @by_author
    def propose_area(self, label: str, description: str, notes: Sequence[str], *, author: str | None = None) -> Proposal:
        """Queue a top-level folder that `label` would name and `notes` would fill, for a later confirm.

        A note is given by its stable id, or by its path ("finance/pricing.md"), which is kept as its id.

        The wiki never proposes an area itself: this is how a user does. InputError for no name or description, a name
        a root already has, or no note, or a note the wiki does not have. Nothing is moved until `confirm_proposal`.
        """
        if not slugify(label, max_len=40, fallback=""):
            raise InputError("an area needs a name, in letters or digits")
        if not description.strip():
            raise InputError("an area needs a description: one line saying what belongs in it")
        if not notes:
            raise InputError("an area needs at least one note")
        with self.store.lock():
            tree = self.store.load()
            every = tree.all_notes()
            found = {n: next((x for x in every if x.id and n in (x.id, x.rel, "/" + x.rel)), None) for n in notes}
            if missing := [n for n, note in found.items() if note is None]:
                raise InputError(f"no note with id or path {', '.join(missing)}")
            ids = list(dict.fromkeys(note.id for note in found.values() if note and note.id))
            queue = read_proposals(self.cfg.bundle)
            slug = slugify(label, max_len=40)
            if tree.subfolder(slug) or any(p.status == OPEN and slugify(p.label, max_len=40) == slug for p in queue):
                raise InputError(f"/{slug} is taken: a top-level folder or an open proposal has that name")
            proposal = Proposal(label.strip(), " ".join(description.split()), ids)
            write_proposals(self.cfg.bundle, [*queue, proposal])
            self.store.append_log("Proposed area", f"{proposal.label} ({notes_count(len(ids))}), proposal {proposal.id}")
            return proposal

    def proposals(self, status: str | None = OPEN) -> list[Proposal]:
        """The queue of proposed areas, oldest first: the open ones, or those with this status ("confirmed", "dismissed"); None: all."""
        return [p for p in read_proposals(self.cfg.bundle) if status is None or p.status == status]

    @by_author
    def dismiss_proposal(self, proposal_id: str, *, author: str | None = None) -> Proposal:
        """Close an open proposal without doing anything. InputError for no open proposal with this id."""
        with self.store.lock():
            queue = read_proposals(self.cfg.bundle)
            proposal = self._open_proposal(queue, proposal_id)
            proposal.status = DISMISSED
            write_proposals(self.cfg.bundle, queue)
            self.store.append_log("Dismissed proposal", f"{proposal.label}, proposal {proposal.id}")
            return proposal

    @by_author
    def confirm_proposal(
        self, proposal_id: str, *, over_limit: bool = False, author: str | None = None
    ) -> tuple[Proposal, list[str]]:
        """Open the proposed area: create the root, counted in `cfg.max_top_folders`, and move into it the proposed notes
        that are still in the wiki; (the proposal, the paths they now have).

        Each moved note records the folder it came from (`moved_from`) and loses its `overflow` mark. Nothing else is
        touched, and nothing is rebuilt. InputError for no open proposal, a name taken meanwhile, none of the notes left,
        or the wiki already at the limit of top-level folders (unless `over_limit`); the proposal then stays open.
        """
        with self.store.lock():
            queue = read_proposals(self.cfg.bundle)
            proposal = self._open_proposal(queue, proposal_id)
            tree = self.store.load()
            if tree.subfolder(slugify(proposal.label, max_len=40)):
                raise InputError(f"/{slugify(proposal.label, max_len=40)} is taken: rename the proposal or the folder")
            self._room_for_area(over_limit)
            wanted = set(proposal.notes)
            present = [n for n in tree.all_notes() if n.id in wanted]
            if not present:
                raise InputError("none of the proposed notes is in the wiki any more: dismiss the proposal")
            folder, _ = self.store.create_folder(tree, proposal.label, proposal.description, log_it=False)
            moved = [n.rel for n in self.store.move_notes([(n.rel, folder.rel) for n in present], mark=True, root=tree)]
            proposal.status = CONFIRMED
            write_proposals(self.cfg.bundle, queue)
            shown = ", ".join(f"/{rel}" for rel in moved[:10]) + (f" and {len(moved) - 10} more" if len(moved) > 10 else "")
            text = f"{folder.description}: {notes_count(len(moved))} moved ({shown})"
            self.store.append_log("Confirmed area", text, f"{folder.rel}/{INDEX}", folder.label)
            return proposal, moved

    @staticmethod
    def _open_proposal(queue: list[Proposal], proposal_id: str) -> Proposal:
        found = next((p for p in queue if p.id == proposal_id and p.status == OPEN), None)
        if found is None:
            raise InputError(f"no open proposal {proposal_id}")
        return found

    @by_author
    def rename_root(self, path: str, new_name: str, *, author: str | None = None) -> Folder:
        """Rename a top-level folder ("/finance"): its notes go with it, links to and from them follow, the description stays.
        InputError for a folder that is not top-level, no name, or a name taken."""
        name = slugify(new_name, max_len=40, fallback="")
        if not name:
            raise InputError("a folder needs a name, in letters or digits")
        with self.store.lock():
            root = self._root_of(path)
            folder = self.store.move_folder(root.rel, name)
            self.store.append_log("Renamed folder", f"{root.label} to {folder.label}", f"{folder.rel}/{INDEX}", folder.label)
            return folder

    @by_author
    def merge_roots(self, source: str, target: str, *, author: str | None = None) -> Folder:
        """Move every note of the top-level folder `source` into the top-level folder `target` and delete `source`.

        Subfolders keep their structure (one `target` has too is merged), links follow, and each note records the folder it
        came from (`moved_from`). InputError for a folder that is not top-level, or the same twice.
        """
        with self.store.lock():
            a, b = self._root_of(source), self._root_of(target)
            if a.rel == b.rel:
                raise InputError(f"{a.label} cannot be merged into itself")
            count = self.store.merge_folders(a.rel, b.rel)
            self.store.append_log("Merged folders", f"{a.label} into {b.label}: {notes_count(count)} moved", f"{b.rel}/{INDEX}", b.label)
            return self.store.load().find(b.rel) or b

    def _root_of(self, path: str) -> Folder:
        """The top-level folder at `path`; InputError for any other."""
        rel = path.strip().strip("/")
        folder = self.store.load().find(rel) if rel else None
        if folder is None or "/" in rel:
            raise InputError(f"{path} is not a top-level folder of the wiki")
        return folder

    @by_author
    def delete_note(self, path: str, *, author: str | None = None) -> Deleted:
        """Delete a note ("finance/pricing.md"); links to it go from the other notes, and raw copies only it cites. When a raw copy
        deleted may hold the text of an entry `remember` kept (`_mark_journal`), that text goes from the journal too. With the search
        index complete the wiki is not read whole: the notes that link to it or cite its raw copies come from the index's links, the
        wiki listed under the lock (a note edited by hand a moment ago is read as it is), and the same notes change, the same way."""
        _not_pending(path)
        index = self._search.index
        if self._links_indexed():
            # the notes that link to it, or cite its raw copies, come from the index on disk (`SearchIndex.linking`, the wiki listed
            # under the lock, the notes it has not read as they are now among them): only its folder and those notes are read
            with self.store.session(), self.store.lock():
                self._filed_again()
                note = self.store.note_at(path.strip().lstrip("/"))
                remembered = self._remembered_raws([note]) if note is not None else []
                deleted = self.store.delete_note(path, linking=lambda targets: _notes_of(index.linking(self.store, targets)))
                tomb = self._mark_journal(set(remembered) & set(deleted.sources)) if remembered else None
            self._close_journal(tomb, deleted)
            return deleted
        # the wiki is read before the lock, in one of the places the memory allows, kept until the session's copy of it goes: the section
        # lists again only the folders changed meanwhile; with no place, the section reads it under the lock
        with self.store.session(), self.store.reading(index.notes()) as place:
            if place:
                self.store.load()
            with self.store.lock():
                self._filed_again()
                root = self.store.load()  # the copy read before the lock, with what changed since listed again: the store's delete takes it
                note = next((n for n in root.all_notes() if n.rel == path.strip().lstrip("/")), None)
                remembered = self._remembered_raws([note]) if note is not None else []
                deleted = self.store.delete_note(path, root=root)
                # at the end of the section, before it commits: undone with it if the process dies before, durable with it after
                tomb = self._mark_journal(set(remembered) & set(deleted.sources)) if remembered else None
        self._close_journal(tomb, deleted)
        return deleted

    def _links_indexed(self) -> bool:
        """Whether the index on disk can say which notes link to a note (`SearchIndex.linking`): its file is complete (`ready`). A file
        that cannot be read now says no: the wiki is read whole, as before."""
        import sqlite3  # with the index, not with the package

        index = self._search.index
        if index.path is None or not index.path.exists():
            return False
        try:
            return index.ready()
        except sqlite3.Error:
            return False

    def _remembered_raws(self, notes: list[Note]) -> list[str]:
        """The raw copies these notes cite that a `remember` may have filed (an origin of `remember`, or none): their text may be in the
        journal's segments too. A raw copy never moves, whatever moves the notes (a split, `move_note`, `rename_area`, `merge_areas`)."""
        found = []
        for resource in dict.fromkeys(r for n in notes for r in raw_sources(n.frontmatter)):
            with contextlib.suppress(OSError, ValueError):  # a raw copy that cannot be read (OKFDocumentError is a ValueError)
                origin = self.store.read_raw(resource)[0].get("origin")
                if not isinstance(origin, dict) or origin.get("source") == "remember":
                    found.append(resource)
        return found

    def _mark_journal(self, going: Collection[str] | None) -> str | None:
        """Inside the section that deletes: when a raw copy that goes (`going`, those a `remember` may have filed; None: every raw copy
        goes) may hold the text of an entry `remember` kept, the entries are done and their text is still in the journal's segments
        until those are reused. A tombstone of no key (it forgets no entry, and has no file to delete) is made durable now: in a section
        with an undo log at its end, from what it deleted (a process that dies before the commit has it undone with the section); in one
        without, before it deletes, as a purge's is. A process that dies once the section committed leaves it to the next one, which
        seals and reuses the journal; a tombstone left by one that died before costs a seal, never a text kept.
        Its completion zeroes what is done in the segments, what is open carried forward (`_close_journal`). The tombstone says it is
        of the journal alone (`journal`): its files are done, no undo log or index is its own, and the tombstones of the kind open
        together are completed with one seal (`filer.close_forget`), so a run of deletes does not seal once each. None: no tombstone."""
        if going is not None and not going:
            return None
        if not self._has_journal():
            return None
        hub = self._journal()
        hub.refresh()
        if not hub.closed_total:
            return None  # no entry was ever done: no text of one is in a raw copy
        nothing = _filer.key_hash(_filer.TEXT_KEY + os.urandom(16).hex())  # the hash of no key: no entry is forgotten
        tomb = hub.journal.append_entry("", state={"forget": {"kh": nothing, "files": True, "journal": True}}).id
        hub.refresh()
        hub.files_done.add(tomb)
        return tomb

    def _close_journal(self, tomb: str | None, deleted: Deleted) -> None:
        """Once the section that deleted committed: the journal is sealed and reused for the tombstone of `_mark_journal` by the filer of
        the process that holds the lease (within `filer.FORGET_GROUP`, with the other deletes of the run), or, in a process with no
        filer, when its wiki closes (`_finish_journal`); never in the call, which says "journal" in `deleted.pending`."""
        if tomb is not None:
            deleted.pending.append("journal")
            self._hand_over(refresh=False)  # `_mark_journal` read the journal after its tombstone: nothing of this call came since

    @by_author
    def delete_folder(self, path: str, *, author: str | None = None) -> Deleted:
        """Delete a folder ("/finance") with everything in it, as `delete_note` does for each note."""
        with self.store.lock(undo=False):  # moves or deletes whole folders: not covered by the undo log
            self._filed_again()
            root = self.store.load()
            folder = root.find(path)
            tomb = None
            if folder is not None and not folder.is_root:  # no undo log: the tombstone before anything is deleted
                gone = {n.rel for n in folder.all_notes()}
                cited = {r for n in root.all_notes() if n.rel not in gone for r in raw_sources(n.frontmatter)}
                tomb = self._mark_journal(set(self._remembered_raws(folder.all_notes())) - cited)
            deleted = self.store.delete_folder(path, root=root)
        self._close_journal(tomb, deleted)
        return deleted

    @by_author
    def clear(self, *, author: str | None = None) -> Deleted:
        """Empty the wiki: every note, folder, raw copy and archived version, and the sync cursors. Cannot be undone."""
        with self.store.lock(undo=False):  # moves or deletes whole folders: not covered by the undo log
            tomb = self._mark_journal(None)  # every raw copy goes: the journal's done entries go too
            self._search.close()
            self._sources.close()
            if txn.rebuild_interrupted(self.store.root):  # nothing is due any more, also when this is cut or a rebuild runs now
                txn.mark_rebuild(self.store.root, held=())
            deleted = self.store.clear()
            running = FileLock(self.store.root / J.JOURNAL_DIR / "rebuild.lock")
            if txn.rebuild_interrupted(self.store.root) and running.try_acquire():  # of one that runs now the mark stays until it ends
                txn.clear_rebuild(self.store.root)
                running.release()
        self._close_journal(tomb, deleted)
        return deleted

    def _external_markers(self) -> tuple[set[str], set[str]]:
        """Content hashes and origin keys of the wiki's external raw copies, read before a rebuild deletes them.

        A hash that also belongs to a non-external copy is omitted so `rebuild(raw_items())` keeps a text the user also said
        themselves as both external and the user's (its external item already carries `external=True`). For a sheet origin key
        "<base>#<sheet>", "<base>" is kept too so a rebuilt spreadsheet stays external if its sheets change."""
        hashes: set[str] = set()
        own_hashes: set[str] = set()
        keys: set[str] = set()
        for fm, text in self.store.raw_copies():
            h = content_hash(_as_ingested(fm, text))
            if fm.get("external") is not True:
                own_hashes.add(h)
                continue
            hashes.add(h)
            origin = _origin_of(fm)
            if origin is not None:
                keys.add(origin.key)
                if (base := _origin_base(origin)) is not None:
                    keys.add(base)
        if any(n.external and is_imported(n.frontmatter) for n in self.store.load().all_notes()):
            keys.add(AS_NOTES)  # no origin has this key: `check_rebuild` reads it in the mark
        return hashes - own_hashes, keys

    @by_author
    def rebuild(
        self,
        items: Iterable[Item],
        *,
        concurrency: int | None = None,
        on_result: Callable[[Item, IngestResult | Exception], None] | None = None,
        imported: bool = False,
        author: str | None = None,
    ) -> BatchReport:
        """File `items` again on the folders the wiki has: every note, raw copy, archived version and sync cursor goes, the
        folders stay with their descriptions, and the documents are filed (`ingest_many` with no plan) among them.
        The items of this wiki's `raw_items()` keep their raw copy, so a rebuild that stops loses none of them: of the copies
        read, only those not among the items go; those that arrived since are filed too, and those that cannot be read stay.

        No `plan` call is made, so with the same documents, summaries and classifier answers the notes go where they did
        before, apart from the ones that had moved by `_split` into folders that stay. The folders are fixed: a score under
        `tau_path` files the note in the best path's folder (no routing fallback to the LLM), "New subfolder" counts as
        "Here", no folder is created and none is split. Cannot be undone. A rebuild that
        stops (the report says why) leaves the folders and the notes filed so far; run it again to start over. With no item
        nothing is deleted, and the report has `stopped`. Nor with imported notes in the wiki, unless `imported` (see `check_rebuild`).
        InputError, with nothing changed, while another rebuild of the wiki runs, in any process.
        """
        running = FileLock(self.store.root / J.JOURNAL_DIR / "rebuild.lock")
        if not running.try_acquire():
            raise InputError("another rebuild of this wiki is running, and this one changed nothing: wait for that one to end")
        try:
            return self._rebuild(items, concurrency, on_result, imported)
        finally:
            running.release()

    def _rebuild(
        self,
        items: Iterable[Item],
        concurrency: int | None,
        on_result: Callable[[Item, IngestResult | Exception], None] | None,
        imported: bool,
    ) -> BatchReport:
        """`rebuild`, once no other runs."""
        batch = list(items)
        if not batch:  # it would only empty the wiki, with what arrived since the items were read
            files, unread = self.store.raw_files()
            if not files and not unread and not any(txn.read_rebuild(self.store.root)):  # of a rebuild that was cut nothing is left to
                txn.clear_rebuild(self.store.root)  # file; the mark that says which documents of a folder are external stays
            why = f"{len(unread)} raw copies cannot be read, and there is no other document" if unread else "there is no document"
            return BatchReport(stopped=f"{why} to file: nothing was done")
        root = self.store.root
        unreadable: list[str] = []
        txn.ensure_journal_dir(root)  # a wiki that is not there yet is made
        with self.store.lock(undo=False):  # moves or deletes whole folders: not covered by the undo log
            self.check_rebuild(batch, imported=imported)
            # A rebuild starts from nothing and, if it is interrupted, is done again from the start: no undo log for each document. A
            # durable mark says so, and it is made BEFORE anything is deleted (a crash between the two would leave an emptied wiki with
            # no sign); it is taken away when the rebuild has run to the end with nothing stopped or broken, after what it wrote is on
            # the disk, and `check` reports it until then.
            hashes, keys = self._external_markers()
            held = None
            if given := {i.origin.key for i in batch if i.origin and not _own(i, root)}:  # their raw copies go: run again, it follows them
                known_files = files_of(self.store.origin_keys(f"{LocalFolderSource.name}:", in_force=True))
                held = given & (known_files | txn.read_rebuild(root)[2])
            markers = txn.mark_rebuild(root, external_hashes=hashes, external_keys=keys, held=held)
            batch = [replace(item, external_markers=markers) for item in batch]
            drop: set[str] | None = None  # every raw copy goes
            if own := [i for i in batch if _own(i, root)]:
                known = frozenset[str]().union(*{i.known for i in own})
                files, unreadable = self.store.raw_files()
                late = [_as_copy(root, *file) for file in files if file[0] not in known]
                batch += [replace(item, external_markers=markers) for item in late]
                drop = set(known) - {i.copy for i in own}
            cursors = folder_cursors(self)
            self.store.clear(keep_folders=True, drop_raws=drop)
            for path, cursor in cursors.items():
                save_cursor(path, cursor)
        with self.store.undo_suspended():
            report = self.ingest_many(batch, concurrency=concurrency, on_result=on_result, plan=False)
        for resource in unreadable:
            report.results.append((Item(resource, text=""), InputError("cannot be read: left as it is")))
        if report.stopped is None and not any(isinstance(r, Exception) and not isinstance(r, InputError) for _, r in report.results):
            txn.sync_tree(self.store.root)
            # under the lock: a delete that has read the mark would write it again
            with self.store.written_later(), self.store.lock(undo=False):  # no note is written: nothing for the index
                txn.clear_rebuild(self.store.root)
        return report

    def check_rebuild(self, items: Iterable[Item], *, imported: bool = False) -> None:
        """Raise `InputError` when a `rebuild` with these items would spoil the notes `import_notes` took in: a model would write
        their texts again. `imported`: it is what the user wants. Not from a folder when some are external: which of its files made
        them is not known, and their words would become the user's."""
        root = self.store.root
        theirs = [n for n in self.store.load().all_notes() if is_imported(n.frontmatter)] if root.is_dir() else []
        if theirs and not imported:
            raise InputError(
                f"{len(theirs)} imported note(s) would be deleted and their texts written again by a model, with other words, folders, "
                "links and properties; what was changed in them here, and the words of a note that came with its sources and are not "
                "in them, would be lost: nothing was done. To do it all the same: "
                "`llmwiki2 rebuild --imported`, or `imported=True` from Python"
            )
        outside = any(n.external for n in theirs) or AS_NOTES in txn.read_rebuild(root)[1]  # there were, before a rebuild that was cut
        if outside and not all(_own(i, root) for i in items):
            raise InputError(
                "the wiki has imported notes that are external, and in a folder they would be taken for the user's words: nothing was "
                "done. Rebuild from the wiki's own copies, with no folder"
            )

    @by_author
    def purge(self, key: str, *, author: str | None = None, dry_run: bool = False) -> Purged | None:
        """Take a document out of the wiki for good, with everything written from it. None if no raw copy has this origin key.

        Deleted: its raw copies (a spreadsheet's sheets, "<key>#<sheet>", with it), their archived versions, and every note
        that cites one of them. A note that cites other documents too is deleted all the same, and those documents are
        filed again from their own raw copies, the way `rebuild` files them (`ingest_many` with no plan: on the folders there
        are, no folder made, none split), so no model is asked to take sentences out of a text: what was written from the
        document is not rewritten, it is gone. The links to the notes deleted go from the other notes, index.md is written
        again, and the lines of log.md that name a note or a raw copy deleted say "[purged]" in place of their text; a "Purged"
        line, with the author and without the document's title, is added. `check()` finds nothing wrong
        afterwards; the journal is cleaned just after (below), and a clean `check()` does not say that the text is gone from it:
        `pending` and `status()` do.
        The classifier's cache holds hashes and labels, never text: it stays.

        The entries `remember` kept under this key (`Receipt.key`) are forgotten too, filed or not, given up or not, with what they were
        filed into: the key a `remember` was given (its origin is "remember::<key>", which purge takes as well), or, without one,
        "text:<sha256 of the text>", which takes out the raw copies of that text saved with no origin.
        "pending:<id>" of an entry given up takes out that entry alone, with its text: it is in no note, and the notes of its key stay.
        A tombstone, durable before anything is deleted, holds the hash of the key, never the key; the segments of the journal that
        held the entries, and the records of the filings, are zeroed, and the undo log is zeroed whole. The journal's part (the seal, the
        reuse of its segments, `O`) is never done in the call: `pending` always says `"journal"`, and the filer of the process that holds
        the journal's lease does it at its next look, or, in a process with no filer, this wiki when it closes (`close`). Once it is done
        the text of the document is in no file of the wiki's folder (what the disk's own firmware keeps of blocks written before is not
        in reach of a file). The purge waits `FORGET_WAIT` seconds in all, whatever it waits for (the wiki's lock in each of its
        sections and in the filing again, the index, the vectors); the work of its sections does not count, the look at the index counts
        whole (it is short). Not in it, rare: an index file never built whole or of another schema, which the purge builds or makes
        again as a search would.
        What it could not do in that time is in `pending` too, and whoever completes the journal finishes it (a process that dies before
        is taken up by the next one): `"files"` another writer held the wiki all along, or a program holds a file of it, or an interrupted
        write cannot be undone yet (`held` says which of the two and what to do): only the tombstone is written and nothing else is done
        yet; `"undo"` the undo log is not zeroed, or `.llmw2/journal/conflicts` may still name the note (another program holds it);
        `"index"` a reader or a writer of another process held the index or the vectors.

        With `dry_run` nothing is changed: the report says what would go and what would be filed again. If filing the others
        again stops (a model failing, or the wiki's lock not coming in the wait) the report has `stopped` and `errors`: their old raw
        copies stay, no note cites them, and a `rebuild` files them. Cannot be undone.

        The wiki is read before its lock is taken, and the section that deletes lists again only the folders changed meanwhile, as a
        batch does: a citation of the purged copy added by hand, in place, while the purge waited for the lock (up to `FORGET_WAIT`) is
        not seen, and that note stays, citing a copy that is gone (`check` says so). The notes are found by what the store parsed of
        them, kept from the second session of the process on (a purge is one) and checked against each file's modification time,
        size, inode and change time. Limit: where there is no change time (Windows),
        a note another program rewrote in place with the same size and its old modification time put back by hand (`cp -p`,
        `rsync -t`) is not seen by a purge in a process that had parsed it before: it may keep a citation it did not know of, or be
        written over, until its size or time changes. A process that starts afresh parses every file, and the first purge of a CLI
        call is that. With the search index complete none of this: no tree is read, the notes that cite the copies, and those that
        link to them, come from the index's links (`SearchIndex.linking`), the wiki listed under the lock, so a citation added by hand
        meanwhile is seen.
        """
        with self.store.session():  # what the store reads in the first step it keeps for the last
            if (alone := self._given_up(key)) is not None:
                return self._purge_given_up(alone, dry_run)
            if dry_run:
                report = self._purge(key, True)
                queued = self._queued(key) if self._has_journal() else []
                if queued:
                    report = report or Purged()
                    report.entries = len(queued)
                return report
            queued = self._queued(key)
            hub = self._journal()
            kh = _filer.key_hash(_entry_key(key))
            # a purge cut before is taken up; not with an entry of the key still there: it came after that tombstone, which spares it
            left = next((t for t in hub.forgets() if t.forget is not None and t.forget.get("kh") == kh), None) if not queued else None
            # a purge of the key whose files are done already leaves nothing to do here: its journal is the filer's (or the close's)
            if not queued and not self._raws_of(key) and (left is None or (left.forget is not None and left.forget.get("files"))):
                self._not_held(key)
                return None
            tomb: list[str] = []

            def mark() -> None:
                # the tombstone is durable before anything is deleted, in the section that deletes (under the store's lock: a filer that
                # takes it up from the hash finds the files there, or gone, never half); a purge of the same key cut before is taken up
                if not tomb:
                    tomb.append(left.id if left is not None else hub.journal.append_entry("", state={"forget": {"kh": kh}}).id)

            def files_done() -> None:  # durable once the section that deleted committed: a filer that takes it up does not scan
                if tomb:
                    with contextlib.suppress(PermissionError):  # they are gone all the same, and the others are to be filed: a filer looks
                        hub.journal.append(J.T_FILED, {"id": tomb[0], "files": True})

            waits = WaitBudget(_filer.FORGET_WAIT)  # every wait of the purge, in one
            with self.store.waiting(waits):
                files, held = True, None
                try:
                    found = self._purge(key, False, mark, files_done)
                except _NOT_NOW as e:  # the section that deletes did not get the wiki, or could not delete a file: nothing is deleted
                    found, files, held = None, False, None if isinstance(e, LockBusy) else str(e)
                report = found or Purged()
                mark()  # no raw copy, or no lock: the tombstone alone, which whoever completes it takes up from the hash
                if files and found is None:
                    try:
                        with self.store.written_later(), self.store.lock(undo=False):  # no note is written: nothing for the index
                            if self._raws_of(key):  # one that came meanwhile is the scan's, at the next look
                                files = False
                            else:
                                files_done()
                    except _NOT_NOW as e:
                        files, held = False, None if isinstance(e, LockBusy) else str(e)
                hub.refresh()
                report.entries = len(queued)
                if not files:  # what a purge cut right after its tombstone leaves: the filer scans for the key and does the rest
                    report.pending, report.held = ["files", "undo", "journal", "index"], held
                    if hub.filer is not None:
                        hub.filer.kick()
                    return report
                return self._purged_files(report, tomb[0], waits)

    def _purged_files(self, report: Purged, tomb: str, waits: WaitBudget) -> Purged:
        """The end of a purge whose files are done: the undo log and the index are emptied here, within its wait, and the journal is left
        to the filer."""
        wiped = self._wipe_undo()
        if wiped:
            self._journal().files_done.add(tomb)
        with waits.wait() as wait:
            index_done = self._search.forget(self.store, wait)  # and the vectors' journal is cut
        index_done &= self._sources.forget(self.store)  # the passages of the copies purged, from the files of their index
        # the journal (seal, reuse, `O`) is the filer's, as for a delete: the tombstone is durable, the call does not pay the seal
        report.pending = [*([] if wiped else ["undo"]), "journal", *([] if index_done else ["index"])]
        report.held = None if wiped else txn.blocked(self.store.root)
        report.aside = txn.asides(self.store.root)
        self._hand_over()
        return report

    def _forget_cut(self, key: str) -> bool:
        """Whether a purge of this key wrote its tombstone and has files to delete still: asked again, it goes on."""
        kh = _filer.key_hash(key)
        return any(t.forget is not None and t.forget.get("kh") == kh and not t.forget.get("files") for t in self._journal().forgets())

    def _given_up(self, key: str) -> _filer.Entry | None:
        """The entry of "pending:<id>" when it was given up and nothing was filed from it."""
        if not key.startswith(PENDING) or not self._has_journal():
            return None
        hub = self._journal()
        hub.refresh()
        e = hub.entries.get(key.removeprefix(PENDING))
        return e if e is not None and e.given_up and not e.filed else None

    def _file_anyway(self, ident: str) -> None:
        """The user's word on a memory set aside as it seems to hold a secret: in the queue again, and filed with no such question."""
        e = self._given_up(PENDING + ident)
        if e is None or not e.secret:
            raise InputError(f"memory {ident} is not set aside for a secret: nothing was changed")
        if e.external:  # its words are not the user's, and may ask for the reply themselves
            raise InputError(f"memory {ident} is external, and no reply files it: remember it again without the secret, or forget it")
        hub = self._journal()
        if e.late or hub.superseded(e):  # filed now, the older text would pass for the newer
            raise InputError(f"a later memory with the key of {ident} is in force: forget this one with its id, or remember it again")
        hub.journal.append(J.T_ABANDON, {"id": ident, "again": True})
        hub.refresh()

    def _purge_given_up(self, e: _filer.Entry, dry_run: bool) -> Purged:
        """Take out one entry given up, by its id: no raw copy and no note has its text, so none is deleted, and the other versions of its
        key stay. Its tombstone names the entry in place of a key; the undo log, the index and the journal are emptied as for a key."""
        report = Purged(entries=1)
        if dry_run:
            return report
        journal = self._journal().journal
        tomb = journal.append_entry("", state={"forget": {"files": True, "ids": [e.id]}}).id
        journal.append(J.T_DONE, {"id": e.id})  # a process of 2.1 does not read `ids`: it would carry the text forward
        self._journal().refresh()
        waits = WaitBudget(_filer.FORGET_WAIT)
        with self.store.waiting(waits):
            return self._purged_files(report, tomb, waits)

    def _hand_over(self, *, refresh: bool = True) -> None:
        """A tombstone was written: the filer of this process, if one runs, looks at it now; the filer of another process that holds the
        lease sees it at its next look; with none, this wiki completes it when it closes (`_finish_journal`). `refresh` false: the caller
        read the journal after the tombstone (`_mark_journal`), and it is not read again."""
        hub = self._journal()
        if refresh:
            hub.refresh()
        if hub.filer is not None and hub.filer.is_alive() and not hub.filer.stopping:
            hub.filer.kick()
        hub.notify()

    def _finish_journal(self) -> bool:
        """The tombstones left open in the journal (deletes and purges whose closing is the filer's, a purge cut, a reader that held the
        index), completed here when the lease is free, as the filer would: what a process with no filer (the command line, a script)
        wrote is sealed before it goes. Whether none is left open."""
        hub = self._journal()
        hub.refresh()
        if not hub.forgets():
            return True
        lease = FileLock(self.store.root / J.JOURNAL_DIR / "filer.lock")
        if not lease.try_acquire():
            return False  # the filer that holds it completes them
        try:
            for t in list(hub.forgets()):
                hub.refresh()
                now = hub.entries.get(t.id)
                if now is not None and not now.done and not (self._unanswered and not (now.forget or {}).get("files")):
                    self._finish_forget(now)
        except _NOT_NOW:  # the rest at the next look of a filer
            pass
        finally:
            lease.release()
        hub.refresh()
        return not hub.forgets()

    def _queued(self, key: str) -> list[_filer.Entry]:
        hub = self._journal()
        hub.refresh()
        return hub.with_key(_entry_key(key))

    def _has_journal(self) -> bool:
        return any(self.store.root.joinpath(J.JOURNAL_DIR).glob("*.wal"))

    def _raws_of(self, key: str) -> list[str]:
        """Every raw copy of a key ("/raw/…"): an origin's (with a spreadsheet's sheets), or, for "text:<sha256>", the copies of that text
        saved with no origin."""
        if key.startswith(_filer.TEXT_KEY):
            return self.store.unclaimed_raws("sha256:" + key.removeprefix(_filer.TEXT_KEY))
        keys = [key, *sorted(self.store.origin_keys(key + "#"))] if is_spreadsheet(key) else [key]
        if not key.startswith(_REMEMBERED):
            keys.append(_REMEMBERED + key)  # the origin of what `remember` was given this key for
        return list(dict.fromkeys(r for k in keys for r in self.store.origin_raws(k)))

    def _purge_keys(self) -> set[str]:
        """Every key `purge` takes: the origins, a spreadsheet's own key (its sheets are "<key>#<sheet>"), and "text:<sha256>" for each
        text saved with no origin."""
        keys = files_of(self.store.origin_keys(""))
        keys |= {_filer.TEXT_KEY + h.removeprefix("sha256:") for h in self.store.unclaimed_hashes()}
        return keys

    def _wipe_undo(self) -> bool:
        """Zero the undo log whole, and take what is gone out of the file of conflicts; False when the purge's wait for the wiki's lock
        ran out (`WikiStore.waiting`), or another program holds one of the two."""
        try:
            # no section is open: the undo log of the purge's own sections is zeroed whole; no note is written, nothing for the index
            with self.store.written_later(), self.store.lock(undo=False):
                txn.wipe(self.store.root)
        except _NOT_NOW:
            return False
        return True

    def _finish_forget(self, tomb: _filer.Entry, waits: WaitBudget | None = None) -> bool:
        """The filer holds the lease and found a tombstone with no `O` (a purge that another process left pending, or that died): what the
        purge does, again, from the hash of the key (the raw copies still there say which key it is), then the journal. Each step can be
        done twice. `waits`: a purge that completes it within its own wait (LockBusy when the wiki's lock does not come); None, the
        filer: the locks as long as they take."""
        assert tomb.forget is not None
        hub = self._journal()
        if tomb.forget.get("journal"):  # a delete's (`_mark_journal`): only the journal is its own, its section committed or not
            return _filer.close_forget(hub, tomb)
        if not tomb.forget.get("files"):
            # a purge deleting now holds it, and says its files are done before it lets go; no note is written, nothing for the index
            with self.store.written_later(), self.store.lock(undo=False):
                hub.refresh()
        if not tomb.forget.get("files"):  # the purge did not say its files were done: it was cut, and the hash says which key it was
            kh = str(tomb.forget.get("kh", ""))
            with self.store.session():
                for key in sorted(k for k in self._purge_keys() if _filer.key_hash(_entry_key(k)) == kh):
                    self._purge(key, False)
            hub.journal.append(J.T_FILED, {"id": tomb.id, "files": True})
            hub.refresh()
        if tomb.id not in hub.files_done:  # once per tombstone in a process: a look again for the index alone does not wipe again
            if not self._wipe_undo():
                raise LockBusy("the undo log, or the file of conflicts, is not emptied yet")
            hub.files_done.add(tomb.id)
        if waits is None:
            index_done = self._search.forget(self.store, None)  # the readers not waited for: the filer looks again later
        else:
            with waits.wait() as wait:
                index_done = self._search.forget(self.store, wait)
        index_done &= self._sources.forget(self.store)  # the passages of the copies purged, from the files of their index
        return _filer.close_forget(hub, tomb, complete=index_done) and index_done

    def _purge(
        self, key: str, dry_run: bool, mark: Callable[[], None] | None = None, done: Callable[[], None] | None = None
    ) -> Purged | None:
        rewrites = self.store.log_rewrites
        if not dry_run:
            self._not_held(key)
        report = self._purge_files(key, dry_run, mark, done)
        if report is not None:
            report.log_rewritten = self.store.log_rewrites > rewrites
        return report

    def _purge_files(
        self, key: str, dry_run: bool, mark: Callable[[], None] | None = None, done: Callable[[], None] | None = None
    ) -> Purged | None:
        """`mark` runs inside the section that deletes, before it does; `done` once that section committed (under the lock). Called in a
        session: the wiki is read before the lock, and the section lists again only the folders changed meanwhile; with the index complete
        (`_links_indexed`) no tree is read: the notes that cite the copies, and those near them, come from it (`_citing`)."""
        by_index = self._links_indexed()
        # the wiki read before the lock, or with no place under it; none needed by the index
        reading = contextlib.nullcontext(False) if by_index else self.store.reading(self._search.index.notes())
        with reading as place:
            if place and self._raws_of(key):
                self.store.load()
            with self.store.lock(after_commit=None if dry_run else done):
                raws = self._raws_of(key)
                if not raws:
                    return None
                if mark is not None and not dry_run:
                    mark()
                near = self._citing(raws) if by_index else None
                if near is None:
                    root: Folder | None = self.store.load()
                    assert root is not None
                    notes = [n for n in root.all_notes() if set(raws).intersection(raw_sources(n.frontmatter))]
                    listed, kept_near, others_of = [n.rel for n in root.all_notes()], None, root.all_notes()
                else:
                    root = None
                    notes, kept_near, listed = near
                    others_of = kept_near  # the notes that cite the raw copies the purged ones cite: what `_purged` asks about
                others = self._cited_by(notes, set(raws))  # read before anything is deleted
                gone_rels = {n.rel for n in notes}
                elsewhere = {r for n in others_of if n.rel not in gone_rels for r in raw_sources(n.frontmatter)}  # filing adds none
                report = Purged(refiled=[_named(item) for item, _ in others])
                if dry_run:
                    went = {n.rel for n in notes}
                    report.notes, report.sources = sorted(went), raws
                    report.folders = [f"/{rel}" for rel in self.store.vacated(notes)]
                    report.described = self._described(notes, report.folders)
                    went_archived = self.store.archived_of(went.__contains__, raws)
                    report.archived = [f"/{p.relative_to(self.store.root).as_posix()}" for p in went_archived]
                    return report
                kept = {r for _, olds in others for r in olds}
                deleted = self.store.purge_notes(root, notes, raws, keep=kept, kept=kept_near)
                report.notes, report.sources = deleted.notes, deleted.sources
                report.archived, report.unlinked = deleted.archived, deleted.unlinked
                report.folders, report.left = deleted.folders, deleted.left
                report.described = self._described(notes, [*deleted.folders, *deleted.left])
                # a link is written "[title](path)", and a raw copy's file name holds the title: all are names of the note
                report.log_lines = self.store.scrub_log(
                    [
                        *deleted.notes,
                        *(f"[{n.title}](" for n in notes),
                        *(PurePath(r).name for r in deleted.sources),
                        *(f"({label.strip('/')}/{INDEX})" for label in [*deleted.folders, *deleted.left]),  # "Created folder" and the like
                    ],
                    spare={rel for rel in listed if rel not in gone_rels},  # a note that stays keeps its lines
                )
        filed: set[int] = set()
        if others:
            with self.store.written_later():  # the index takes them at the end of the purge (`NoteSearch.forget`), within its wait
                try:
                    refiled = self.ingest_many([item for item, _ in others], plan=False)
                except _NOT_NOW as e:  # the wait ran out outside the filing of a document: none is counted filed, all keep their copies
                    refiled = BatchReport(not_done=[item for item, _ in others], stopped=str(e))
            report.stopped = refiled.stopped
            report.errors = [(_named(item), str(r)) for item, r in refiled.results if isinstance(r, Exception)]
            report.errors += [(_named(item), "not filed: the run stopped") for item in refiled.not_done]
            report.filed = [r.note for _, r in refiled.results if isinstance(r, IngestResult) and r.note]
            filed = {id(item) for item, r in refiled.results if isinstance(r, IngestResult)}
        try:
            self._purged(key, report, others, filed, elsewhere)
        except _NOT_NOW as e:  # the purge's wait is over, or a file is held: the raw copies those had before stay, no note cites them
            report.stopped = report.stopped or str(e)
        return report

    @staticmethod
    def _described(notes: list[Note], gone: list[str]) -> list[str]:
        """The folders of `notes` that are not in `gone` (labels): they stay, and may carry words written from the notes."""
        return sorted({f"/{where}" for n in notes if (where := n.rel.rpartition("/")[0]) and f"/{where}" not in gone})

    def _purged(self, key: str, report: Purged, others: list[tuple[Item, list[str]]], filed: set[int], elsewhere: set[str]) -> None:
        """The last section of a purge: the old raw copies of what was filed again go, and the log says it."""
        with self.store.lock():
            if filed:  # the old raw copies of what was filed again go, unless a note still cites them
                old = [
                    r for item, olds in others if id(item) in filed for r in olds
                    if r not in elsewhere and not (isinstance(item, _Copy) and r == item.copy)  # the copy its new note cites
                ]
                gone = Deleted()
                self.store.remove_raws(old, gone)
                report.sources += gone.sources
                report.log_lines += self.store.scrub_log(PurePath(r).name for r in gone.sources)
            digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]  # the key may name the document: only a reference to it
            self.store.append_log(
                "Purged",
                f"origin {digest}: {len(report.notes)} notes, {len(report.sources)} raw copies and {len(report.archived)} archived "
                f"versions deleted, {len(report.refiled)} other documents filed again",
            )

    def _citing(self, raws: list[str]) -> tuple[list[Note], list[Note], list[str]] | None:
        """Under the lock, from the index (`SearchIndex.linking`): the notes that cite one of `raws`, each in its folder as `load` gives it;
        the notes that link to those or cite their raw copies (`_delete(kept=)`); every note of the wiki as listed. None when the index
        cannot say: the caller reads the whole wiki."""
        linked = self._search.index.linking(self.store, raws)
        if linked is None:
            return None
        folders: dict[str, Folder | None] = {}
        notes = [n for n in self.store.notes_at(linked.notes, folders) if set(raws).intersection(raw_sources(n.frontmatter))]
        gone = {n.rel for n in notes}
        more = linked.more([*gone, *{r for n in notes for r in raw_sources(n.frontmatter)}]) if notes else []
        if more is None:
            return None
        return notes, self.store.near(more, gone, folders), linked.listed

    def _cited_by(self, notes: list[Note], purged: set[str]) -> list[tuple[Item, list[str]]]:
        """The other documents the notes cite, as `rebuild` would file them (an origin from its latest raw copy, a copy with no
        origin once per text), each with the raw copies of it that the notes cite."""
        copies: dict[str, tuple[dict[str, Any], str]] = {}
        groups: dict[str, list[str]] = {}  # an origin's key, else the text's hash -> the raw copies of it cited
        for resource in dict.fromkeys(r for n in notes for r in raw_sources(n.frontmatter) if r not in purged):
            copies[resource] = self.store.read_raw(resource)
            fm, text = copies[resource]
            origin = _origin_of(fm)
            groups.setdefault(origin.key if origin else content_hash(_as_ingested(fm, text)), []).append(resource)
        found: list[tuple[str, tuple[Item, list[str]]]] = []
        keyed = [g for g, rs in groups.items() if _origin_of(copies[rs[0]][0]) is not None]
        latest_of = self.store.origins_raws(keyed)  # one look at the raw copies for all the origins
        for group, resources in groups.items():
            latest = max(resources, key=lambda r: r[:20])  # a text kept twice is where it came last
            if group in latest_of:
                newest = ""
                for resource in latest_of[group]:  # as in `raw_items`: one of an earlier day than another before it changed nothing
                    copies.setdefault(resource, self.store.read_raw(resource))
                    if not (day := source_day(copies[resource][0])) or day >= newest:
                        latest = resource
                    newest = max(newest, day)
            found.append((latest[:20], (_as_copy(self.store.root, latest, *copies[latest]), resources)))
        return [item for _, item in sorted(found, key=lambda f: f[0])]

    def notes_without_copy(self) -> int:
        """The notes with no raw copy (written by hand): a `rebuild` cannot make them again."""
        return sum(not raw_sources(n.frontmatter) for n in self.store.load().all_notes())

    def raw_items(self) -> list[Item]:
        """The wiki's own raw copies as items for `rebuild`, read now (a rebuild deletes them): the text as it was ingested.

        An origin is filed once, from the version its note has; a copy with no origin, once per text. The title is the copy's, and the
        origin and the resource are kept, so a later `sync` of the same folder finds each document already filed. They come in the order
        they had arrived, which `rebuild` keeps. A document
        marked deleted at its source is filed again as any other, and keeps its mark.
        """
        files = self.store.raw_files()[0]
        known = frozenset(resource for resource, _, _ in files)
        # in the order the copies arrived: a key that comes again takes the place of its last copy
        # by an origin's key, else (the text's hash, external or not): with the latest day of the versions so far
        kept: dict[str | tuple[str, bool], tuple[int, Item, str]] = {}
        for resource, fm, text in files:
            item = _as_copy(self.store.root, resource, fm, text, known)
            # a text known both as external and as the user's stays both
            key = item.origin.key if item.origin else (content_hash(item.text or ""), item.external)
            seq: int = fm["seq"] if item.origin and isinstance(fm.get("seq"), int) else 0
            day = source_day(vars(item)) if item.origin else ""
            last, other, newest = kept.pop(key, (seq, item, day))
            # the last that arrived, but one of an earlier day than another before it, which changed nothing in the note
            stays = day < newest if day and newest and day != newest else seq < last
            kept[key] = (max(seq, last), other if stays else item, max(day, newest))
        return [item for _, item, _ in kept.values()]

    def find_note(self, note_id: str) -> Note | None:
        """The note of the tree with this stable `id` (archived copies are not searched), or None."""
        return next((n for n in self.store.load().all_notes() if n.id == note_id), None)

    @by_author
    def audit_routes(
        self, min_confidence: float = AUDIT_MIN, apply: bool = False, *, author: str | None = None
    ) -> list[RouteProposal]:
        """The notes the CROW classifier would file in another folder today, with the probability it gives that folder.

        Each note of the tree gets the one flat Choice `route` asks (every folder, and None of these), never the LLM and
        never the per-level routing: a note whose Choice ends in "None of these" gets no proposal, and no LLM call is
        made. A proposal needs a folder that is neither the note's own, nor below it (moving a note deeper into its own branch
        was most of the wrong proposals measured), nor above it (a note is never moved up, out of a subfolder: that would
        undo a plan or a split), and a top probability `>= min_confidence`; so it is a move to another branch.
        With `apply`, each proposal is carried out with `move_note`, one at a time under the lock; `applied` says which moved.
        ConfigError in classic mode or without a classifier.
        """
        if self.cfg.mode != "crow" or self.classifier is None:
            raise ConfigError("the routing audit needs CROW mode and its classifier")
        self._require_classifier()
        ctx = StepContext(self.llm, self.classifier, self.prompts, self.cfg, system_prompt="librarian/system")
        root = self.store.load()
        proposals: list[RouteProposal] = []
        for note in root.all_notes():
            if note.folder is not None and not note.folder.is_routable:  # nothing leaves a closed folder by itself
                continue
            ctx.decisions = []
            ctx.flat_answers = {}  # the flat Choice is kept for one note at a time, not for the whole audit
            cand = Candidate(note.title, note.summary, note.tags, note.main_body())
            routed = steps_crow.audit_route(ctx, root, cand)
            current = note.folder.label if note.folder else "/"
            if routed is None or routed[0].label == current or routed[1] < min_confidence:
                continue
            if current != "/" and routed[0].label.startswith(current + "/"):  # deeper in its own branch: a tidy-up, not a misroute
                continue
            if current.startswith(routed[0].label.rstrip("/") + "/"):  # up in its own branch: never undo a plan or a split
                continue
            proposals.append(RouteProposal(note.rel, note.id, note.title, current, routed[0].label, routed[1]))
        if apply:
            for proposal in proposals:
                try:
                    with self.store.lock():
                        self.store.move_note(proposal.path, proposal.proposed)
                    proposal.applied = True
                except InputError:  # the note went meanwhile, or is already there: the others go on
                    continue
        return proposals

    def taxonomy_health(self, min_filed: int = HEALTH_MIN_FILED, max_share: float = HEALTH_MAX_SHARE) -> list[FolderHealth]:
        """Per folder and month of `log.md`: notes filed, new subfolders opened and fallbacks, flagged when they are too many.

        Reads the log alone, no model. A row is flagged when `filed >= min_filed` and
        `(new_subfolders + fallbacks) / filed > max_share`: a folder that keeps needing subfolders or the LLM's help.
        """
        path = self.store.root / LOG
        text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        return taxonomy_health(text, min_filed, max_share)

    def check(self) -> list[Problem]:
        return check(self.cfg.bundle)

    def log(self, limit: int = 50) -> list[str]:
        """The last `limit` lines of `log.md`, newest first (`* **Created**: [Title](path) - …`), read from the end of the file.
        The file itself is in the order of arrival, oldest first."""
        return self.store.recent_log(limit)

    @property
    def usage(self) -> UsageReport:
        return self.tracker.snapshot()


def _notes_of(linked: Linked | None) -> list[str] | None:
    return None if linked is None else linked.notes


def _hit_status(lines: str) -> str:
    """`Hit.status` from `arcs.status`: superseded, partly superseded, or in force, amended (without "Status: "); "" otherwise."""
    first = lines.splitlines()[0] if lines else ""
    if not first.startswith("Status: "):
        return ""
    text = first.removeprefix("Status: ")
    return "" if text.startswith("checked against") else text


def _not_pending(path: str) -> None:
    """An entry not filed yet (`pending:<id>`) is not a note: it is forgotten with its key (`purge`), not moved or deleted."""
    if path.strip().startswith(PENDING):
        raise InputError(f"{path} is a memory not filed yet: forget it with its key (purge), it cannot be moved or deleted")
