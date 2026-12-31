# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The passages of the raw copies of a wiki and the counts of their words, on disk (`answer_sources`, `search_passages`): a SQLite file in
the bundle's cache (PASSAGES_FILE), shared by every process on the wiki, kept in step with the raw folder a copy at a time. A copy is
split (`reading.windows`) and counted once, when it is saved (`Wiki` tells it what a write changed) or first seen, and again only when
its file changes; a copy gone (purged) leaves, its rows zeroed (`secure_delete`) and the WAL cut. The file keeps where the passages are,
their words, and hashed per-note/per-copy stamps for `said` and `latest_raws` validation, never the text, path, or title of a copy or
note: the passages an answer takes are read from the copies themselves. `best` ranks the passages of the copies it is given by BM25 on
the question as an index of just those passages would (`lexical.Bm25.scores`, the same sums to the last bit): it reads the postings of
the question's words alone, so an answer holds in memory what it ranks, not the index. The file is a cache: deleted or damaged, it is
made again from the raw copies; where it cannot be written, the index is kept in memory.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import hashlib
import heapq
import json
import logging
import os
import sqlite3
import threading
import time
from array import array
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from llmw2.agents import lexical, reading, subset
from llmw2.agents.reading import MOST_PASSAGES, PASSAGE, PASSAGE_STEP, Copy
from llmw2.bundle.document import OKFDocumentError
from llmw2.bundle.sheets import parse as parse_sheet
from llmw2.bundle.store import RACY_NS, Stamp, tree_key
from llmw2.bundle.tree import AS_NOTES, RAW, Note, is_raw, same_stamp
from llmw2.config import BUILD_WINDOW
from llmw2.errors import InputError

if TYPE_CHECKING:
    from llmw2.bundle.store import WikiStore

log = logging.getLogger(__name__)


class Making(Exception):
    """The index is not whole by the time given (`sync` and `ready` with `until`): what was made is kept, the next look goes on."""


