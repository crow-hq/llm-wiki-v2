# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`sync`: apply a connector's changes to a wiki, resuming from the cursor left by the last run."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import functools
import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from llmw2.agents.steps import CLASSIC, check_extract
from llmw2.batch import BatchReport, Item
from llmw2.bundle import txn
from llmw2.bundle.files import extract_text, html_as_it_was, is_spreadsheet
from llmw2.bundle.origin import OriginRecord
from llmw2.bundle.origin_index import Known
from llmw2.bundle.store import SYNC_DIR, authored, current_author, write_atomic
from llmw2.bundle.tree import slugify
from llmw2.errors import InputError, NoteChanged, ReplyInvalid
from llmw2.sources.base import Change, SourceConnector
from llmw2.sources.local import LEFT_OUT, REBUILT, LocalFolderSource, after_rebuild

if TYPE_CHECKING:
    from llmw2.wiki import Wiki


@dataclass
class SyncReport:
    created: int = 0
    merged: int = 0
    unchanged: int = 0  # fetched, but its content was already filed
    removed: int = 0
    skipped: int = 0  # not fetched (same version), or a removal of something never filed
    errors: list[tuple[str, str]] = field(default_factory=list)  # (origin key, message) of items that could not be filed
    stopped: str | None = None  # why the sync ended before the last page (a model failing); None when it ran to the end
    # the notes the limit on top-level folders sent to the likeliest root: note, root, p_none, p_root (see `batch.deviations`)
    deviations: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[tuple[str, str]] = field(default_factory=list)  # (path, reason) of what the source passed over
    passed_over: dict[str, Any] = field(default_factory=dict)  # how many files a folder's listing left out, and why (`LocalFolderSource`)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        if self.deviations:  # only when there are any: a report without deviations reads as it always did
            out["deviated"] = len(self.deviations)
        else:
            del out["deviations"]
        for name in ("warnings", "passed_over"):
            if not out[name]:
                del out[name]
        return out

    def add(self, done: BatchReport) -> None:
        """Count a filed batch: what became of each document, the deviations, and why it stopped."""
        retry = 0  # documents whose model replies were unusable or that met a changed note: likely to pass on another run
        for item, result in done.results:
            if isinstance(result, Exception):
                self.errors.append((item.origin.key if item.origin else item.filename, str(result)))
                retry += isinstance(result, ReplyInvalid | NoteChanged)
            else:
                setattr(self, result.action, getattr(self, result.action) + 1)
        self.deviations += done.deviations
        self.stopped = done.stopped
        if retry and self.stopped is None:  # the page is done, but its cursor is not saved: the next run retries them
            self.stopped = f"unusable replies or notes changed meanwhile for {retry} document(s), listed in errors: run again to retry them"


def _follow(wiki: Wiki, connector: SourceConnector, since: Known | None = None) -> tuple[set[str], dict[str, Any]]:
    """Tell a connector that leaves files out which ones the wiki already holds: their notes would no longer be kept up to date. Those a
    rebuild that stopped has not filed yet are held too: their ids, given back with what `save_cursor` is to keep. It reads every raw copy;
    with `since`, what was kept, those written after it, and every one only when a file that the cursor lists is not listed any more."""
    if not hasattr(connector, "followed"):
        return set(), {}
    start = f"{connector.name}:{connector.account}:"
    due = {key for key in txn.read_rebuild(wiki.store.root)[2] if key.startswith(start)}
    since = None if due else since
    at, copies = wiki.store.origins_in_force(start, since)
    kept: dict[str, Any] = {"raw": at, "held": copies}
    if due:
        due = {key.removeprefix(start) for key in due - files_of(wiki.store.origin_keys(start))}

    def ask() -> set[str]:
        kept["held"] = wiki.store.origins_in_force(start)[1]
        return files_of(set(kept["held"].values()))

    connector.followed = files_of({*copies.values(), *due})  # a file at the path of one gone is new
    if isinstance(connector, LocalFolderSource):
        connector.ask = ask if since is not None else None
    return due, kept


