# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What `Wiki.remember` leaves behind and what files it: the receipts, the state of the entries, and the filer thread.

`remember` writes an entry (`E`) in the journal (`llmw2.bundle.journal`) and returns when it is on the disk. A thread of the process,
the filer, files the entries one at a time with the models of the `Wiki` that started it, the way `ingest` does (one section of the
bundle's lock, so a transaction), and says so in the journal: `F` (filed) is written inside the section's commit (see
`llmw2.bundle.txn`, `file_committed`), `D` (done) after the split of the folder, `A` a failed attempt, `X` an entry given up.

One `Hub` per bundle and process holds what the process knows of the journal (it reads it from where it stopped, never again from
the start), the journal object, and the filer. The `Wiki`s of the process on the same bundle share it, so a `Wiki` made for one
call (the MCP server makes one per call) sees the entries and the receipts of the others. Only one process files at a time: the one
that holds `filer.lock`, for all the entries of the journal, whoever wrote them.

A purge (`Wiki.purge`) writes a tombstone: an `E` record of its own id with no text, key or title, only the hash of the purged key
(`kh`). It forgets every entry of that key read before it (they close for good: no later record of theirs is taken), and the purge is
complete when `O` is written for it, after the segment in use was sealed and every segment before the next one was reused (what is not
done in them copied forward first, the tombstone with its whole state). Whoever holds the lease does that last part (`close_forget`):
the purge itself if the lease is free, else the filer at its next look at the journal.

Limits that are known: the duplicate of an entry is recognised when it is acknowledged only among what this process has read of the
journal; between processes it is recognised when it is filed, where `wait()` gives `unchanged` and the note that already holds the
text. The queue is limited by `QUEUE_LIMIT` per bundle, and a caller that waits for room is not served in order across processes: it
waits `REMEMBER_WAIT` seconds by default, then `QueueFull` (NOT saved, with the state of the queue and when to try again).
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import atexit
import concurrent.futures
import contextlib
import contextvars
import hashlib
import logging
import os
import shutil
import threading
import time
from collections import Counter, OrderedDict, deque
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from llmw2.agents import lexical
from llmw2.agents.ahead import Answers
from llmw2.bundle import journal as J
from llmw2.bundle import txn
from llmw2.bundle.filelock import FileLock
from llmw2.bundle.tree import is_remote
from llmw2.errors import FilerError, InputError, NoteChanged, QueueFull, ReplyInvalid, StepError

if TYPE_CHECKING:
    from llmw2.agents.librarian import IngestResult
    from llmw2.bundle.tree import Folder
    from llmw2.wiki import Wiki

log = logging.getLogger(__name__)

QUEUE_LIMIT = 256  # entries that are not done: a caller that finds this many waits for room
STALL = 10.0  # seconds with no entry closed while a caller waits for room: then QueueFull
# seconds `remember` waits for room by default, then QueueFull: the p99 of the acknowledgement (0.2 s), so a caller under the rate the
# filer keeps up with never waits, and one over it hears so at once instead of hanging (a dialogue turn, a node's callback, an MCP tool)
REMEMBER_WAIT = 0.2
HINT_POLL = 0.05  # a caller waiting for room looks at the shared tail hint this often (no system call), reads the journal if it moved
HINT_LOOK = 1.0  # ... and reads it anyway this often: a writer the hint does not show (another Windows session)
# the part of the 100 ms past `timeout` that the journal's admission lock may still be waited for, once the wait for room is over: the
# rest is for the write and the flush of the ack, which is not bounded (it is the durability)
ADMIT_MARGIN = 0.05
RATE_WINDOW = 60.0  # seconds of closures a process counts for the rate of the filer that `QueueFull` gives its retry time by
PACE_SAMPLE = 20  # filings whose time (`ms` of the `F` record) give that rate to a process that saw too few close
PACE_SEEN = 5  # entries a process must have seen close before the pace it saw is believed
DISK_RESERVE = 64 << 20  # bytes free on the disk of the bundle, under which nothing is accepted
LEASE_POLL = 0.2  # a process that does not file looks again for the lease this often
IDLE_POLL = 0.05  # the filer looks at the journal for entries of other processes this often
RETRY_FIRST = 2.0  # seconds before an entry that failed for a reason that may pass is tried again, doubling
RETRY_LAST = 300.0
ATTEMPTS = 3  # failed attempts for a reason that will not pass (the entry is the problem) before the entry is given up (`X`)
ENTRY_OVERHEAD = 1024  # bytes an entry costs in the journal besides its text (its record, and the records of its state)
AHEAD = 2  # entries the filer keeps prepared or being prepared, as a multiple of `cfg.concurrency`: a slow summary at the head does not
# leave the slots empty while the filer waits for it (`Filer._prefetch`)
CLOSED_KEPT = 4096  # entries done that a process remembers, for the duplicates and the receipts
KEPT_BYTES = J.SEGMENT_SIZE  # the texts of entries done that no search showed, kept for one while the index is built (`Hub._unshown`)
DISK_LOOK = 1.0  # seconds a look at the free space of the disk is believed
FORGET_GROUP = 1.0  # seconds the filer lets a delete's tombstone (`journal`) wait, so that the deletes of a run share one seal
FORGET_WAIT = 30.0  # seconds `purge` waits for the filer that holds the lease to complete its tombstone, before it says "pending"
TEXT_KEY = "text:"  # the key of an entry remembered without one: this and the hash of its text
ENTRY_KEYS = ("queue", "queue_limit", "filing", "failed", "oldest_s", "filer", "last_error", "journal_bytes", "disk_free", "warnings")


def wall_age(at: str) -> float:
    """Seconds from `at` (an entry's acknowledgement, ISO with a zone) to now by the wall clock, at least 0; 0 for an `at` that is not
    a time."""
    try:
        return max(0.0, (datetime.now(UTC) - datetime.fromisoformat(at)).total_seconds())
    except (TypeError, ValueError):
        return 0.0


def places(own: int) -> int:
    """The places of the queue that a writer keeping `own` entries of its own open may fill: all of them while it keeps fewer than
    `QUEUE_LIMIT // 8`; once it keeps that many, all but the last `QUEUE_LIMIT // 8` (224 of 256). Those are kept for the writers that
    keep few (a person's few memories), so that no busy writer, nor several together, takes the whole queue, and one that writes alone
    (a robot) still has most of it. A writer is a process and, in it, a declared author (`Hub.own_open`): a job and a person in one
    process (a server) are two. Under a limit of 8 (a share of no entry) every writer may fill all of it."""
    share = QUEUE_LIMIT // 8
    return QUEUE_LIMIT if share == 0 or own < share else QUEUE_LIMIT - share


def sha_key(text: str) -> str:
    """The key an entry has when the caller gave none: the hash of its text."""
    return TEXT_KEY + hashlib.sha256(text.encode("utf-8")).hexdigest()


def key_hash(key: str) -> str:
    """What a tombstone keeps of the key it purges: its hash, never the key."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


PENDING = "pending:"  # the path of an entry that `Wiki.search` shows before its note is in the index: this and its id
PENDING_SUMMARY = 200  # characters of the text an entry shown by `search` has for summary


@dataclass(frozen=True)
class Pending:
    """An entry as `Wiki.search` shows it, while its note is not in the index (`Hub.searchable`)."""

    id: str
    title: str  # the one the caller gave, or the first line of the text
    text: str
    fields: dict[str, Any]
    note: str  # the note its filing made or met (`F`), "" before
    at: str  # when it was acknowledged (`format_at`: the order of the strings is the order of the times)
    words: Counter[str] = field(default_factory=Counter, compare=False)  # counted once, in `of`

    @property
    def path(self) -> str:
        return PENDING + self.id

    @staticmethod
    def of(ident: str, title: str, text: str, fields: dict[str, Any], note: str, at: str) -> Pending:
        """The entry shown, with the count of its words: its text, after its title when the title is not its first line."""
        searched = text if text.lstrip().startswith(title) else f"{title}\n{text}"
        return Pending(ident, title, text, fields, note, at, Counter(lexical.words(searched)))


class Forgotten(FilerError):
    """The entry being filed was forgotten by a purge meanwhile: nothing of it is written."""


class Stopped(FilerError):
    """The filer was stopped (`Wiki.close`) while it prepared an entry: nothing of it is written, and it stays first in the journal."""


@dataclass
class Entry:
    """An entry of the journal and what the records after it say of it."""

    id: str
    key: str
    hash: str
    text: str
    title: str
    origin: dict[str, Any] | None  # set when the caller gave a key: Origin("remember", "", key)
    fields: dict[str, Any]
    author: str
    at: str  # when it was acknowledged
    event_at: str | None
    seg: int
    event_day: str | None = None  # the day of the event where it happened (`format_day`), when `remember` was given an `at`
    seen: float = field(default_factory=time.monotonic)  # when this process first read it
    age0: float = 0.0  # how old it was then, by the wall clock (`at`): the one time its age trusts that clock (`Hub.age`)
    boot: tuple[str, float] | None = None  # when it was acknowledged by the boot clock (`journal.boot_clock`); None: written without
    filed: dict[str, Any] | None = None  # the `F` record: what the filing did
    done: bool = False
    failed: str | None = None  # the `X` record
    attempts: int = 0  # `A` records
    error: str | None = None  # the last error of an attempt, in this process
    cost: int = 0  # bytes of its record in the journal, and of the records of its state: counted once, when it is read
    counted: str | None = None  # "open" or "failed": which counter of the hub holds `cost`
    forget: dict[str, Any] | None = None  # a tombstone: `kh`, the hash of the key purged, and `upto` once the segment in use was sealed
    forgotten: bool = False  # a tombstone forgot it: closed for good, whatever comes after

    @property
    def closed(self) -> bool:
        return self.done or self.failed is not None or self.forgotten or self.forget is not None

    @property
    def sig(self) -> tuple[str, str, str | None]:
        return (self.key, self.hash, self.event_at)


class Hub:
    """What a process knows of the journal of one bundle."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.journal = J.Journal(root)
        self.cond = threading.Condition(threading.RLock())
        self.pos: tuple[int, int] | None = None
        self.entries: OrderedDict[str, Entry] = OrderedDict()
        self.by_sig: dict[tuple[str, str, str | None], str] = {}
        self.closed_ids: OrderedDict[str, None] = OrderedDict()
        # copies of a forgotten entry read after the tombstone that forgot it (let through by a reuse that did not see the tombstone in
        # time): read again from the journal by any process that reads the original, so that the reuse of the original's segment names
        # them on the tombstone even after a crash (`reuse`)
        self.let_through: dict[str, Entry] = {}
        self.errors: dict[str, tuple[int, str]] = {}  # entry id -> (count of failed attempts in this process, the last message)
        self.error_seq = 0
        self.open_bytes = 0  # the live backlog, kept as the entries are folded: `remember` reads it, it does not walk the entries
        self.failed_bytes = 0
        self.failed_n = 0
        self.open_n = 0
        self.closed_total = 0  # entries that closed in this process's reading: a caller that waits for room sees the queue move
        self.last_error: str | None = None
        self.filing: str | None = None
        self.compact_stopped: tuple[int, int] | None = None  # (segment, bytes) when the guard of the compaction held it back
        self.files_done: set[str] = set()  # tombstones whose files and undo log this process purged: a look again does the rest only
        self.shown: dict[str, Pending] = {}  # the entries `searchable` gives, kept after they close until the index has their note
        self.kept: OrderedDict[str, int] = OrderedDict()  # entries done that no search showed, whose text stays (`_unshown`): its bytes
        self.kept_bytes = 0
        self.filer: Filer | None = None
        self.refs = 0
        self.prepared = False
        self._disk: tuple[float, int] = (0.0, 1 << 62)
        self._read_lock = threading.Lock()
        self._searched_at = -float("inf")  # when `searchable` last read the journal
        self._folds = 0  # reads that changed the entries: `searchable` looks at them again only after one
        self._shown_list: tuple[int, list[Pending]] | None = None  # what `searchable` gave, and after which read
        self._rate: deque[tuple[float, int]] = deque()  # (when, closed_total) after the reads that folded records: the filer's pace
        self.refreshes = 0  # reads of the journal (`refresh`): a caller that waits for room makes few
        # entries this process wrote (`remember`) that are not closed, with who wrote each (its declared author, "" for none): the share
        # of the queue of each writer of the process (`places`)
        self.mine: dict[str, str] = {}

    # -- reading the journal ------------------------------------------------------------------------------------

    def refresh(self) -> None:
        """Read what was written since the last look and fold it into the entries."""
        with self._read_lock:
            self.refreshes += 1
            records, pos = self.journal.read_from(self.pos)
            if self.journal.restarted:  # the bundle was deleted and made again under this process: what it knew is of another journal
                with self.cond:
                    self.entries.clear()
                    self.open_bytes = self.failed_bytes = self.failed_n = self.open_n = 0
                    self.by_sig.clear()
                    self.closed_ids.clear()
                    self.let_through.clear()
                    self.errors.clear()
                    self.shown.clear()
                    self.kept.clear()
                    self.kept_bytes = 0
                    self.mine.clear()  # its entries were of the other journal: none of them is open in this one
                    self._folds += 1
            if not records:
                self.pos = pos
                return
            with self.cond:
                self.pos = pos
                for rec in records:
                    self._fold(rec)
                self._folds += 1
                now = time.monotonic()
                self._rate.append((now, self.closed_total))  # after the fold: the closures of a first read are the baseline, not a pace
                while len(self._rate) > 1 and self._rate[1][0] <= now - RATE_WINDOW:
                    self._rate.popleft()
                self.cond.notify_all()

    def _fold(self, rec: J.Record) -> None:
        self._fold_one(rec)
        e = self.entries.get(str(rec.meta.get("id", "")))
        if e is not None:
            self._recount(e)

    def _recount(self, e: Entry) -> None:
        """Put the entry in the counter that holds it now (open, given up, none): once per record, never a walk of the hub."""
        now = "failed" if e.failed is not None and not e.forgotten else (None if e.closed else "open")
        if now == e.counted:
            return
        if e.counted == "open":
            self.open_bytes -= e.cost
            self.open_n -= 1
        elif e.counted == "failed":
            self.failed_bytes -= e.cost
            self.failed_n -= 1
        if now == "open":
            self.open_bytes += e.cost
            self.open_n += 1
        elif now == "failed":
            self.failed_bytes += e.cost
            self.failed_n += 1
        e.counted = now

    def _fold_one(self, rec: J.Record) -> None:
        meta = rec.meta
        ident = str(meta.get("id", ""))
        if rec.type == J.T_ENTRY:
            if not ident:
                return
            forget = meta["state"].get("forget") if isinstance(meta.get("state"), dict) else None
            if isinstance(forget, dict):
                self._tombstone(rec, ident, forget)
                return
            if ident in self.entries and self.entries[ident].forgotten:
                self.let_through[ident] = self.entries[ident]  # a copy after the tombstone: named before the original is zeroed
                return  # it stays forgotten
            if ident in self.entries:
                # A copy carried forward by the compaction (the first may still be there): one entry. The copy wins, text included, and
                # brings the state the filer had written (one record, so nothing of it can be missing).
                old = self.entries[ident]
                if rec.seg > old.seg:
                    self._uncount(old)  # the copy is the record that weighs now
                    old.seg = rec.seg
                    old.text = rec.text.decode("utf-8", errors="surrogatepass")
                    old.cost = Hub.entry_cost(rec.size)
                    self._state_of(old, meta)
                return
            text = rec.text.decode("utf-8", errors="surrogatepass")
            raw_fields = meta.get("fields")
            fields: dict[str, Any] = raw_fields if isinstance(raw_fields, dict) else {}
            e = Entry(
                ident,
                str(meta.get("key", "")),
                str(meta.get("hash", "")),
                text,
                str(meta.get("title", "")),
                meta.get("origin") if isinstance(meta.get("origin"), dict) else None,
                fields,
                str(meta.get("author", "")),
                str(meta.get("at", "")),
                meta.get("event_at") if isinstance(meta.get("event_at"), str) else None,
                rec.seg,
            )
            e.event_day = meta.get("event_day") if isinstance(meta.get("event_day"), str) else None
            e.cost = Hub.entry_cost(rec.size)
            e.age0 = wall_age(e.at)
            boot = meta.get("boot")
            if isinstance(boot, list) and len(boot) == 2 and isinstance(boot[0], str) and isinstance(boot[1], (int, float)):
                e.boot = (boot[0], float(boot[1]))
            self._state_of(e, meta)  # a copy carried forward is the first record of the entry that this process reads
            self.entries[ident] = e
            self.by_sig[e.sig] = ident
            if e.closed:
                self._closed(e)
            return
        found = self.entries.get(ident)
        if found is None or found.forgotten:
            return
        e = found
        if rec.type == J.T_CLEANED:
            if e.forget is not None and not e.done:
                e.done = True
                self._closed(e)
            return
        if e.forget is not None:
            if rec.type == J.T_FILED and meta.get("files") is True:
                e.forget["files"] = True  # the purge's files are done: taking it up does not scan for the key (carried with it)
            if rec.type == J.T_FILED and isinstance(meta.get("forgot"), list):
                # copies that a reuse made after this tombstone without seeing it: forgotten by whoever reads them, even a process that
                # never read the original (`reuse` writes this before it zeroes the segment that held it)
                kh = str(e.forget.get("kh", ""))
                for other_id in meta["forgot"]:
                    self.let_through.pop(str(other_id), None)  # named: a reader that never saw the original forgets it
                    other = self.entries.get(str(other_id))
                    if other is not None and other.forget is None and not other.forgotten and key_hash(other.key) == kh:
                        self._forget(other)
            return
        if rec.type == J.T_FILED:
            e.filed = {k: v for k, v in meta.items() if k != "id"}
        elif rec.type == J.T_DONE:
            if e.filed is not None and isinstance(meta.get("note"), str) and isinstance(meta.get("folder"), str):
                e.filed = {**e.filed, "note": meta["note"], "folder": meta["folder"]}  # the split after the filing moved the note
            e.done = True
        elif rec.type == J.T_ATTEMPT:
            n = meta.get("n")
            e.attempts = max(e.attempts, n) if isinstance(n, int) else e.attempts + 1  # "n": a copy carried forward says how many
            e.error = str(meta.get("error", ""))
        elif rec.type == J.T_ABANDON:
            e.failed = str(meta.get("error", "")) or "given up"
        if e.closed:
            self._closed(e)

    def _tombstone(self, rec: J.Record, ident: str, forget: dict[str, Any]) -> None:
        """A tombstone, read for the first time: it forgets every entry of its key read before it, and, once it was carried forward,
        only those in the segments before `upto` (the seal of its completion) or, for a copy made by an ordinary reuse, before `seg`
        (the segment of the original): an entry of the same key written after it is a new memory, even if it stands before the copy.
        A copy read after the original only moves it."""
        old = self.entries.get(ident)
        if old is not None:
            if rec.seg > old.seg:
                old.seg, old.cost = rec.seg, Hub.entry_cost(rec.size)
                old.forget = {**(old.forget or {}), **forget}
            return
        kh, upto = str(forget.get("kh", "")), forget.get("upto")
        if not isinstance(upto, int):  # a copy made by an ordinary reuse: an entry after the original's segment was written after it
            upto = forget.get("seg")
        e = Entry(ident, "", "", "", "", None, {}, "", str(rec.meta.get("at", "")), None, rec.seg, forget=dict(forget))
        e.cost = Hub.entry_cost(rec.size)
        self.entries[ident] = e
        if forget.get("journal"):  # a delete's (`Wiki._mark_journal`): no text of an entry done before it is shown or kept any more
            self._drop_kept(list(self.kept))
            for done in [i for i in self.shown if i not in self.entries or self.entries[i].closed]:
                del self.shown[done]
            self._shown_list = None
        for other in list(self.entries.values()):
            if other.forget is not None or other.forgotten or (isinstance(upto, int) and other.seg >= upto):
                continue
            if key_hash(other.key) == kh:
                self._forget(other)

    def _forget(self, other: Entry) -> None:
        other.forgotten = True
        self.shown.pop(other.id, None)  # a search shows it no more, and no copy of its text stays
        self.errors.pop(other.id, None)
        if self.by_sig.get(other.sig) == other.id:
            del self.by_sig[other.sig]  # the same text may be remembered again
        self._closed(other)

    @staticmethod
    def _state_of(e: Entry, meta: dict[str, Any]) -> None:
        raw_state = meta.get("state")
        state: dict[str, Any] = raw_state if isinstance(raw_state, dict) else {}
        if isinstance(state.get("filed"), dict):
            e.filed = state["filed"]
        if isinstance(state.get("attempts"), int):
            e.attempts = max(e.attempts, state["attempts"])
            e.error = str(state.get("error", e.error or ""))
        if isinstance(state.get("failed"), str):
            e.failed = state["failed"]

    def _uncount(self, e: Entry) -> None:
        if e.counted == "open":
            self.open_bytes -= e.cost
            self.open_n -= 1
        elif e.counted == "failed":
            self.failed_bytes -= e.cost
            self.failed_n -= 1
        e.counted = None

    def _closed(self, e: Entry) -> None:
        self._recount(e)
        self.mine.pop(e.id, None)
        self.closed_total += 1
        if e.failed is not None and not e.forgotten:
            return  # an entry given up is kept, text included: the compaction carries it forward, and it counts in the queue limit
        if self._unshown(e):
            self._keep(e)
        else:
            self._drop_kept([e.id])
            e.text = ""  # what a closed entry no longer needs
        self.closed_ids[e.id] = None
        while len(self.closed_ids) > CLOSED_KEPT:
            old, _ = self.closed_ids.popitem(last=False)
            self._drop_kept([old])
            gone = self.entries.pop(old, None)
            if gone is not None and self.by_sig.get(gone.sig) == old:
                del self.by_sig[gone.sig]

    def _unshown(self, e: Entry) -> bool:
        """An entry done whose filing made or met a note, and that no search of this process showed: read done in one look of the
        journal (by a process that began after it), or seen open by one that did not search before it was done. A search shows it
        while the index is being built (its note may not be in it yet), as it shows an entry it saw open (`searchable`)."""
        filed = bool(e.filed and e.filed.get("note"))
        return filed and e.done and not e.forgotten and e.forget is None and e.failed is None and e.id not in self.shown

    def _keep(self, e: Entry) -> None:
        """Keep the text of an entry `_unshown` for the next search; the oldest go past `KEPT_BYTES` in all (and with their entry)."""
        if e.id in self.kept:
            return
        size = len(e.text.encode("utf-8", errors="surrogatepass"))
        self.kept[e.id] = size
        self.kept_bytes += size
        while self.kept_bytes > KEPT_BYTES:
            self._drop_kept([next(iter(self.kept))])

    def _drop_kept(self, ids: list[str]) -> None:
        """The texts kept for these entries go (an entry that is not done keeps its own)."""
        for ident in ids:
            size = self.kept.pop(ident, None)
            if size is None:
                continue
            self.kept_bytes -= size
            e = self.entries.get(ident)
            if e is not None and e.closed and e.failed is None:
                e.text = ""

    # -- what the entries are -----------------------------------------------------------------------------------

    def searchable(self, look: float, building: bool = False) -> list[Pending]:
        """The entries a search shows, after reading what is new: every entry open (not given up, forgotten or a tombstone), and every
        one shown before that was filed since (`F`, `D`): the caller keeps it while its index lacks the note (`unshow` once it has it;
        the entry's own text goes when it is done, this copy stays). A tombstone drops the copy of each entry it forgets. The journal is
        read when the shared tail hint says it moved (a `remember` of any process on the machine), else at most once every `look`
        seconds (a writer the hint does not show: another segment, no hint). In the order they were acknowledged, then of their ids.
        `building`: the index is being built; then also the entries done that no search of this process showed (`_unshown`), whose
        note it may lack; else their texts go, not looked at."""
        now = time.monotonic()
        if self.journal.moved_since(self.pos) or now - self._searched_at >= look:
            self.refresh()
            self._searched_at = now
        with self.cond:
            if self.kept:
                if building:
                    for ident in self.kept:
                        e = self.entries.get(ident)
                        if e is not None and e.text and e.filed and self._unshown(e):
                            title = e.title or next((line.strip() for line in e.text.splitlines() if line.strip()), "")
                            self.shown[ident] = Pending.of(ident, title, e.text, dict(e.fields), str(e.filed["note"]), e.at)
                    self._shown_list = None
                self._drop_kept(list(self.kept))
            if self._shown_list is not None and self._shown_list[0] == self._folds:
                return list(self._shown_list[1])  # nothing read since: the same entries, not looked at again one by one
            for e in self.entries.values():
                if not e.closed and e.text:
                    title = e.title or next((line.strip() for line in e.text.splitlines() if line.strip()), "")
                    note = str(e.filed.get("note") or "") if e.filed else ""
                    shown = self.shown.get(e.id)
                    if shown is None or shown.text != e.text or shown.note != note:
                        self.shown[e.id] = Pending.of(e.id, title, e.text, dict(e.fields), note, e.at)
            for ident, shown in list(self.shown.items()):
                e = self.entries.get(ident)
                if e is None or e.forgotten or e.forget is not None or e.failed is not None:
                    del self.shown[ident]
                elif e.closed or e.filed:
                    note = str(e.filed.get("note") or "") if e.filed else ""
                    if not note:
                        del self.shown[ident]  # closed with no note: nothing to wait for
                    elif note != shown.note:
                        self.shown[ident] = Pending(shown.id, shown.title, shown.text, shown.fields, note, shown.at, shown.words)
            out = sorted(self.shown.values(), key=lambda p: (p.at, p.id))  # the same order in every process, whatever it read first
            self._shown_list = (self._folds, out)
            return list(out)

    def unshow(self, ids: list[str]) -> None:
        """Entries whose note the index has: a search shows the note now."""
        with self.cond:
            for ident in ids:
                self.shown.pop(ident, None)
            self._shown_list = None

    def unshow_gone(self, ids: list[str]) -> set[str]:
        """Entries whose note is no longer on disk (deleted, or moved: the index has it where it went): those done are shown no more,
        one still open stays. Which went."""
        with self.cond:
            gone = {i for i in ids if (e := self.entries.get(i)) is None or e.closed}
            for ident in gone:
                self.shown.pop(ident, None)
            self._shown_list = None
            return gone

    @staticmethod
    def age(e: Entry) -> float:
        """How long the entry has waited, in seconds. Read in the boot of the machine it was acknowledged in: the difference of the boot
        clock (`journal.boot_clock`), which the wall clock does not move, in any process. Else (another boot, a system that has no such
        clock, an entry written without it): its age by the wall clock when this process first read it, then the monotonic time since,
        so a wall clock set back or forward later does not change it, one that was wrong when the process first read the entry does."""
        if e.boot is not None and (now := J.boot_clock()) is not None and now[0] == e.boot[0]:
            return max(0.0, now[1] - e.boot[1])
        return e.age0 + max(0.0, time.monotonic() - e.seen)

    def open_entries(self) -> list[Entry]:
        return [e for e in self.entries.values() if not e.closed]

    def find(self, sig: tuple[str, str, str | None]) -> Entry | None:
        """The entry with this key, text and event time that was not given up: the one a retry is the same as."""
        ident = self.by_sig.get(sig)
        e = self.entries.get(ident) if ident else None
        return e if e is not None and e.failed is None and not e.forgotten else None

    def with_key(self, key: str) -> list[Entry]:
        """The entries of this key that a purge would forget (open, filed, given up)."""
        return [e for e in self.entries.values() if e.key == key and e.forget is None and not e.forgotten]

    def forgets(self) -> list[Entry]:
        """The tombstones whose purge is not complete (no `O` yet)."""
        return [e for e in self.entries.values() if e.forget is not None and not e.done]

    @staticmethod
    def entry_cost(record_size: int) -> int:
        """What an entry weighs in the journal: its record (head, metadata, text) and the records of its state: the admission, the guard
        of the compaction and the copy count the same."""
        return record_size + ENTRY_OVERHEAD

    def backlog_bytes(self) -> tuple[int, int]:
        """(bytes of the entries open, bytes of the entries given up): the live backlog of the journal, from the counters."""
        return self.open_bytes, self.failed_bytes

    def failed_count(self) -> int:
        return self.failed_n

    def next_open(self) -> Entry | None:
        for e in self.entries.values():
            if not e.closed:
                return e
        return None

    def notify(self) -> None:
        with self.cond:
            self.cond.notify_all()

    def wait_moved(self, timeout: float, word: tuple[int, int, int] | None) -> None:
        """Wait up to `timeout` seconds for the journal to move from `word` (`Journal.tail_word`, taken before the caller last read the
        journal, so that a move in between is not missed): a record of any process that shares the tail hint (an entry closed, a new
        one, a new segment), or a notice of a thread of this process. It looks at the hint every `HINT_POLL` with no system call and
        reads nothing, so many processes waiting for room do not read the journal over and over. With no hint, it waits `IDLE_POLL`."""
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return
            with self.cond:
                if self.cond.wait(min(IDLE_POLL if word is None else HINT_POLL, left)) or word is None:
                    return
            if self.journal.tail_word() != word:
                return

    def own_open(self, writer: str = "") -> int:
        """The entries `writer` (a declared author; "" for the calls of this process that declared none, one group) wrote in this process
        that are not closed: what `places` judges it by. Counted from the entries the process read, so that an id whose closure this
        process could not see (a journal read again from its start) never counts."""
        return sum(
            1 for ident, who in list(self.mine.items()) if who == writer and (e := self.entries.get(ident)) is not None and not e.closed
        )

    def pace(self) -> float | None:
        """Entries closed a second, as this process saw them in the last `RATE_WINDOW` seconds, once it saw `PACE_SEEN` close; before, as
        the last filings in the journal took (`_filing_pace`): one or two closures in a process that just started (an MCP session) say
        little, and a pace drawn from them gave retry times of an hour; None when there is neither."""
        if self._rate:
            since, base = self._rate[0]
            span = time.monotonic() - since
            if span >= 0.5 and self.closed_total - base >= PACE_SEEN:
                return (self.closed_total - base) / span
        return self._filing_pace()

    def _filing_pace(self) -> float | None:
        """Entries filed a second by the time the last filings took (`ms` of their `F` records, the median of the last
        `PACE_SAMPLE`): what a process that has not seen an entry close yet (a new one, an MCP session) can tell from the journal it
        read. Each filing counts its own section only, not the split and the look between two entries: a little fast."""
        took: list[int] = []
        for e in reversed(self.entries.values()):
            ms = e.filed.get("ms") if e.filed else None
            if isinstance(ms, int) and ms > 0:
                took.append(ms)
                if len(took) >= PACE_SAMPLE:
                    break
        if not took:
            return None
        took.sort()
        return 1000.0 / took[len(took) // 2]

    def queue_full(self, why: str, *, limit: int, writer: str = "") -> QueueFull:
        """The `QueueFull` that `remember` raises: NOT saved, with the queue as this process read it and when to try again."""
        oldest: float | None = None
        waited = 0.0
        first = self.next_open()
        if first is not None:
            with contextlib.suppress(ValueError):
                waited = self.age(first)
                oldest = round(waited, 1)
        queue = self.open_n + self.failed_n
        # with no pace yet (no entry seen filed, none in the journal), the oldest entry is not filed after waiting so long: the
        # sections file one entry at a time, so each takes about that long at least
        pace = self.pace() or (1.0 / waited if waited > 0 else None)
        retry = round(max(1.0, queue / pace), 1) if pace and why != "stall" else None
        if why == "share" and pace:
            # the writer gets a place again as soon as the queue is under the places it may fill (k1 entries of anyone closed), or as soon
            # as it keeps fewer than its share (the first of its own entries to go that far is own_k entries into the queue, which is
            # filed in order): whichever comes first, not the whole queue
            share = limit // 8
            k1 = max(1, queue - (limit - share) + 1)
            own = [i for i, e in enumerate(self.open_entries()) if self.mine.get(e.id) == writer]
            k = len(own) - share + 1
            own_k = own[k - 1] + 1 if 0 < k <= len(own) else None
            need = k1 if own_k is None else min(k1, own_k)
            retry = round(max(1.0, need / pace), 1)
        what = {
            "stall": f"no entry was filed for {STALL:g} s and nobody files: try again once the wiki is opened with models",
            "full": f"try again in about {retry:g} s" if retry is not None else "try again later",
        }["stall" if why == "stall" else "full"]
        if why == "busy":
            message = (
                f"NOT saved: nothing was written. The queue is not full ({queue} of {limit} places taken): the journal's admission was "
                f"held for the whole wait by other writers (other entries being saved, or the journal being sealed after a delete or "
                f"a purge); {what}."
            )
        elif why == "share":
            who = f"The writer {writer!r} in this process" if writer else "This process, for the calls that name no author,"
            message = (
                f"NOT saved: nothing was written. {who} keeps {self.own_open(writer)} entries waiting to be filed, so it does not get the "
                f"last {limit // 8} places of the queue ({queue} of {limit} taken): they are kept for writers that keep few; {what}."
            )
        else:
            message = (
                f"NOT saved: nothing was written. The queue of entries waiting to be filed is full ({queue} of {limit} entries, or "
                f"{self.open_bytes + self.failed_bytes} of {self.journal.segment_size // 2} bytes); {what}."
            )
        return QueueFull(message, queue=queue, queue_limit=limit, oldest_s=oldest, retry_after_s=retry, reason=why)

    # -- the disk -----------------------------------------------------------------------------------------------

    def disk_free(self) -> int:
        now = time.monotonic()
        if now - self._disk[0] > DISK_LOOK:
            try:
                self._disk = (now, shutil.disk_usage(self.root).free)
            except OSError:
                self._disk = (now, 1 << 62)
        return self._disk[1]

    # -- the filer ----------------------------------------------------------------------------------------------

    def start_filer(self, wiki: Wiki) -> None:
        with self.cond:
            if self.filer is not None and self.filer.is_alive() and not self.filer.stopping:
                self.filer.wiki = wiki  # the models of the wiki that asked last: the processes on a bundle share one configuration
                return
            self.filer = Filer(self, wiki)
            self.filer.start()

    def stop_filer(self, wiki: Wiki | None = None, timeout: float = 120.0) -> None:
        """Stop the thread (the one of `wiki`, when given) and wait for the section it is in: the queue is not emptied. An entry it is
        still preparing (the model calls before the wiki's lock) is not waited for: it writes nothing of it (`Filer.preparing_phase`),
        and the entry stays first in the journal, filed by the next holder of the lease."""
        with self.cond:
            f = self.filer
        if f is None or (wiki is not None and f.wiki is not wiki):
            return
        f.stop()
        if f is not threading.current_thread():
            with f.phase:
                preparing = f.preparing
            if not preparing:
                f.join(timeout)

    def nobody_files(self) -> bool:
        """No filer of this process is running, and nobody else holds the lease: what is queued will not be filed by itself."""
        f = self.filer
        if f is not None and f.is_alive() and not f.stopping:
            return False
        lease = FileLock(self.root / J.JOURNAL_DIR / "filer.lock")
        if lease.try_acquire():
            lease.release()
            return True
        return False


_hubs: dict[str, Hub] = {}
_hubs_guard = threading.Lock()


def hub_for(root: Path) -> Hub:
    """The hub of a bundle in this process, made if it is not there; the caller gives it back with `release`."""
    key = os.path.normcase(os.path.realpath(root))
    with _hubs_guard:
        hub = _hubs.get(key)
        if hub is None:
            hub = _hubs[key] = Hub(Path(root))
        hub.refs += 1
        return hub


def release(hub: Hub) -> None:
    with _hubs_guard:
        hub.refs -= 1
        if hub.refs > 0:
            return
        for k, h in list(_hubs.items()):
            if h is hub:
                del _hubs[k]
    hub.stop_filer()
    hub.journal.close()


@atexit.register
def _stop_all() -> None:  # the section a filer is in is let to end; a process killed anyway is recovered by the next one
    for hub in list(_hubs.values()):
        with contextlib.suppress(Exception):
            hub.stop_filer(timeout=30.0)


# -- the receipt ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class Receipt:
    """What `remember` gives back: the entry is on the disk. `state` and `note` are read from the journal at each access."""

    id: str
    key: str
    at: str  # when the entry was acknowledged (UTC, `+00:00`, microseconds)
    event_at: str | None
    _hub: Hub = field(repr=False, compare=False)
    _ref: tuple[int, int] | None = field(default=None, repr=False, compare=False)  # (segment, end) of its record

    def _entry(self) -> Entry | None:
        self._hub.refresh()
        return self._hub.entries.get(self.id)

    @property
    def state(self) -> str:
        """"queued", "filing" (the filer of this process is on it), "filed" (the note exists), "failed" (given up) or "forgotten"
        (a purge took it out)."""
        e = self._entry()
        if e is None:
            self._unread()
            return "filed"  # read, and dropped from the hub: only a closed entry is
        if e.forgotten:
            return "forgotten"
        if e.failed is not None:
            return "failed"
        if e.filed is not None:
            return "filed"
        return "filing" if self._hub.filing == self.id else "queued"

    def _unread(self) -> None:
        """The hub has no such entry: it is closed and dropped, or it was never read (the journal cannot be read up to it). The second
        is `FilerError`: such an entry is not filed, and nothing here says it is."""
        hub = self._hub
        if hub.journal.stuck is not None or (self._ref is not None and hub.pos is not None and hub.pos < self._ref):
            seg, at = hub.journal.stuck or hub.pos or (0, 0)
            raise FilerError(f"the journal cannot be read up to entry {self.id} (stopped at byte {at} of segment {seg}): see check()")

    @property
    def note(self) -> str | None:
        e = self._entry()
        if e is None or e.forgotten or e.filed is None or not e.filed.get("note"):
            return None
        return str(e.filed["note"])

    def wait(self, timeout: float | None = None) -> dict[str, Any]:
        """The record of the filing (`action`, `note`, `folder`, `title`, `related`: the ids of the notes it links to, `deviations`, ...)
        once the entry is filed. While the filer of this process is still on it (the split of its folder, which may move the note), it
        waits for that too, so `note` and `folder` say where the note is; past `timeout` it gives the record as it is.

        `FilerError` when an attempt to file it failed (the message is the first error), it was given up or forgotten, or nobody files;
        `TimeoutError` when `timeout` seconds pass first (the entry stays queued)."""
        hub = self._hub
        deadline = None if timeout is None else time.monotonic() + timeout
        errors_at = hub.errors.get(self.id, (0, ""))[0]
        quiet = time.monotonic()
        while True:
            e = self._entry()
            if e is not None and e.forgotten:
                raise FilerError(f"entry {self.id} was forgotten: a purge took its key out")
            if e is not None and e.failed is not None:
                raise FilerError(f"entry {self.id} was given up: {e.failed}")
            if e is None or e.filed is not None:
                if e is None:
                    self._unread()
                    return {"action": "unchanged"}
                if e.done or hub.filing != self.id or (deadline is not None and time.monotonic() >= deadline):
                    return dict(e.filed or {})
                # filed, and the filer of this process is still on it: the split of its folder may move the note, and its `D` record
                # then says where; wait for it (the filer clears `filing` and notifies when it is through, whatever happens)
            else:
                err = hub.errors.get(self.id)
                if err is not None and err[0] > errors_at:
                    raise FilerError(f"filing entry {self.id} failed: {err[1]}")
                if hub.filer is not None and hub.filer.stopping and hub.nobody_files():
                    raise FilerError("no filer is running: this wiki was closed or its filer stopped")
                if time.monotonic() - quiet > 1.0 and hub.nobody_files():
                    raise FilerError("no filer is running: open the wiki with models and call drain()")
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                raise TimeoutError(f"entry {self.id} is not filed yet")
            with hub.cond:
                hub.cond.wait(IDLE_POLL if left is None else min(IDLE_POLL, left))

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "key": self.key, "at": self.at, "event_at": self.event_at, "state": self.state, "note": self.note}


# -- the filer ------------------------------------------------------------------------------------------------------


class Filer(threading.Thread):
    """Files the entries of the journal, in order, one at a time, while this process holds the lease. The model calls of an entry before
    the wiki's lock (`Wiki._prepare`: the extraction, the summary) are made ahead for the entries of the queue, up to `cfg.concurrency`
    at once (`_prefetch`); the sections stay one at a time, in the journal's order."""

    def __init__(self, hub: Hub, wiki: Wiki) -> None:
        super().__init__(name="llmw2-filer", daemon=True)
        self.hub = hub
        self.wiki = wiki
        self.stopping = False
        self.state = "idle"
        # while it prepares an entry (the model calls before the wiki's lock) a stop does not wait for it: it writes nothing of it
        self.phase = threading.Lock()
        self.preparing = False
        self.kicked = threading.Event()  # drain: do not wait out the delay of a retry
        self.dirty = False  # entries were closed since the segments were last looked at for reuse
        self.forget_at = 0.0  # a tombstone left pending is looked at again after this time (`time.monotonic`)
        self.forget_tries = 0  # looks at it that did not complete it: the delay doubles, as for an entry that failed
        self.forget_for: str | None = None  # the tombstone those looks were at: a new one starts again from no delay
        self._lot = contextlib.ExitStack()  # the session of the store the entries of a lot are filed in (`_serve`)
        self._in_lot = 0
        # the preparations made ahead (`_prefetch`), by the id of their entry: what each gives, or the error it raised
        self._ahead: dict[str, concurrent.futures.Future[Any]] = {}
        # the ones waiting for a slot, in the journal's order, and how many run: a slot that frees starts the next (`_start_ahead`)
        self._waiting: deque[tuple[Entry, concurrent.futures.Future[Any]]] = deque()
        self._running = 0
        self._slots = threading.Lock()
        # the answers asked ahead for the route of the entry after the one being filed (`rehearse_next`), by the id of their entry
        self._answers: dict[str, Answers] = {}

    def stop(self) -> None:
        self.stopping = True
        for done in list(self._ahead.values()):  # what has not started will not; what runs ends with its call, and is dropped
            done.cancel()
        with self._slots:
            self._waiting.clear()
        self.kicked.set()
        self.hub.notify()

    def kick(self) -> None:
        self.kicked.set()

    def _prefetch(self, current: Entry) -> None:
        """Before `current` is filed, it and the entries that follow it in the queue are prepared ahead, so that their model calls run while
        the entries before them are filed: `AHEAD * cfg.concurrency` entries in all, `current` first, then the ones not tried yet (an entry
        that failed waits for its delay), at most `cfg.concurrency` at once. Each starts, in a daemon thread of its own (a close does not
        wait for it, nor does the end of the process), as soon as a slot frees, in the journal's order: also while the filer waits for a
        slow summary at the head of the queue. With `cfg.concurrency` 1 nothing is prepared ahead, as before. A preparation writes nothing;
        what it gives is taken by `Wiki._file_entry` when the entry's turn comes, and an entry that is not open any more (forgotten, filed
        by another process) has its preparation dropped: one that has not started never will. At most `AHEAD * cfg.concurrency` are kept:
        their texts and summaries."""
        slots = int(self.wiki.cfg.concurrency)
        wanted_list: list[Entry] = []
        if slots > 1:
            # the one being filed, unless its text is in the wiki already (`Wiki._file_entry` settles it with no model call)
            known = current.origin is None and self.wiki.store.seen_text(current.text) is not None
            if current.filed is None and not current.closed and not known:
                wanted_list.append(current)
            for e in self.hub.open_entries():
                if len(wanted_list) >= AHEAD * slots:
                    break
                if e.id == current.id or e.forget is not None or e.filed is not None or e.attempts:
                    continue
                wanted_list.append(e)
        wanted = {e.id for e in wanted_list} | {current.id}
        for ident in [i for i in self._ahead if i not in wanted]:  # forgotten, filed elsewhere, or no longer next: dropped
            self._ahead.pop(ident).cancel()
        for ident in [i for i in self._answers if i not in wanted]:
            self._answers.pop(ident).claim()
        added = False
        for e in wanted_list:
            if e.id not in self._ahead and not self.stopping:
                done: concurrent.futures.Future[Any] = concurrent.futures.Future()
                self._ahead[e.id] = done
                with self._slots:
                    if e.id == current.id:
                        self._waiting.appendleft((e, done))  # the one being filed goes before the ones that follow it
                    else:
                        self._waiting.append((e, done))
                added = True
        if added:
            self._start_ahead()

    def _start_ahead(self) -> None:
        """Start the preparations waiting, first come first, while fewer than `cfg.concurrency` run. A preparation dropped meanwhile
        (cancelled) is skipped."""
        slots = int(self.wiki.cfg.concurrency)
        with self._slots:
            while self._waiting and self._running < slots and not self.stopping:
                entry, done = self._waiting.popleft()
                if not done.set_running_or_notify_cancel():
                    continue
                self._running += 1
                threading.Thread(target=self._run_ahead, args=(entry, done), name="llmw2-filer-ahead", daemon=True).start()
            if self.stopping:
                self._waiting.clear()

    def _run_ahead(self, entry: Entry, done: concurrent.futures.Future[Any]) -> None:
        try:
            done.set_result(contextvars.Context().run(self.wiki._prepare_entry, entry))
        except BaseException as e:  # given to the filer when the entry's turn comes, as if it had prepared it itself
            done.set_exception(e)
        finally:
            with self._slots:
                self._running -= 1
            self._start_ahead()

    def rehearse_next(self, root: Folder) -> None:
        """Told by the section of the entry being filed the tree it read (`Librarian.on_tree`): the route of the entry after it, if its
        preparation is done, is worked out on that tree in a daemon thread (`Wiki._rehearse`), while the section goes on, and the answers of
        the models are kept for that entry's section (`answers`), which takes them only for the requests it makes the same. A rehearsal
        writes nothing and decides nothing: an entry whose section starts first, or that is dropped, only costs the requests made."""
        from llmw2.agents.librarian import Prepared

        current = self.hub.filing
        after = False
        for e in self.hub.open_entries():
            if e.id == current:
                after = True
                continue
            if not after:
                continue
            done = self._ahead.get(e.id)
            if done is None or e.id in self._answers or not done.done() or done.cancelled() or done.exception() is not None:
                return
            ready = done.result()
            if not isinstance(ready, Prepared) or self.stopping:
                return
            answers = self._answers[e.id] = Answers()
            args = (self.wiki._rehearse, e, ready, root, answers)
            threading.Thread(target=contextvars.Context().run, args=args, name="llmw2-filer-rehearse", daemon=True).start()
            return

    def answers(self, entry: Entry) -> Answers | None:
        """The answers asked ahead for `entry` (`rehearse_next`), taken: what was not asked yet will not be."""
        answers = self._answers.pop(entry.id, None)
        if answers is not None:
            answers.claim()
        return answers

    def prepared(self, entry: Entry) -> concurrent.futures.Future[Any] | None:
        """The preparation made ahead for `entry`, taken (None: it is prepared now)."""
        return self._ahead.pop(entry.id, None)

    @contextlib.contextmanager
    def preparing_phase(self) -> Iterator[None]:
        """Around the preparation of an entry, which writes nothing: a stop meanwhile (`Hub.stop_filer`) does not wait for it, and when it
        ends, or fails (a model the closed wiki let go), `Stopped`: nothing of the entry is written."""
        with self.phase:
            if self.stopping:
                raise Stopped("the filer was stopped before it prepared the entry")
            self.preparing = True
        try:
            yield
        except Exception as e:
            with self.phase:
                self.preparing = False
                if self.stopping:
                    raise Stopped("the filer was stopped while it prepared the entry") from e
            raise
        with self.phase:
            self.preparing = False
            if self.stopping:
                raise Stopped("the filer was stopped while it prepared the entry")

    def run(self) -> None:
        """In a context of its own, empty: a thread that inherits its starter's context (a copy, or Python 3.14) would inherit
        `undo_suspended` and file without an undo log for as long as it lives."""
        contextvars.Context().run(self._main)

    def _main(self) -> None:
        lease = FileLock(self.hub.root / J.JOURNAL_DIR / "filer.lock", keep_open=True)
        try:
            while not self.stopping:
                if not lease.try_acquire():
                    self.state = "idle"
                    self._sleep(LEASE_POLL)
                    continue
                try:
                    self._serve()
                finally:
                    lease.release()
        finally:
            lease.close()
            self.state = "none"
            for done in self._ahead.values():
                done.cancel()
            self._ahead.clear()
            for answers in self._answers.values():
                answers.claim()
            self._answers.clear()
            with self._slots:
                self._waiting.clear()
            if self.hub.filer is self:  # a thread left behind by a close ends after another took its place: that one's filing stays
                self.hub.filing = None
            self.hub.notify()

    def _sleep(self, seconds: float) -> None:
        if not self.stopping:
            self.kicked.wait(seconds)
        self.kicked.clear()

    def _serve(self) -> None:
        """File the entries one after the other. Consecutive entries are filed in one session of the store (`WikiStore.session`): its
        first `load` lists the tree, the next ones only what changed; it ends when the queue is empty, after `PLAN_BATCH` entries, before
        the completion of a purge, while a failed entry waits to be tried again, and when the filer stops, so the store keeps nothing of
        the folders between two lots, nor while nothing is filed. The sessions are `keep`: what the store parsed (the notes, the origin
        index) stays from a lot to the next, and is checked against the files at the first look of each."""
        from llmw2.wiki import PLAN_BATCH  # the lot of a plan: as many documents as a batch files in one session

        hub = self.hub
        try:
            self.wiki.store.recover()  # a section that a process died in, and the `F` record it owes
        except Exception as e:
            log.warning("filer recovery failed on startup: %s", e)
        try:
            while not self.stopping:
                try:
                    hub.refresh()
                    entry = hub.next_open()
                    tombs = hub.forgets()
                except Exception as e:  # a journal that cannot be read: said, and tried again
                    self._failed_read(e)
                    self._sleep(IDLE_POLL * 4)
                    continue
                if tombs and tombs[0].id != self.forget_for:
                    self.forget_for, self.forget_tries, self.forget_at = tombs[0].id, 0, 0.0
                    if tombs[0].forget is not None and tombs[0].forget.get("journal"):  # the deletes that follow it are closed with it
                        self.forget_at = time.monotonic() + FORGET_GROUP
                if tombs and hub.journal.stuck is None and time.monotonic() >= self.forget_at:
                    self._end_lot()  # the purge works on the files: the lot's session ends first
                    try:
                        finished = self.wiki._finish_forget(tombs[0])
                    except Exception as e:  # tried again later; the purge stays pending
                        self._failed_read(e)
                        finished = False
                    if finished:
                        self.forget_tries = 0
                        continue
                    # a reader holding the index, the guard of the compaction, an error: looked at again later, the filing goes on
                    self.forget_tries += 1
                    self.forget_at = time.monotonic() + min(RETRY_LAST, RETRY_FIRST * 2 ** (self.forget_tries - 1))
                if entry is None:
                    self._end_lot()
                    self.state = "idle"
                    if self.dirty:
                        self.dirty = False
                        self._compact()
                    with hub.cond:
                        if not self.stopping and not hub.open_entries():
                            hub.cond.wait(IDLE_POLL)
                    continue
                if not self._in_lot:
                    self._lot.enter_context(self.wiki.store.session(keep=True))  # lots follow lots: the first keeps what it parses
                self._in_lot += 1
                self._prefetch(entry)
                self._file(entry)
                if self.stopping:
                    return  # a wiki closed meanwhile: nothing more is done with its journal
                if self._in_lot >= PLAN_BATCH:
                    self._end_lot()
                if self.dirty:
                    self.dirty = False
                    self._compact()
        finally:
            self._end_lot()

    def _end_lot(self) -> None:
        self._lot.close()
        self._in_lot = 0

    def _failed_read(self, e: Exception) -> None:
        self.hub.last_error = f"{type(e).__name__}: {e}"
        self.state = "error"

    def _compact(self) -> None:
        """Reuse the oldest segment (one a call, `reuse`). A closure is never in an older segment than the `E` of its entry, so the `E`
        goes first and an entry is never seen open again. A copy is one record (the entry with its state): a crash between the copies and
        the reuse leaves the same entry twice and the hub takes the copy; the next compaction finds it already ahead and copies nothing."""
        hub, j = self.hub, self.hub.journal
        try:
            if self.stopping or j.stuck is not None:  # one segment a time: the filing does not wait for a long compaction
                return
            hub.refresh()
            older = j.reusable()
            hub.compact_stopped = None
            if not older:
                return
            reuse(hub, older[0])
        except Exception as e:
            log.warning("journal compaction failed: %s", e)

    def _file(self, entry: Entry) -> None:
        hub = self.hub
        hub.filing = entry.id
        self.state = "filing"
        try:
            self.wiki._work_on(entry, self)
        except Stopped:
            return  # closed while it prepared: nothing written, the entry stays first for the next holder of the lease
        except (InputError, StepError, ReplyInvalid) as e:
            if isinstance(e, NoteChanged):
                self._retry(entry, e, quick=True)
            else:
                self._attempt_failed(entry, e)
        except Exception as e:  # a model that is down, a spending cap, a disk that is full: the entry stays first
            self._retry(entry, e)
        finally:
            if hub.filer is self:
                hub.filing = None
            hub.notify()

    def done(self, entry: Entry, moved: dict[str, str] | None = None) -> None:
        """The `D` record of an entry; `moved` ({"note", "folder"}) when the work after the filing moved its note."""
        self.hub.journal.append(J.T_DONE, {"id": entry.id, **(moved or {})}, sync=False)
        self.hub.errors.pop(entry.id, None)
        self.dirty = True
        self.hub.refresh()

    def _note_error(self, entry: Entry, e: BaseException) -> tuple[int, str]:
        hub = self.hub
        message = f"{type(e).__name__}: {e}"[:500]
        count = hub.errors.get(entry.id, (0, ""))[0] + 1
        hub.errors[entry.id] = (count, message)
        hub.last_error = message
        hub.error_seq += 1
        hub.notify()
        return count, message

    def _attempt_failed(self, entry: Entry, e: BaseException) -> None:
        """A failure that belongs to the entry: `A`, and the third time `X` (the text stays in the journal)."""
        _, message = self._note_error(entry, e)
        log.warning("filing entry %s failed: %s", entry.id, message)
        last = entry.attempts + 1 >= ATTEMPTS  # before the `A`: another thread's refresh would count it
        try:
            self.hub.journal.append(J.T_ATTEMPT, {"id": entry.id, "error": message})
            if last:
                self.hub.journal.append(J.T_ABANDON, {"id": entry.id, "error": message})
        except OSError as w:
            self._retry(entry, w)
            return
        self.hub.refresh()

    def _retry(self, entry: Entry, e: BaseException, *, quick: bool = False) -> None:
        """A failure that may pass (a model, the network, a cap, a full disk): the entry stays first, and is tried again after a delay
        that grows, which `drain` cuts short."""
        self.kicked.clear()  # a kick before this failure got this attempt started; only a kick after it cuts its backoff short
        count, message = self._note_error(entry, e)
        log.warning("filing entry %s failed, to be tried again: %s", entry.id, message)
        self.state = "error"
        delay = 0.05 if quick else min(RETRY_LAST, RETRY_FIRST * 2 ** (count - 1))
        self._end_lot()  # the session holds for the whole process: an `ask` meanwhile sees the files as they are
        self._sleep(delay)


def carry(hub: Hub, e: Entry, *, notes_gone: bool = False) -> J.Ref:
    """Write an entry again at the tail, as it was (the same id, the same time) and with its state, in ONE record: a copy that is cut is
    whole or it is not there, and the hub takes the copy, text and state, over the original. A tombstone is carried with its whole state.
    `notes_gone` (a purge): the record of a filing whose note is not there any more is carried without its path and title."""
    state: dict[str, Any] = {}
    if e.forget is not None:
        state["forget"] = dict(e.forget)
        if not isinstance(e.forget.get("upto"), int):  # an ordinary reuse: a reader of the copy alone forgets only what was before it
            state["forget"].setdefault("seg", e.seg)  # the segment of the original
    if e.filed is not None:
        filed = e.filed
        note = str(filed.get("note") or "")
        if notes_gone and note and (is_remote(note) or not (hub.root / note.lstrip("/")).exists()):
            filed = {k: v for k, v in filed.items() if k not in ("note", "title")}
        state["filed"] = filed
    if e.attempts:
        state["attempts"], state["error"] = e.attempts, e.error or ""
    if e.failed is not None:
        state["failed"] = e.failed
    return hub.journal.append_entry(
        e.text, key=e.key, hash=e.hash, title=e.title or None, origin=e.origin, fields=e.fields, author=e.author, at=e.at,
        event_at=e.event_at, event_day=e.event_day, id=e.id, state=state or None, sync=False,
        boot=list(e.boot) if e.boot is not None else None,
    )


def reuse(hub: Hub, number: int, *, notes_gone: bool = False) -> bool:
    """Reuse one segment: what in it is not done (open, given up, a tombstone not complete) is copied forward with its state, made
    durable, and only then is the segment zeroed. Each entry is looked at again just before its copy, on what the process knows: the
    journal is read once for the lot, again after the first copy, and before a copy when another writer moved the shared tail or the last
    copy did not start where the one before it ended; an entry that a tombstone forgot meanwhile is not copied. A tombstone that is not
    seen in time (written between the look and the copy, or by a writer that does not share the hint: no map, another Windows session,
    another `/dev/shm`) lets a copy through after it: any reader of the journal finds it (a copy of an entry already forgotten), and
    before the segment of the original is zeroed a record on the tombstone names it, so that every reader forgets it, also when the
    process that made the copy died before it named it. False when the guard holds it back (what it carries would be over half a
    segment: `status` and `check` say so) or the journal refuses it (a fault)."""
    j = hub.journal
    hub.refresh()
    carried = [e for e in hub.entries.values() if e.seg == number and not e.done and not e.forgotten]
    size = sum(e.cost for e in carried)  # the bytes of the records, text and metadata
    if size > j.segment_size // 2:
        # what is carried would fill the segments again, and the next compaction would carry it again: not now. Nothing is reused behind
        # this segment either (the oldest goes first), so it is said: `status` and `check` show it.
        hub.compact_stopped = (number, size)
        return False
    last, end, stale = None, hub.pos, False
    for e in carried:
        # reading the journal after each of its own copies cost a few ms an entry, seconds for a backlog of hundreds; `end` is where the
        # next copy starts if nobody else writes: where the read stopped, or where the last copy ended
        if stale or (last is not None and j.written_after(last)):
            hub.refresh()
            end, stale = hub.pos, False
        if e.seg == number and not e.done and not e.forgotten:
            last = carry(hub, e, notes_gone=notes_gone)
            stale = (last.seg, last.off) != end
            end = (last.seg, last.end)
    if last is not None:
        j.sync(last)
        hub.refresh()
    # the copies let through whose original is in this segment, made now or by a process that died before it named them: the journal
    # says which (the hub marks a copy of an entry already forgotten), so a crash between the copies and this record loses nothing
    let_through = [e for e in hub.let_through.values() if e.seg <= number]
    named = None
    for tomb in hub.forgets() if let_through else ():
        kh = tomb.forget.get("kh") if tomb.forget is not None else None
        ids = [e.id for e in let_through if key_hash(e.key) == kh]
        if ids:
            named = j.append(J.T_FILED, {"id": tomb.id, "forgot": ids}, sync=False)
    if named is not None:
        j.sync(named)
        hub.refresh()
    return j.recycle(number)


def close_forget(hub: Hub, tomb: Entry, *, complete: bool = True) -> bool:
    """Complete the purge of a tombstone: seal the segment in use, reuse every segment before the next one, then `O`. The caller holds
    the lease. The number of the next segment (`upto`) is made durable first, in a copy of the tombstone, so a purge cut half way and
    taken up again reuses up to the same segment and seals nothing new. False when the guard of the compaction held it back.
    `complete` false: something outside the journal still holds the text (the index, while a reader holds its WAL): the segments are
    reused all the same, and `O` waits for the filer's next look.
    The other tombstones of the journal alone (`journal`: a delete's, whose files are done and that have nothing else to wait for) open
    now are completed with it: each was written before the seal, so the one seal covers them all, and a run of deletes seals once."""
    j = hub.journal
    assert tomb.forget is not None
    j.finish_recycling()  # a reuse that a crash cut half way: its segment is no longer listed, and its old bytes are still there
    hub.refresh()
    peers = [t for t in hub.forgets() if t.id != tomb.id and t.forget is not None and t.forget.get("journal")]
    # a tombstone cut half way keeps its own upto
    fresh = [t for t in (tomb, *peers) if t.forget is not None and not isinstance(t.forget.get("upto"), int)]
    if fresh:
        number = j.seal()
        last: J.Ref | None = None
        for t in fresh:
            assert t.forget is not None
            t.forget["upto"] = number
            last = carry(hub, t)
        if last is not None:
            j.sync(last)
        hub.refresh()
    upto = max(int(t.forget["upto"]) for t in (tomb, *peers) if t.forget is not None)
    hub.compact_stopped = None
    for number, _path, _header in j.segments():
        if number < upto and not reuse(hub, number, notes_gone=True):
            return False
    done = [t.id for t in peers] + ([tomb.id] if complete else [])
    last = None
    for tid in done:
        last = j.append(J.T_CLEANED, {"id": tid}, sync=False)
    if last is not None:
        j.sync(last)
        hub.refresh()
    return True


@dataclass
class Filing:
    """What the filing of one entry needs to tell the journal."""

    entry: Entry
    hub: Hub
    t0: float = field(default_factory=time.perf_counter)

    def put(self, record: dict[str, Any]) -> None:
        """The `F` record, durable when this returns."""
        self.hub.journal.append(J.T_FILED, {"id": self.entry.id, **record})

    def check(self) -> None:
        """Inside the section that files the entry, before it writes: `Forgotten` if a purge forgot the entry meanwhile."""
        self.hub.refresh()
        e = self.hub.entries.get(self.entry.id)
        if e is not None and e.forgotten:
            raise Forgotten(f"entry {self.entry.id} was forgotten while it was being filed")


def frecord(result: IngestResult, filing: Filing, related: list[str]) -> dict[str, Any]:
    """The body of the `F` record: what `Receipt.wait()` returns, and what a process that recovers the section writes. `related` are the
    ids of the notes it links to, never their titles or paths: what a purge takes out of the wiki is not left in the records of others."""
    record: dict[str, Any] = {
        "action": result.action,
        "note": result.note,
        "note_id": result.note_id,
        "folder": result.folder,
        "title": result.title,
        "related": related,
        "created_folders": list(result.created_folders),
        "deviations": [{"step": d.step, "decider": d.decider, "choice": d.choice} for d in result.decisions if d.fallback],
        "ms": int((time.perf_counter() - filing.t0) * 1000),
    }
    if result.overflow:
        record["overflow"] = dict(result.overflow)
    if filing.entry.event_at:
        record["event_at"] = filing.entry.event_at
    return record


def _lock_free(root: Path) -> bool:
    from llmw2.bundle.store import WikiStore

    with contextlib.suppress(Exception):
        return WikiStore(root, actor="status").lock_is_free()
    return False


def status(hub: Hub, root: Path) -> dict[str, Any]:
    """`Wiki.status`: the queue and the filer, from what the process has read of the journal and a few cheap looks (a directory
    listing, a stat of the segments, the free space, one read of 64 bytes for the undo log). Never `check()`, never the append lock."""
    hub.refresh()
    open_ = hub.open_entries()
    f = hub.filer
    warnings: list[str] = []
    if f is not None and f.is_alive() and not f.stopping:
        state = "running" if hub.filing else ("error" if f.state == "error" else "idle")
    elif open_ and not hub.nobody_files():
        state = "other"  # another process holds the lease
    else:
        state = "none"
    oldest: float | None = None
    if open_:
        with contextlib.suppress(ValueError):
            oldest = round(hub.age(open_[0]), 1)
    size = 0
    journal_dir = root / J.JOURNAL_DIR
    with contextlib.suppress(OSError), os.scandir(journal_dir) as it:
        for e in it:
            if e.name.endswith(".wal"):
                with contextlib.suppress(OSError):
                    size += e.stat().st_size
            elif e.name.endswith(J.QUARANTINE):
                warnings.append(f"journal file {e.name} was kept aside (its header is not valid): look at it with check()")
    if hub.journal.stuck is not None:
        seg, at = hub.journal.stuck
        warnings.append(f"the journal is not read past byte {at} of segment {seg} (a record being written, or a fault): see check()")
    if txn.pending(root) and _lock_free(root):  # a live section has its log too: only with the lock free is it an orphan
        warnings.append("an interrupted filing is waiting to be undone: opening the wiki for writing restores it")
    if state == "none" and open_:
        warnings.append(f"{len(open_)} entries are queued and no filer is running: drain() starts one")
    if state == "error" and hub.last_error:
        warnings.append(f"the filer failed and will try again: {hub.last_error}")
    if oldest is not None and oldest > 300:
        warnings.append(f"the oldest entry has waited {int(oldest)} s")
    failed = hub.failed_count()
    if failed:
        what = (
            "remember now refuses new entries (FailedBacklog); purge(key) or forget removes individual failed entries by key"
            if failed >= QUEUE_LIMIT
            else "at that many remember refuses new entries; purge(key) or forget removes individual failed entries by key"
        )
        warnings.append(f"{failed} entries given up (text kept in the journal) fill {failed} of {QUEUE_LIMIT} places of the queue: {what}")
    if open_ or failed:
        warnings.append(
            f"{len(open_) + failed} entries wait in the journal: before opening this wiki with llmw2 1.x, let the queue empty (queue and "
            "failed at 0): a 1.x does not know the journal, so its forget would not take them out (this version files them when it opens "
            "the wiki again) and its delete would leave their text in the journal"
        )
    if forgets := len(hub.forgets()):
        warnings.append(f"{forgets} purges are not complete in the journal yet: the process that holds the lease finishes them")
    if hub.compact_stopped is not None:
        seg, size = hub.compact_stopped
        warnings.append(
            f"the compaction is stopped: the oldest segment ({seg}) holds {size} bytes of entries not done, over half a segment; no "
            "segment is reused behind it and the journal grows meanwhile"
        )
    free = hub.disk_free()
    if free < DISK_RESERVE:
        warnings.append(f"less than {DISK_RESERVE >> 20} MiB free on the disk of the wiki: new entries are refused")
    with hub.cond:  # the filings the process has read whose note the limit on top-level folders sent to an existing root
        deviated = list(dict.fromkeys(
            str(e.filed.get("note") or "") for e in hub.entries.values() if e.filed and e.filed.get("overflow") and not e.forgotten
        ))
    if deviated:
        more = f" and {len(deviated) - 10} more" if len(deviated) > 10 else ""
        warnings.append(
            f"{len(deviated)} memories were filed in an existing top-level folder, as the limit on them allows no new one (see the "
            f"\"Deviated note\" lines of log.md): {', '.join(deviated[:10])}{more}"
        )
    return {
        "queue": len(open_),
        "queue_limit": QUEUE_LIMIT,
        "filing": hub.filing,
        "failed": failed,
        "oldest_s": oldest,
        "filer": state,
        "last_error": hub.last_error,
        "journal_bytes": size,
        "disk_free": free if free < (1 << 62) else 0,
        "warnings": warnings,
    }