PASSAGES_FILE = ".llmw2/cache/passages-v1.sqlite"
# what the rows depend on besides the copies: a change to how a text is split, counted, or stored makes the file again
# (7: the files made before may have lost words of copies that changed their time together, see `_add`)
FORMAT = f"{PASSAGE}/{PASSAGE_STEP}/7"
WAL_KEPT = 4 * 1024 * 1024  # bytes of the WAL file kept after a checkpoint
TEXTS_KEPT = 64  # the texts of copies kept in memory, read for the passages an answer takes
BATCH = 256  # the copies split and counted at a time, outside the file's lock, then written in one transaction
FEW = 200  # with fewer copies to rank, the postings of a word are read for those copies alone
BUSY_S = 30
MAKING_S = BUILD_WINDOW  # seconds an answer or a search gives to making the index (`Making`)
OK, NONE, BAD = 0, 1, 2  # a copy's state: indexed; nothing to read (removed, a spreadsheet); not readable (tried again when it changes)
_U64 = (1 << 64) - 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS copies(
    id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, stamp TEXT NOT NULL, state INTEGER NOT NULL,
    spans BLOB, words BLOB, length INTEGER NOT NULL DEFAULT 0, count INTEGER NOT NULL DEFAULT 0,
    wide INTEGER NOT NULL DEFAULT 0, fields TEXT NOT NULL DEFAULT '{}', day TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS words(id INTEGER PRIMARY KEY, word TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS postings(word INTEGER NOT NULL, copy INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY(word, copy))
    WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS said(copy INTEGER NOT NULL, note BLOB NOT NULL, js BLOB NOT NULL, PRIMARY KEY(copy, note)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS notes(
    note TEXT PRIMARY KEY, stamp TEXT NOT NULL, doc_hash TEXT NOT NULL, body BLOB NOT NULL, latest TEXT NOT NULL
) WITHOUT ROWID;
"""
_TABLES = ("copies", "words", "postings", "said", "notes")


class _Kept:
    """A copy as the file has it: its id, its state, the words of its passages in all and how many passages."""

    __slots__ = ("count", "day", "fields", "id", "length", "stamp", "state", "wide")

    def __init__(self, id: int, stamp: str, state: int, length: int, count: int, wide: int, fields: str, day: str) -> None:
        self.id, self.stamp, self.state, self.length, self.count, self.wide = id, stamp, state, length, count, wide
        self.fields: dict[str, str] = json.loads(fields) if fields != "{}" else {}
        self.day = day


class PassageIndex:
    """See the module. `root`: the bundle (None: in memory only, as when the file cannot be written). Thread-safe."""

    def __init__(self, root: Path | None) -> None:
        self.path = None if root is None else root / PASSAGES_FILE
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._db_id: tuple[int, int, int] | None = None  # (pid, dev, ino) of the open file; None for :memory:
        # the name of a copy (`_name`) -> the file's row, read again when another connection wrote (`data_version`)
        self._copies: dict[str, _Kept] | None = None
        self._version = -1
        self._layouts: dict[int, array[int]] = {}  # copy -> its passages, (start, size, words) in turn (`_layout`)
        self._texts: dict[str, tuple[str, str]] = {}  # the texts of the last copies read, with their stamps (`_joined`)
        self._store: WikiStore | None = None  # the store the copies are read from: the last one `sync` or `written` was given
        self._said: dict[tuple[int, bytes], frozenset[int]] = {}  # (copy, the hash of the note it is read under) -> passages it says
        self._said_all = False  # True once all rows of `said` (when <= 100_000) have been loaded for this data_version
        self._notes: dict[str, tuple[str, str, bytes, list[str]]] | None = None  # _name(rel) -> (stamp, doc_hash, body, latest)
        self._listed = -1  # the time of the raw folder when this process last listed it
        self._syncing = False
        self._began = self._done = 0  # passes of `sync` over the raw folder: started, and the last one finished whole
        self._synced = threading.Condition(self._lock)

    # -- the file ------------------------------------------------------------------------------------------------------------------

    def _ident(self) -> tuple[int, int, int] | None:
        if self.path is None:
            return None
        try:
            st = os.stat(self.path)
        except OSError:
            return None
        return (os.getpid(), st.st_dev, st.st_ino)

    def _reset_state(self) -> None:
        self._copies = None
        self._version = -1
        self._layouts = {}
        self._texts = {}
        self._said = {}
        self._said_all = False
        self._notes = None
        self._listed = -1

    def _close_db(self) -> None:
        db, self._db = self._db, None
        db_id, self._db_id = self._db_id, None
        if db is not None and (db_id is None or db_id[0] == os.getpid()):
            with contextlib.suppress(sqlite3.Error):
                db.close()
        self._reset_state()

    def _discard_file(self) -> bool:
        """Close the handle and move the damaged DB together with its WAL/SHM files to `.bad`.
        Returns True only when every existing file among DB, `-wal`, and `-shm` was moved aside."""
        self._close_db()
        if self.path is None:
            return False
        ok = True
        for suffix in ("", "-wal", "-shm"):
            target = Path(f"{self.path}{suffix}")
            for attempt in range(20):
                try:
                    if target.exists():
                        os.replace(target, f"{target}.bad")
                    break
                except OSError:
                    if attempt == 19:
                        ok = False
                    else:
                        time.sleep(0.05)
        return ok

    def _open(self) -> sqlite3.Connection:
        if self._db is not None:
            if self._db_id is None:  # :memory:
                return self._db
            if self._db_id == self._ident():
                return self._db
            self._close_db()  # replaced/removed under us (e.g. clear()) or forked process
        db = None
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                db = self._connect(str(self.path))
            except sqlite3.DatabaseError as e:
                if not isinstance(e, sqlite3.OperationalError):  # damaged: put aside with WAL/SHM, made again
                    log.warning("the passages' index is damaged, made again: %s", e)
                    if self._discard_file():
                        with contextlib.suppress(sqlite3.Error, OSError):
                            db = self._connect(str(self.path))
            except OSError:
                db = None
            if db is None:
                log.warning("the passages' index cannot be written at %s: kept in memory", self.path)
        if db is not None:
            self._db = db
            self._db_id = self._ident()
        else:
            self._db = self._connect(":memory:")
            self._db_id = None
        return self._db

    def _connect(self, where: str) -> sqlite3.Connection:
        db = sqlite3.connect(where, timeout=BUSY_S, isolation_level=None, check_same_thread=False)
        try:
            db.execute("PRAGMA secure_delete = ON")  # a copy purged leaves no words in the file's free pages
            if where != ":memory:":
                db.execute("PRAGMA journal_mode = WAL")
                db.execute("PRAGMA synchronous = NORMAL")  # a cache: a power cut may lose the last writes, never the copies
                db.execute(f"PRAGMA journal_size_limit = {WAL_KEPT}")  # what a checkpoint leaves of the WAL file
            db.execute(_SCHEMA.split(";")[0])  # meta
            row = db.execute("SELECT value FROM meta WHERE key = 'format'").fetchone()
            if row is None or row[0] != FORMAT:  # new, or of another version: re-check inside BEGIN IMMEDIATE before dropping
                rebuilt_old = False
                with _transaction(db):
                    row = db.execute("SELECT value FROM meta WHERE key = 'format'").fetchone()
                    if row is None or row[0] != FORMAT:
                        rebuilt_old = row is not None
                        for table in _TABLES:
                            db.execute(f"DROP TABLE IF EXISTS {table}")
                        for statement in _SCHEMA.split(";")[1:]:
                            if statement.strip():
                                db.execute(statement)
                        db.execute("INSERT OR REPLACE INTO meta VALUES ('format', ?)", (FORMAT,))
                if rebuilt_old and where != ":memory:":
                    db.execute("VACUUM")  # the pages of the old tables go back to the disk
        except BaseException:
            db.close()
            raise
        return db

    def close(self) -> None:
        with self._lock:
            self._close_db()

    def __len__(self) -> int:
        """The passages indexed."""
        with self._lock:
            return sum(k.count for k in self._kept().values())

    def _kept(self) -> dict[str, _Kept]:
        db = self._open()
        version = db.execute("PRAGMA data_version").fetchone()[0]
        if self._copies is None or version != self._version:
            rows = db.execute("SELECT name, id, stamp, state, length, count, wide, fields, day FROM copies").fetchall()
            self._copies = {name: _Kept(*rest) for name, *rest in rows}
            self._layouts = {}
            self._said = {}  # a copy made again may get the id of one deleted
            self._said_all = False
            self._notes = None
            self._version = version
        return self._copies

    def _notes_map(self, db: sqlite3.Connection) -> dict[str, tuple[str, str, bytes, list[str]]]:
        """Cached note metadata (`_name(rel) -> (stamp, doc_hash, body_hash, latest_raw_hashes)`), refreshed with `_kept`."""
        self._kept()
        if self._notes is None:
            self._notes = {
                note_key: (stamp, doc_hash, body, json.loads(latest))
                for note_key, stamp, doc_hash, body, latest in db.execute("SELECT note, stamp, doc_hash, body, latest FROM notes")
            }
        return self._notes

    def _layout(self, db: sqlite3.Connection, copy: int) -> array[int]:
        """A copy's passages, as (start, size, words) in turn: read once while the file does not change (a few bytes a passage)."""
        if (got := self._layouts.get(copy)) is None:
            got = self._layouts[copy] = _ints(db.execute("SELECT spans FROM copies WHERE id = ?", (copy,)).fetchone()[0])
        return got

    # -- in step with the raw folder -------------------------------------------------------------------------------------------------

    def sync(self, store: WikiStore, *, again: bool = False, until: float | None = None) -> None:
        """Take the raw copies new or changed since the file last had them, and let go of those gone: once a process for a raw folder
        that does not change (its time), `again` to look all the same. With `until` (a `time.monotonic` time), `Making` once it is
        past and copies are left: those taken are kept, the next look takes the others."""
        folder = store.root / RAW
        arrived = self._began
        while True:
            scan_at = time.time_ns()
            try:
                listed = os.stat(folder).st_mtime_ns
            except OSError:
                listed = 0
            with self._synced:
                self._store = store
                if self._done > arrived:
                    return  # a pass begun after this call has looked: the searches that waited for it do not list again
                if not self._syncing:
                    if listed == self._listed and not again:
                        return
                    self._syncing = True
                    self._began = mine = self._began + 1
                    break
                while self._syncing:
                    left = None if until is None else until - time.monotonic()
                    if left is not None and left <= 0:
                        raise Making("raw copies are being taken")
                    self._synced.wait(left)
        try:
            files: dict[str, str] = {}
            for entry in _listing(folder):
                try:
                    st = entry.stat()
                except OSError:
                    continue  # removed concurrently between scandir and stat
                files[f"/{RAW}/{entry.name}"] = f"{st.st_mtime_ns}:{st.st_size}"
            with self._lock:
                kept = self._kept()
                names = {_name(raw) for raw in files}
                gone = [name for name in kept if name not in names]
                new = [raw for raw, stamp in files.items() if (k := kept.get(_name(raw))) is None or k.stamp != stamp]
            self._remove(gone)
            if not self._add(store, [(raw, files[raw]) for raw in new], until):
                raise Making(f"{len(new)} raw copies to take, some left")
            with self._lock:
                self._listed = listed if (listed == 0 or listed < scan_at - RACY_NS) else -1
                self._done = mine
        finally:
            with self._synced:
                self._syncing = False
                self._synced.notify_all()

    def written(self, store: WikiStore, paths: Iterable[str] | None) -> None:
        """A write of this process changed `paths` (bundle paths; None: not known): the raw copies among them are taken now, once the
        file exists (a wiki that never answered with its sources, nor searched, gets no file)."""
        with self._lock:
            self._store = store
            if not self.made():
                return  # no index yet: the first answer or search, or `Wiki.build_index`, makes it from the raw folder
        if paths is None:
            self.sync(store, again=True)
            return
        raws = {f"/{RAW}/{p.split('/')[-1]}" for p in paths if p.lstrip("/").startswith(f"{RAW}/") and p.endswith(".md")}
        if not raws:
            return
        here: list[tuple[str, str]] = []
        gone: list[str] = []
        for raw in sorted(raws):
            try:
                st = os.stat(store.root / raw.lstrip("/"))
                here.append((raw, f"{st.st_mtime_ns}:{st.st_size}"))
            except FileNotFoundError:
                gone.append(raw)
            except OSError:
                pass  # the next look at the folder takes it
        self._remove([_name(raw) for raw in gone])
        with self._lock:
            kept = self._kept()
            here = [(raw, stamp) for raw, stamp in here if (k := kept.get(_name(raw))) is None or k.stamp != stamp]
        self._add(store, here)

    def forget(self, store: WikiStore) -> bool:
        """After a purge: the copies gone or changed are taken as `sync` takes them (the rows of those gone zeroed), cached note rows
        cleared, the WAL written into the file and cut to nothing, and any `.bad` files removed; with no file nothing is made (no copy
        is split), though `.bad` files are still removed. Whether the WAL was cut and `.bad` files removed."""
        done = True
        if self.made():
            self.sync(store, again=True)
            with self._lock:
                db = self._open()
                with _transaction(db):
                    db.execute("DELETE FROM notes")
                self._notes = None
                if self.path is not None:
                    try:
                        done = not db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
                    except sqlite3.OperationalError:
                        done = False
        if self.path is not None:
            for bad in self.path.parent.glob(f"{self.path.name}*.bad"):
                try:
                    bad.unlink()
                except OSError:
                    done = False
        return done

    def _remove(self, names: Collection[str]) -> None:
        """Let go of the copies of these names (`_name`)."""
        if not names:
            return
        with self._lock:
            db = self._open()
            with _transaction(db):
                for name in names:
                    self._delete(db, name)
                self._texts.clear()
            self._copies = None
            if self.path is not None:  # the pages written before the delete leave the WAL too (no reader of another process holds it)
                with contextlib.suppress(sqlite3.OperationalError):
                    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    @staticmethod
    def _delete(db: sqlite3.Connection, name: str) -> None:
        row = db.execute("SELECT id, words FROM copies WHERE name = ?", (name,)).fetchone()
        if row is None:
            return
        copy, words = row
        if words:
            ids = _ints(words)
            db.executemany("DELETE FROM postings WHERE word = ? AND copy = ?", ((w, copy) for w in ids))
            # a word no copy holds any longer goes too: a copy purged leaves none of its words in the file
            db.executemany("DELETE FROM words WHERE id = ? AND NOT EXISTS (SELECT 1 FROM postings WHERE word = ?)", ((w, w) for w in ids))
        db.execute("DELETE FROM said WHERE copy = ?", (copy,))
        db.execute("DELETE FROM copies WHERE id = ?", (copy,))

    def _add(self, store: WikiStore, raws: Sequence[tuple[str, str]], until: float | None = None) -> bool:
        """Split, count and write `raws`; False when `until` passed before all of them were (those split are written)."""
        for at in range(0, len(raws), BATCH):
            made = []
            for raw, stamp in raws[at : at + BATCH]:  # outside the lock: the slow part
                if until is not None and time.monotonic() > until:
                    break
                made.append((raw, stamp, *_split(store, raw)))
            with self._lock:
                db = self._open()
                with _transaction(db):
                    # the old rows of every copy go before a new one comes in: `_delete` lets go of the words with no posting left, and
                    # the postings of the copies put in are written last, so a word they share would go with the next old copy
                    for raw, stamp, *_ in made:
                        row = db.execute("SELECT stamp FROM copies WHERE name = ?", (_name(raw),)).fetchone()
                        if row is not None and row[0] != stamp:
                            self._delete(db, _name(raw))
                    rows: list[tuple[int, int, bytes]] = []
                    for raw, stamp, state, spans, counts, fields, day in made:
                        rows += self._insert(db, raw, stamp, state, spans, counts, fields, day)
                    rows.sort()  # in the order of the table's key: far fewer pages written than word by word of each copy
                    db.executemany("INSERT INTO postings(word, copy, data) VALUES (?, ?, ?)", rows)
                self._copies = None
            if len(made) < len(raws[at : at + BATCH]):
                return False
        return True

    def ready(self, copies: Sequence[Copy], until: float) -> None:
        """Work out, by `until`, which passages of `copies` the notes they are read under say (`best` reads it): `Making` when the
        time passes before one still to work out (what was worked out is kept). One already known, in memory or in the file, is never
        timed: with all known, never `Making`."""
        with self._lock:
            db = self._open()
            kept = self._kept()
            self._preload_said(db)
            for copy in copies:
                if (k := kept.get(_name(copy.raw))) is not None and k.state == OK and k.count:
                    self._said_by(db, k.id, copy.raw, copy, until)

    def _preload_said(self, db: sqlite3.Connection) -> None:
        """Load the `said` table in one scan (up to 100_000 rows) so `ready`/`best` avoid a query per copy."""
        if self._said_all:
            return
        rows = db.execute("SELECT copy, note, js FROM said LIMIT 100001").fetchall()
        if len(rows) <= 100_000:
            self._said = {(c, n): frozenset(_ints(js)) for c, n, js in rows}
            self._said_all = True

    def _record_notes(
        self,
        db: sqlite3.Connection,
        note_rows: Sequence[tuple[str, str, str, bytes, str]],
    ) -> None:
        if not note_rows:
            return
        with _transaction(db):
            db.executemany("INSERT OR REPLACE INTO notes VALUES (?, ?, ?, ?, ?)", note_rows)
        if self._notes is not None:
            for note_key, stamp, doc_hash, body, latest in note_rows:
                self._notes[note_key] = (stamp, doc_hash, body, json.loads(latest))

    @staticmethod
    def _insert(
        db: sqlite3.Connection,
        raw: str,
        stamp: str,
        state: int,
        spans: list[tuple[int, int]],
        counts: list[dict[str, int]],
        fields: dict[str, str],
        day: str,
    ) -> list[tuple[int, int, bytes]]:
        """Put a copy in the file, but for its postings: returned, (word, copy, data), for the caller to insert."""
        name = _name(raw)
        if (row := db.execute("SELECT stamp FROM copies WHERE name = ?", (name,)).fetchone()) is not None and row[0] == stamp:
            return []  # taken meanwhile by another process
        PassageIndex._delete(db, name)
        vocabulary = sorted({w for c in counts for w in c})
        db.executemany("INSERT OR IGNORE INTO words(word) VALUES (?)", ((w,) for w in vocabulary))
        ids: dict[str, int] = {}
        for at in range(0, len(vocabulary), 500):
            part = vocabulary[at : at + 500]
            marks = ",".join("?" * len(part))
            ids.update(db.execute(f"SELECT word, id FROM words WHERE word IN ({marks})", part).fetchall())
        lengths = [sum(c.values()) for c in counts]
        layout = array("I")
        for (start, size), length in zip(spans, lengths, strict=True):
            layout.extend((start, size, length))
        # a posting is (passage, times, words of the passage) in turn, in two bytes each unless a copy has more passages (or longer)
        wide = int(max([len(spans), *lengths, *(t for c in counts for t in c.values())], default=0) > 0xFFFF)
        postings: dict[int, array[int]] = {}
        for j, (c, length) in enumerate(zip(counts, lengths, strict=True)):
            for word, times in c.items():
                if (data := postings.get(ids[word])) is None:
                    data = postings[ids[word]] = array("I" if wide else "H")
                data.extend((j, times, length))
        cur = db.execute(
            "INSERT INTO copies(name, stamp, state, spans, words, length, count, wide, fields, day)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                name,
                stamp,
                state,
                layout.tobytes(),
                array("I", postings).tobytes(),
                sum(lengths),
                len(spans),
                wide,
                json.dumps(fields, ensure_ascii=False),
                day,
            ),
        )
        copy = cur.lastrowid
        assert copy is not None
        return [(w, copy, d.tobytes()) for w, d in postings.items()]

    # -- ranking ---------------------------------------------------------------------------------------------------------------------

    def made(self) -> bool:
        """Whether the file is open or exists (`written` takes nothing before)."""
        with self._lock:
            if self.path is None:
                return True
            if self._db is not None and (self._db_id is None or self._db_id == self._ident()):
                return True
            return self.path.exists()

    def states(self, raws: Iterable[str]) -> dict[str, int]:
        """The state of each of `raws` the file has (OK, NONE, BAD)."""
        with self._lock:
            kept = self._kept()
            return {raw: k.state for raw in raws if (k := kept.get(_name(raw))) is not None}

    def attributes(self, raws: Iterable[str]) -> dict[str, tuple[str, dict[str, str]]]:
        """The day of each copy (`WikiStore.raw_day`, "" with none) and the fields at the head of its text (`subset.fields`), by its
        path: what `subset.named` reads."""
        with self._lock:
            kept = self._kept()
            return {raw: (k.day, k.fields) for raw in raws if (k := kept.get(_name(raw))) is not None}

    def head(self, copy: Copy) -> tuple[Copy, int, str] | None:
        """A copy's first passage, as `best` gives a passage; None for a copy with none."""
        with self._lock:
            db = self._open()
            k = self._kept().get(_name(copy.raw))
            if k is None or k.state != OK or not k.count:
                return None
            layout = self._layout(db, k.id)
            start, span = layout[0], layout[1]
            joined = self._joined(copy.raw)
            if joined is None or copy.resolve() is None:
                return None
            return (copy, start, joined[start : start + span])

    def best(self, question: str, copies: Sequence[Copy], chars: int) -> list[tuple[Copy, int, str]]:
        """The passages of the copies (as the file has them: `Copy.text` is not read) that match the question best, in at most `chars`
        characters, best first: ranked by their BM25 over the passages of all the copies, ties in the order of the copies, then of
        their passages. At most MOST_PASSAGES; none with no word of the question, none that overlaps one taken of the same copy, none
        that the note its copy is read under already says word for word; one that does not fit in what is left is passed over. The
        same as `reading.best_passages` of these copies with their texts."""
        with self._lock:
            db = self._open()
            kept = self._kept()
            order: dict[int, int] = {}  # copy -> its place among the copies
            under: dict[int, Copy] = {}
            for copy in copies:
                if (k := kept.get(_name(copy.raw))) is not None and k.state == OK and k.count and k.id not in order:
                    order[k.id] = len(order)
                    under[k.id] = copy
            if not order or chars < 1:
                return []
            self._preload_said(db)
            said = {c: self._said_by(db, c, under[c].raw, under[c]) for c in order}
            n = 0
            size = 0
            for c in order:
                k = kept[_name(under[c].raw)]
                n += k.count - len(said[c])
                if said[c]:
                    layout = self._layout(db, c)
                    size += k.length - sum(layout[3 * j + 2] for j in said[c])
                else:
                    size += k.length
            if n < 1:
                return []
            avg = (size / n) or 1.0
            total: dict[tuple[int, int], float] = {}
            few = len(order) < FEW
            for word in dict.fromkeys(lexical.words(question)):  # in the question's order, as `Bm25.scores`
                row = db.execute("SELECT id FROM words WHERE word = ?", (word,)).fetchone()
                if row is None:
                    continue
                if few:
                    marks = ",".join("?" * len(order))
                    rows = db.execute(f"SELECT copy, data FROM postings WHERE word = ? AND copy IN ({marks})", (row[0], *order))
                else:
                    rows = db.execute("SELECT copy, data FROM postings WHERE word = ?", (row[0],))
                found: list[tuple[tuple[int, int], int, int]] = []
                for c, data in rows:
                    if c not in order:
                        continue
                    entries, skip = _ints(data, kept[_name(under[c].raw)].wide), said[c]
                    for i in range(0, len(entries), 3):
                        if entries[i] not in skip:
                            found.append(((c, entries[i]), entries[i + 1], entries[i + 2]))
                if not found:
                    continue
                weight = lexical.idf(n, len(found))
                for key, f, length in found:
                    total[key] = total.get(key, 0.0) + lexical.term(weight, f, length, avg)
            # best first, ties in the order of the copies, then of their passages: taken off a heap, so that only those looked at are
            # sorted; once what is left is shorter than the shortest passage scored, none is looked at further
            ranked = [(-s, order[c], j, c) for (c, j), s in total.items() if s > 0]
            if not ranked:
                return []
            shortest = min(self._layout(db, c)[3 * j + 1] for _, _, j, c in ranked)
            heapq.heapify(ranked)
            out: list[tuple[Copy, int, str]] = []
            left = chars
            while ranked and left >= shortest:
                _, _, j, c = heapq.heappop(ranked)
                layout = self._layout(db, c)
                start, span = layout[3 * j], layout[3 * j + 1]
                copy = under[c]
                if span <= left and not any(o is copy and s < start + span and start < s + len(t) for o, s, t in out):
                    if (joined := self._joined(copy.raw)) is None or copy.resolve() is None:
                        continue
                    out.append((copy, start, joined[start : start + span]))
                    left -= span
                    if len(out) >= MOST_PASSAGES:
                        break
            return out

    def prime_notes(self, notes: Sequence[Note]) -> None:
        """Prime `said` and per-note hashed metadata (`notes`) for `notes` without storing any plaintext note path or title.
        Only notes older than `RACY_NS` are persisted in `notes`, so a same-tick hand edit cannot leave a stale cached row."""
        racy_before = time.time_ns() - RACY_NS
        with self._lock:
            db = self._open()
            kept = self._kept()
            note_rows: list[tuple[str, str, str, bytes, str]] = []
            for note in notes:
                raws = ["/" + rel.strip().lstrip("/") for rel in latest_raws(note)]
                if not raws:
                    continue
                body_digest = _body_hash(note.main_body())
                stamp = _note_file_stamp(note, racy_before)
                if stamp is not None:
                    note_rows.append(
                        (
                            _name(note.rel),
                            stamp,
                            _doc_hash(note),
                            body_digest,
                            json.dumps([_name(r) for r in raws], separators=(",", ":")),
                        )
                    )
                for raw in raws:
                    if (k := kept.get(_name(raw))) is not None and k.state == OK and k.count:
                        self._said_by(db, k.id, raw, note)
            self._record_notes(db, note_rows)

    def _joined(self, raw: str) -> str | None:
        """A copy's text as `reading.windows` joins it, read from the copy itself: the file keeps where its passages are and their words,
        never its text, so that a copy deleted or purged leaves no sentence of it in the file. None when it cannot be read or changed
        since it was split (the next look at the folder takes it again). The last few are kept."""
        store, k = self._store, (self._copies or {}).get(_name(raw))
        if store is None or k is None:
            return None
        if (got := self._texts.get(raw)) is not None and got[0] == k.stamp:
            return got[1]
        try:
            st = os.stat(store.root / raw.lstrip("/"))
            if f"{st.st_mtime_ns}:{st.st_size}" != k.stamp:
                return None
            joined = reading._joined(store.read(raw).body)[0]
        except (OSError, ValueError, InputError, OKFDocumentError):
            return None
        if len(self._texts) >= TEXTS_KEPT:
            self._texts.pop(next(iter(self._texts)))
        self._texts[raw] = (k.stamp, joined)
        return joined

    def _said_by(self, db: sqlite3.Connection, copy: int, raw: str, source: Note | Copy, until: float | None = None) -> frozenset[int]:
        """The passages of a copy that the note it is read under says word for word: kept in the file by the hash of the note's main
        body. For a lazy `Copy` carrying `body_hash`, hits in memory or in the file never load the note. `Making` when they are still
        to work out (neither in memory nor in the file) and `until` (a `time.monotonic` time) passed."""
        body: str | None = None
        if isinstance(source, Copy):
            digest = source.body_hash
            if digest is None:
                note = source.resolve()
                if note is None:
                    return frozenset()
                body = note.main_body()
                digest = _body_hash(body)
        else:
            body = source.main_body()
            digest = _body_hash(body)
        key = (copy, digest)
        if (got := self._said.get(key)) is not None:
            return got
        row = None if self._said_all else db.execute("SELECT js FROM said WHERE copy = ? AND note = ?", key).fetchone()
        if row is not None:
            got = frozenset(_ints(row[0]))
        else:
            if until is not None and time.monotonic() > until:
                raise Making("what the notes say of their copies, some left")
            if body is None:
                assert isinstance(source, Copy)
                note = source.resolve()
                if note is None:
                    return frozenset()
                body = note.main_body()
                key = (copy, _body_hash(body))
            layout = self._layout(db, copy)
            joined = self._joined(raw)
            if joined is None:  # not read now (held by another program, changed since it was split): nothing is said, nothing kept
                log.warning("a source could not be read to see what its note says of it, all its passages kept: %s", raw)
                return frozenset()
            text = " ".join(body.split())
            js = [j for j in range(len(layout) // 3) if " ".join(joined[layout[3 * j] : layout[3 * j] + layout[3 * j + 1]].split()) in text]
            with _transaction(db):
                db.execute("INSERT OR REPLACE INTO said VALUES (?, ?, ?)", (*key, array("I", js).tobytes()))
            got = frozenset(js)
        if len(self._said) > 100_000:
            self._said.clear()
            self._said_all = False
        self._said[key] = got
        return got


class Sources:
    """`answer_sources` and `search_passages`: the passages of the raw copies of a wiki (`Wiki` holds one; a wiki on the client's
    models borrows the one of the wiki it is made from, `memory.with_client`), in the index on disk (`passageindex.PassageIndex`,
    `root`: the bundle; None: in memory), which the wiki's writes keep in step (`written`) and every answer and search brings up to the
    raw folder first. Thread-safe."""

    def __init__(self, root: Path | None) -> None:
        self.passages = PassageIndex(root)

    def copies(
        self, store: WikiStore, notes: Sequence[Note], until: float | None = None, *, sync: bool = True
    ) -> tuple[list[reading.Copy], int]:
        """The raw copies whose passages may be read under `notes`, each under the first that cites it, and how many could not be read:
        the latest copy of each origin a note cites (`latest_raws`), a copy removed, of a spreadsheet, gone or that cannot be read
        (held by another program, not text: tried again once its file changes) left out. `until`: `PassageIndex.sync`; `sync` False
        when the caller has just brought the index up to the raw folder."""
        if sync:
            self.passages.sync(store, until=until)
        under = _under(notes)
        states = self.passages.states(under)
        copies = [reading.Copy(raw, "", note) for raw, note in under.items() if states.get(raw) == OK]
        return copies, sum(1 for raw in under if states.get(raw) == BAD)

    def copies_indexed(
        self,
        store: WikiStore,
        front: Sequence[Note],
        citers: Mapping[str, tuple[Stamp, str, list[str]]],
        *,
        with_status: Callable[[list[Note]], list[Note]] | None = None,
        until: float | None = None,
    ) -> tuple[list[reading.Copy], int]:
        """`copies` without loading the whole wiki: `front` (notes already selected or found, in order) take precedence, then the
        remaining notes from `SearchIndex.raw_citers` (`citers`) in tree order. Cached notes whose file stamp and `docs` stamp/hash
        match and are older than `RACY_NS` produce lazy `Copy` objects without reading their files; uncached, racy, or hand-edited
        notes are read individually via `store.note_at` and their hashed metadata stored in `passages-v1.sqlite`."""
        self.passages.sync(store, until=until)
        with self.passages._lock:
            db = self.passages._open()
            kept = dict(self.passages._kept())
            notes_cache = dict(self.passages._notes_map(db))

        under: dict[str, reading.Copy] = {}
        unread_raws: set[str] = set()
        front_rels = {n.rel for n in front}
        for note in front:
            for rel in latest_raws(note):
                raw = "/" + rel.strip().lstrip("/")
                if raw in under or raw in unread_raws:
                    continue
                k = kept.get(_name(raw))
                if k is None:
                    continue
                if k.state == OK:
                    under[raw] = reading.Copy(raw, "", note)
                elif k.state == BAD:
                    unread_raws.add(raw)

        if not kept:
            return list(under.values()), len(unread_raws)

        now_ns = time.time_ns()
        racy_before = now_ns - RACY_NS
        note_rows: list[tuple[str, str, str, bytes, str]] = []

        def make_loader(note_rel: str) -> Callable[[], Note | None]:
            def load() -> Note | None:
                loaded = store.note_at(note_rel)
                if loaded is None:
                    return None
                return with_status([loaded])[0] if with_status is not None else loaded

            return load

        ordered_rels = sorted((rel for rel in citers if rel not in front_rels), key=_in_tree)
        for rel in ordered_rels:
            doc_stamp, d_hash, raw_targets = citers[rel]
            d_mtime, _d_size, _d_ino = doc_stamp
            if not any(
                r not in under and r not in unread_raws and (k := kept.get(_name(r))) is not None and k.state in (OK, BAD)
                for r in raw_targets
            ):
                continue
            note_key = _name(rel)
            cached = notes_cache.get(note_key)
            cached_stamp = _parse_stamp(cached[0]) if cached is not None else None
            racy = d_mtime == 0 or d_mtime >= now_ns - RACY_NS
            if (
                cached is not None
                and cached_stamp is not None
                and not racy
                and same_stamp(cached_stamp, doc_stamp)
                and cached[1] == d_hash
            ):
                body_digest, latest_hashes = cached[2], cached[3]
                by_hash = {_name(r): r for r in raw_targets}
                ordered_raws = [by_hash[h] for h in latest_hashes if h in by_hash]
                loader = make_loader(rel)
                for raw in ordered_raws:
                    if raw in under or raw in unread_raws:
                        continue
                    k = kept.get(_name(raw))
                    if k is None:
                        continue
                    if k.state == OK:
                        under[raw] = reading.Copy(raw, "", load=loader, body_hash=body_digest)
                    elif k.state == BAD:
                        unread_raws.add(raw)
            else:
                loaded_note = store.note_at(rel)
                if loaded_note is None:
                    continue
                ordered_raws = ["/" + r.strip().lstrip("/") for r in latest_raws(loaded_note)]
                body_digest = _body_hash(loaded_note.main_body())
                doc_hash = _doc_hash(loaded_note)
                disk_stamp = _note_file_stamp(loaded_note, racy_before)
                if ordered_raws and disk_stamp is not None:
                    note_rows.append(
                        (
                            note_key,
                            disk_stamp,
                            doc_hash,
                            body_digest,
                            json.dumps([_name(r) for r in ordered_raws], separators=(",", ":")),
                        )
                    )
                shown = with_status([loaded_note])[0] if with_status is not None else loaded_note
                for raw in ordered_raws:
                    if raw in under or raw in unread_raws:
                        continue
                    k = kept.get(_name(raw))
                    if k is None:
                        continue
                    if k.state == OK:
                        under[raw] = reading.Copy(raw, "", shown, body_hash=body_digest)
                    elif k.state == BAD:
                        unread_raws.add(raw)

        if note_rows:
            with self.passages._lock:
                self.passages._record_notes(self.passages._open(), note_rows)
        return list(under.values()), len(unread_raws)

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
        """For each of `notes` and each raw copy it cites (`latest_raws`), which passages of the copy the note says word for word
        (`PassageIndex.prime_notes`): what the first answer would work out, done ahead (`Wiki.build_index`, a note written)."""
        if sync:
            self.passages.sync(store)
        self.passages.prime_notes(notes)

    def forget(self, store: WikiStore) -> bool:
        """After a purge (`PassageIndex.forget`): whether the words of the copies purged are gone from the index's files."""
        try:
            return self.passages.forget(store)
        except Exception as e:
            log.warning("the passages' index did not forget the copies purged: %s", e)
            return False

    def close(self) -> None:
        self.passages.close()


def _in_tree(rel: str) -> tuple[Any, str]:
    return tree_key(rel), rel


def _body_hash(body: str) -> bytes:
    return hashlib.blake2b(body.encode("utf-8"), digest_size=16).digest()


def _doc_hash(note: Note) -> str:
    text = f"{note.title}\n{note.summary}\n\n{note.main_body()}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _note_file_stamp(note: Note, racy_before: int) -> str | None:
    """Formatted `mtime:size:ino` stamp for `note`, or None when missing or still within `RACY_NS`."""
    if note.stamp is not None:
        mtime, size, ino = note.stamp
    else:
        try:
            st = os.stat(note.path)
        except OSError:
            return None
        mtime, size, ino = st.st_mtime_ns, st.st_size, st.st_ino
    if mtime <= 0 or mtime >= racy_before:
        return None
    return f"{mtime}:{size}:{ino & _U64}"


def _parse_stamp(text: str) -> Stamp | None:
    parts = text.split(":")
    if len(parts) != 3:
        return None
    try:
        return (int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        return None


def _under(notes: Sequence[Note]) -> dict[str, Note]:
    """The latest raw copy of each origin `notes` cite ("/raw/…"), with the first note that cites it."""
    under: dict[str, Note] = {}
    for note in notes:
        for rel in latest_raws(note):
            under.setdefault("/" + rel.strip().lstrip("/"), note)
    return under


def latest_raws(note: Note, *, every: bool = False) -> list[str]:
    """The raw copies a note cites, newest first, only the latest of each origin (older versions of a sheet left out). Without
    the newest when the note is its very text, unless `every`."""
    seen: set[object] = set()
    out = []
    for source in reversed(note.frontmatter.get("sources") or []):
        if not isinstance(source, dict) or not is_raw(source.get("resource")):
            continue
        steps = source.get("steps")
        if not every and not seen and isinstance(steps, dict) and steps.get("name") == AS_NOTES:
            continue  # the note is this very text, and nothing was filed in it since: no word of the copy is news
        origin = source.get("origin")
        key = (origin.get("source"), origin.get("account"), origin.get("id")) if isinstance(origin, dict) else source["resource"]
        if key not in seen:
            seen.add(key)
            out.append(str(source["resource"]))
    return out


def _split(store: WikiStore, raw: str) -> tuple[int, list[tuple[int, int]], list[dict[str, int]], dict[str, str], str]:
    """A raw copy as the file keeps it (never its text): its state, its passages (where they start in the text as `reading.windows`
    joins it, and their size), the counts of their words, the fields at the head of its text (`subset.fields`) and the day of its
    event (`WikiStore.raw_day`, "" with none)."""
    try:
        doc = store.read(raw)
    except FileNotFoundError:
        return NONE, [], [], {}, ""
    except (OSError, ValueError, InputError, OKFDocumentError) as e:  # held by another program, not text: tried again once it changes
        log.warning("a source the answers may read cannot be read, left out: %s (%s)", raw, e)
        return BAD, [], [], {}, ""
    if doc.frontmatter.get("removed") or parse_sheet(doc.body) is not None:
        return NONE, [], [], {}, ""
    _, spans, counts = reading._counted(doc.body)
    day = doc.frontmatter.get("event_day")
    return OK, spans, [dict(c) for c in counts], subset.fields(doc.body), str(day)[:10] if day else ""


def _listing(folder: Path) -> list[os.DirEntry[str]]:
    """The raw copies of a raw folder (none when it is not there)."""
    with contextlib.suppress(FileNotFoundError, NotADirectoryError), os.scandir(folder) as listing:
        return [entry for entry in listing if entry.name.endswith(".md") and entry.is_file()]
    return []


def _name(raw: str) -> str:
    """The name a copy or note has in the file: a hash of its path, so that a copy or note purged leaves not even its name (its title,
    in the path) in the file, nor in its WAL when a purge is cut before the file hears of it."""
    return hashlib.blake2b(raw.encode("utf-8"), digest_size=16).hexdigest()


def _ints(data: bytes, wide: int = 1) -> array[int]:
    out = array("I" if wide else "H")
    out.frombytes(data)
    return out


@contextlib.contextmanager
def _transaction(db: sqlite3.Connection) -> Iterator[None]:
    if db.in_transaction:
        yield
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")