def _lists_a_folder(connector: SourceConnector) -> bool:
    """Whether its cursor is that of `LocalFolderSource`: one of another form is its source's alone."""
    return isinstance(connector, LocalFolderSource) and type(connector).changes is LocalFolderSource.changes


def files_of(keys: set[str]) -> set[str]:
    """`keys`, and those of the spreadsheets whose sheets they are."""
    return keys | {book for key in keys for i, char in enumerate(key) if char == "#" and is_spreadsheet(book := key[:i])}


def documents(connector: SourceConnector, wiki: Wiki | None = None) -> list[Item]:
    """Every document the connector lists now, as items for `Wiki.rebuild`: the same origins `sync` files them under. With `wiki`, those
    it holds already are listed also when `.gitignore` or `exclude` leave them out now, as `sync` does."""
    if wiki is not None:
        _follow(wiki, connector)
    listed = [c for c in _latest(connector, None).values() if c.kind == "upsert"]
    items = [Item(c.filename, fetch=functools.partial(connector.fetch, c), origin=c.origin, fields=dict(c.fields)) for c in listed]
    if unread := getattr(connector, "unread", None):  # a rebuild deletes first: it needs every document
        raise InputError(f"cannot be read: {', '.join(sorted(unread))}. Nothing was done.")
    if try_open := getattr(connector, "try_open", None):  # and each one must open, before anything is deleted
        for change in listed:
            try:
                try_open(change)
            except OSError as e:
                raise InputError(f"cannot be read: {change.origin.id}: {e.strerror or e}. Nothing was done.") from e
    return items


def _latest(connector: SourceConnector, cursor: str | None) -> dict[str, Change]:
    """The last change of each origin from `cursor` to the end, pages included; nothing is fetched and no cursor is saved."""
    last: dict[str, Change] = {}
    given = None
    while True:
        batch = connector.changes(cursor)
        before, given = given, (batch.cursor, batch.changes)
        if batch.more and given == before:
            raise InputError(f"{_stuck(connector)}. Nothing was done.")
        for change in batch.changes:
            last[change.origin.key] = change
        cursor = batch.cursor
        if not batch.more:
            return last


def _stuck(connector: SourceConnector) -> str:
    """Why a connector that gives the page it gave last, and says there is more, is not asked again: it would never end."""
    return f"the source {connector.name} ({connector.account}) says there is more and gives the same page again"


def sync(
    wiki: Wiki,
    connector: SourceConnector,
    *,
    concurrency: int | None = None,
    max_cost: float | None = None,
    purge_removed: bool = False,
    author: str | None = None,
    external: bool = False,
) -> SyncReport:
    """Bring the wiki up to date with `connector`, one page of changes at a time.

    An item that cannot be read (unsupported type, scanned PDF) goes into `errors` and the sync goes on. A page is
    filed with `Wiki.ingest_many`, so `concurrency` (default `cfg.concurrency`) documents are prepared at once.
    A model failure stops the sync: the report comes back with `stopped` set, and the cursor stays at the last page
    that was finished, so the next run resumes there and does not pay again for what was filed. A document whose
    model replies stay unusable (ReplyInvalid), or that needs a note which changed on disk meanwhile (NoteChanged, counted
    as `conflicts` by the batch), is in `errors` and the rest of its page is filed; the sync then stops
    at the end of that page, so the next run retries only that document. A document that always fails thus keeps a
    connector with several pages from going past its page. A missing key raises ConfigError.

    `max_cost` (USD, above 0) caps what this sync spends, in the cost the provider reports: before each model request the
    spending is checked, and once it reaches the cap the sync stops like on any model failure (`stopped` says "spending
    cap", the cursor stays at the last page finished), so a later run goes on without paying again for what was filed.
    The cap is passed by at most the calls already on their way. A provider that reports no cost (Ollama) never reaches it.
    The documents filed and the cost of each sync are kept (`estimate` uses them).

    A document removed at its source is marked as such and its notes stay (`Wiki.mark_removed`); with `purge_removed` it is
    purged instead (`Wiki.purge`): its raw copies, archived versions and notes are deleted, and the other documents those
    notes held are filed again. A purge that cannot file them again is in `errors`, and stops the sync like a failing model.

    `author` (default: the wiki's) is who the sync is made for: the log lines it writes end with ` · by <author>`.
    """
    if max_cost is not None and not max_cost > 0:
        raise InputError(f"max_cost must be above 0, got {max_cost}")
    with authored(author or current_author() or wiki.author):
        return _sync(wiki, connector, concurrency, max_cost, purge_removed, external)


def _sync(
    wiki: Wiki,
    connector: SourceConnector,
    concurrency: int | None,
    max_cost: float | None,
    purge_removed: bool,
    external: bool = False,
) -> SyncReport:
    wiki.init()
    state = _state_path(wiki, connector)
    cursor = _load_cursor(state)
    report = SyncReport()
    with wiki.tracker.span() as used:  # the sync's own calls and its lanes, not other work on the same tracker
        try:
            with wiki.tracker.limit(max_cost), wiki.store.session():  # one session of the store: the tree is read whole once
                due, kept = _follow(wiki, connector, _load_kept(state, connector))
                if due and _lists_a_folder(connector):  # one gone that no sync has listed is found gone too
                    cursor = json.dumps(dict.fromkeys(due, f"{REBUILT}0-0") | json.loads(cursor or "{}"))
                given = None
                while True:
                    batch = connector.changes(cursor)
                    before, given = given, (batch.cursor, batch.changes)
                    if batch.more and given == before:
                        report.stopped = f"{_stuck(connector)}: what came before it is done"
                        return report
                    # a connector may give a batch of its own with no `warnings`, and each page of a folder has the same
                    report.warnings += [w for w in getattr(batch, "warnings", []) if w not in report.warnings]
                    report.passed_over = getattr(connector, "passed_over", {})
                    _apply(wiki, connector, batch.changes, report, concurrency, purge_removed, external)
                    if report.stopped:
                        if max_cost is not None and not report.created + report.merged and "spending cap" in report.stopped:
                            # a page is read and planned whole before its first document is filed: a cap under that cost files
                            # nothing, and each run would pay it again
                            page, cost = len(batch.changes), used.llm.cost_usd + used.classifier.cost_usd
                            report.stopped += (
                                f"; nothing was filed: the cap is under what reading and planning a page of {page} changes costs"
                                f" (${cost:.4f} so far)"
                            )
                        return report
                    cursor = batch.cursor
                    save_cursor(state, cursor, kept if _lists_a_folder(connector) else None)
                    if not batch.more:
                        return report
        finally:
            _remember(wiki, report.created + report.merged, used.llm.cost_usd + used.classifier.cost_usd)


def estimate(wiki: Wiki, connector: SourceConnector) -> dict[str, Any]:
    """What a `sync` would file now, and about what it would cost, without fetching or filing anything.

    `documents` is how many the connector lists from the saved cursor that the wiki does not already hold at that version.
    `est_cost` is that many times the average cost per document of the syncs kept in the wiki's history (USD, the cost the
    providers reported), or None when there is none yet (`basis` is then "no history"): set `max_cost` on the first run.
    `folders` counts them by folder, two levels down, when they are in more than one, and `passed_over` is the report's.
    """
    state = _state_path(wiki, connector)
    _follow(wiki, connector, _load_kept(state, connector))
    found = [change for change in _latest(connector, _load_cursor(state)).values() if change.kind == "upsert"]
    known = wiki.store.find_origins(change.origin.key for change in found)
    new = [change.origin.id for change in found if not _same_version(wiki, change, known)]
    n = len(new)
    folders = dict(Counter("/".join(rel.split("/")[:-1][:2]) or "." for rel in new).most_common())
    more = {"folders": folders if len(folders) > 1 else {}, "passed_over": getattr(connector, "passed_over", {})}
    more = {name: value for name, value in more.items() if value}
    past = [e for e in _history(wiki) if e["documents"] > 0]
    if not past:
        return {"documents": n, "est_cost": None, "basis": "no history", **more}
    filed = sum(e["documents"] for e in past)
    mean = sum(e["cost_usd"] for e in past) / filed
    return {"documents": n, "est_cost": n * mean, "basis": f"{len(past)} past sync(s): {filed} documents, ${mean:.4f} each", **more}


def _same_version(wiki: Wiki, change: Change, known: dict[str, OriginRecord]) -> bool:
    """Whether the wiki already holds this change's version of its origin, and no purge is to delete it. `known`: what it holds."""
    held = known.get(change.origin.key)
    same = held is not None and not held.removed and bool(change.origin.version) and held.version == change.origin.version
    return same and not wiki._purging(change.origin.key)


def _moved(wiki: Wiki, connector: SourceConnector, change: Change, external: bool) -> bool:
    """Whether `change` is a file already filed, under another path that is gone and with the same text: what the wiki holds of it takes
    the new path, with no model call. One edited too, or a spreadsheet, or that a purge is to delete by either path, is filed as any."""
    was = getattr(connector, "was", None)
    if was is None or is_spreadsheet(change.filename) or not (keys := was(change)) or wiki.origin(change.origin.key) is not None:
        return False
    try:
        data = connector.fetch(change)
    except (InputError, OSError):  # filing it says why
        return False
    ways: list[Callable[[], str | None]] = [
        lambda: extract_text(data, change.filename),
        lambda: html_as_it_was(data, change.filename),
    ]
    if wiki.steps.extract is not CLASSIC.extract:  # last: the user's own may be slow
        ways.append(lambda: check_extract(wiki.steps.extract(wiki.librarian().ctx, data, change.filename)))
    for read in ways:  # as it is read now, or was when it was filed
        try:
            text = read()
        except Exception:  # filing it says why
            continue
        if text:
            with wiki.store.lock():
                wiki._journal().look()
                stay = [] if wiki._purging(change.origin.key) else [key for key in keys if not wiki._purging(key)]
                if wiki.store.move_origin(stay, change.origin, text, change.fields, external):
                    return True
    return False


def _history_path(wiki: Wiki) -> Path:
    """One file for the wiki, next to the cursors: a line per sync, `{"documents": n, "cost_usd": c}`."""
    return wiki.cfg.bundle / SYNC_DIR / "history.jsonl"


def _history(wiki: Wiki) -> list[dict[str, Any]]:
    try:
        lines = _history_path(wiki).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            entry = json.loads(line)
            out.append({"documents": int(entry["documents"]), "cost_usd": float(entry["cost_usd"])})
        except (ValueError, KeyError, TypeError):
            continue
    return out


def _remember(wiki: Wiki, documents_filed: int, cost: float) -> None:
    """Add a sync to the history: the documents it filed and what it spent. A sync that did neither adds nothing."""
    if documents_filed or cost:
        path = _history_path(wiki)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"documents": documents_filed, "cost_usd": round(cost, 6)}) + "\n")


def _apply(
    wiki: Wiki,
    connector: SourceConnector,
    changes: list[Change],
    report: SyncReport,
    concurrency: int | None,
    purge_removed: bool,
    external: bool = False,
) -> None:
    """One page: the last change of each origin, removals first, then what is new or changed as one batch."""
    last = {change.origin.key: change for change in changes}
    items = []
    wiki._journal().look()  # for `_same_version`
    origins: dict[str, OriginRecord] | None = None  # asked once for a page, and again after a removal: a purge may take a note of others
    # before any removal
    moved = {key for key, change in last.items() if change.kind == "upsert" and _moved(wiki, connector, change, external)}
    report.unchanged += len(moved)
    for key, change in last.items():
        if key in moved:
            continue
        if change.kind == "remove":
            origins = None
            if purge_removed and not change.held:
                purged = wiki.purge(key)
                known = purged is not None
                if purged is not None:
                    report.errors += purged.errors
                    hint = purged.stopped and f"{purged.stopped} (a purge stopped: `rebuild` files the documents it left)"
                    report.stopped = report.stopped or hint
                    if purged.held:
                        why = f"its text is still in the wiki, and goes once this is solved: {purged.held}"
                        report.warnings.append((change.origin.id, why))
            else:
                known = wiki.mark_removed(key) is not None
                if known and purge_removed:
                    how = f"its text is still in the wiki, marked as removed. To delete it: {_purge_command(key)}"
                    report.warnings.append((change.origin.id, f"{change.held}: {how}"))
            if known:
                report.removed += 1
            else:
                report.skipped += 1
            continue
        if origins is None:
            origins = wiki.store.find_origins(k for k, c in last.items() if c.kind == "upsert" and k not in moved)
        if change.held or _same_version(wiki, change, origins):
            report.skipped += 1
            continue
        # what was filed as external stays so when it changes, as in a rebuild: a later sync may leave the flag out
        sheets = wiki.store.origin_keys(key + "#") if is_spreadsheet(key) else set()
        was = any((r := wiki.origin(k)) is not None and wiki.store.read(r.notes[-1]).external for k in (key, *sheets))
        items.append(
            Item(
                change.filename,
                fetch=functools.partial(connector.fetch, change),
                origin=change.origin,
                fields=dict(change.fields),
                external=external or was,
            )
        )
    if report.stopped is None:  # a purge that stopped (a model failing) would be followed by a batch that fails the same way
        report.add(wiki.ingest_many(items, concurrency=concurrency))


def _purge_command(key: str) -> str:
    """How to purge `key`, which may hold a file's name given by someone else: ready to copy only when no shell reads anything in it."""
    if re.fullmatch(r"[\w ./\\:,+=@()-]*[\w)]", key):
        return f'llmwiki2 purge "{key}" --yes'
    return f"llmwiki2 purge KEY, where KEY is: {key if key.isprintable() else repr(key)}"


def _state_path(wiki: Wiki, connector: SourceConnector) -> Path:
    """Where the cursor lives: a hidden folder in the bundle, one file per connector and account.

    The name is readable, and a hash of the pair keeps two accounts with a long common prefix apart.
    """
    digest = hashlib.sha256(f"{connector.name}\0{connector.account}".encode()).hexdigest()[:12]
    readable = (slugify(connector.name, fallback=""), slugify(connector.account, max_len=30, fallback=""), digest)
    return wiki.cfg.bundle / SYNC_DIR / f"{'-'.join(p for p in readable if p)}.json"


def folder_cursors(wiki: Wiki) -> dict[Path, str]:
    """The cursors of the folders synced, by their file, as a rebuild leaves them (`after_rebuild`)."""
    read = {path: after_rebuild(_load_cursor(path) or "") for path in (wiki.cfg.bundle / SYNC_DIR).glob("local-*.json")}
    return {path: cursor for path, cursor in read.items() if cursor is not None}


def save_cursor(path: Path, cursor: str, kept: dict[str, Any] | None = None) -> None:
    """`kept`: what `_follow` gave, kept without the files that the cursor of a folder lists as any other."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if kept:
        listed = {rel for rel, version in json.loads(cursor).items() if not version.endswith(LEFT_OUT)}
        kept = kept | {"held": {name: rel for name, rel in kept["held"].items() if not files_of({rel}) & listed}}
    write_atomic(path, json.dumps({"cursor": cursor} | (kept or {})))


def _load_kept(path: Path, connector: SourceConnector) -> Known | None:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return (int(saved["raw"]), dict(saved["held"])) if _lists_a_folder(connector) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _load_cursor(path: Path) -> str | None:
    try:
        return str(json.loads(path.read_text(encoding="utf-8"))["cursor"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
