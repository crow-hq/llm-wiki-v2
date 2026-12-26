# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Transactions on the bundle: what a write section changes is undone if the section does not finish.

A section of `WikiStore.lock()` is a transaction. Before the store touches a path for the first time in it, the image the
path had is appended to an undo log (`.llmw2/journal/undo`) and made durable; the change is made only after. When the
section ends, every file it touched is flushed, a `commit` record is made durable and the log is emptied. A log that is not
empty while nobody holds the bundle's lock belongs to a process that died: `recover` puts every path back as the log says,
so the bundle is what it was before the section, never a half of it. The same code rolls back a section that raised.

One record per line, `<crc32 of the json, 8 hex> <json>`, with a version (`v`). Records, each naming a path (`p`, relative to
the bundle):

  new   the path did not exist; `post`: the hash of what is written
  copy  the path held what the file `trash` holds (`pre` is its hash) and goes to `post` (a hash, or null when it is deleted)
  post  a further state the same path goes to (a path is rewritten more than once in a section)
  len   the path was `n` bytes long and gets `adds` appended: pairs of a length and a hash, never the text
  app   a further append to a path with a `len` record (`addn`, `addh`)
  patch bytes of the path are overwritten in place by the same number of bytes (`segs`: offset and length of each; `trash`: a file
        holding the bytes as they were and, after them, as they go to; `h0`, `h1`: their hashes). The image is the bytes of the
        segments only, never the file; the trash file is erased (zeroed and flushed) before it is deleted, so what a purge
        overwrites does not survive in a copy
  dir   the folder did not exist
  rmdir the folder existed and goes
  mv    the folder was moved whole to `to`, where nothing was. A record names a path as it was when the record was made, and no name is
        used again across a move of the section (`Txn._check_names`), so each path has one place in the order of undoing
  back  made by the recovery: what came after the `mv` that is record `n` is undone, and its folder is going back
  held  made by the recovery, which stopped: another program holds the file `p` (`blocked`)
  decl  one record for what the section is about to do to several paths: `new` (paths that do not exist yet), `len` (the
        length each path has now, which it will be appended to), `copy` (paths it will rewrite or delete: for each, the file of
        the trash that holds its image and the image's hash). The caller knows them before the first write, and the section
        then pays one flush for all of them instead of one each
  commit  everything is durable; `id` is the caller's own identifier of what the section did, if it gave one

The log holds no text of a note, a log line or a raw copy, only hashes and lengths, and, in the commit record of a section that filed
an entry of the journal, what the section did for it (`r`: the title and path of the note and the ids of its links). A preallocated
log is not zeroed when a section ends, so the paths and that title stay in its bytes until later sections write over them; a purge
zeroes the whole log (`wipe`) after its sections. Besides that, the log holds only hashes and lengths: the image a rewritten
file had is kept as a hard link to it in `.llmw2/journal/trash/` (the file is replaced, so the old one lives on under that name;
where the file system has no hard links, a copy), emptied when the section ends. On POSIX the log is a segment of the journal's
format (preallocated and
filled with zeros that were written, a new salt for each section, a CRC for each record, `fdatasync`, never truncated); on Windows
a file of lines, truncated at the end, as ever: there a preallocated file gains nothing.

Undoing does not overwrite what somebody else wrote after the crash (an older version of the library, a hand edit, git), except for
what a declaration (`decl`) covers: a path is put back only when it is as the log expects (the image before, or one of the states
the section was going to write, or a file a crash left empty); any other content is left alone and written in
`.llmw2/journal/conflicts`, which `check` reports. A path in a `decl` record has no hash of what it was going to hold, so the
undo removes a declared new file and cuts a declared length whatever follows: lines that a process which does not recover (a library
of an older version) appended to `log.md` after the crash, before the first lock of this one, are cut with the section's own. A declared
image (`decl` `copy`) has its hash, and the first write of its path a `post` record: it is put back as the image of a `copy` record is,
never over content somebody else wrote.
The recovery runs at the first lock, before any other write of this library.

A folder moved goes back with whatever was put in it since: whole or, when another program is in it (on Windows such a folder does not
move) or somebody made the old one again, file by file. Before it goes back, a `back` record says that what came later is undone, and no
recovery undoes it again. A file that a program holds open and does not let go keeps the log pending and raises `RestoreBlocked`: nobody
writes on half a wiki, and the next lock goes on from there.

Not covered, as ever: the caches in `.llmw2/` (a classifier's answers, the vectors).
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import contextvars
import hashlib
import json
import logging
import os
import secrets
import shutil
import sys
import threading
import time
import zlib
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llmw2.bundle import journal, links
from llmw2.errors import WikiError

log = logging.getLogger(__name__)

JOURNAL_DIR = ".llmw2/journal"
UNDO_FILE = f"{JOURNAL_DIR}/undo"
CONFLICTS_FILE = f"{JOURNAL_DIR}/conflicts"
TRASH_DIR = f"{JOURNAL_DIR}/trash"
GITIGNORE_FILE = f"{JOURNAL_DIR}/.gitignore"
GITIGNORE_TEXT = "# written by llmw2: transient files of the bundle, never kept in git\n*\n!.gitignore\n"
ASIDE = "aside"  # the start of the name of a folder that keeps the log and the trash of a section not undone whole
ELSEWHERE = (
    "an interrupted write changed files through a link out of the wiki, or moved a folder that is a link or not one of the notes, and it "
    "was not put back. What was there is kept here, in the trash next to this file: put it right, then delete this folder. It is about"
)
RAW = "raw"  # as llmw2.bundle.tree.RAW
# A record that this version does not know, of another kind or with another `v`, stops the recovery (`_newer`): what an older version must
# not pass over as it undoes a section takes a kind or a `v` of its own.
VERSION = 1
KINDS = frozenset(
    {"new", "copy", "post", "len", "app", "patch", "dir", "rmdir", "decl", "mv", "back", "held", "filed", "commit"}
)
UNKNOWN = {"v": VERSION + 1}  # in the place of a record that is whole and cannot be read: only the version that wrote it can say what it is
UNDO_SIZE = 1 << 20  # the preallocated log; it grows, once, if a section needs more
PREALLOCATED = sys.platform != "win32"  # tests set it to run the other format
REPLACE_ATTEMPTS = 6  # as for a note: a reader may hold the file for a moment on Windows
_BINARY = getattr(os, "O_BINARY", 0)
_WINDOWS = os.name == "nt"  # tests set it to run the other rules


class Rerun(BaseException):
    """A section that ends to run again (`ahead.Unanswered`): the store forgets only the folders it wrote in."""


class TxnUnsupported(WikiError, RuntimeError):
    """A write the undo log cannot cover was made inside a transaction (a folder moved out of the wiki, a name used again after a move)."""


class RestoreBlocked(WikiError, OSError):
    """An interrupted section cannot be undone yet: a file that has to go back is held by another program, or a newer version wrote the undo
    log. It is kept, and the next lock tries again. An `OSError`, which passes: the filer keeps what waits in the queue."""


@dataclass
class Restored:
    """What `recover` found and did."""

    rolled_back: bool = False  # an interrupted section was undone
    committed: bool = False  # the section had committed: the log was only emptied
    paths: int = 0  # paths put back
    conflicts: list[str] = field(default_factory=list)  # paths left alone because they changed after the crash
    id: str | None = None  # of the section that had committed: the journal entry it filed
    result: dict[str, Any] | None = None  # what that section said it did (the body of the `F` record the filer owes the journal)


_current: contextvars.ContextVar[Txn | None] = contextvars.ContextVar("llmw2_txn", default=None)


def current() -> Txn | None:
    """The transaction of this thread (or of the copies of its context), if a section is open: one that has ended, whose context
    a thread kept a copy of, is not a transaction any more."""
    section = _current.get()
    return None if section is None or section.closed else section


@contextlib.contextmanager
def active(txn: Txn | None) -> Iterator[None]:
    token = _current.set(txn)
    try:
        yield
    finally:
        _current.reset(token)


def _within(rel: str, folder: str) -> bool:
    return rel == folder or rel.startswith(folder + "/")


def _rebased(rel: str, was: str, to: str) -> str:
    """The path `rel` once the folder `was` is `to`."""
    return to + rel[len(was) :] if _within(rel, was) else rel


def digest(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()[:32]


def _torn(data: bytes) -> bool:
    """What a crash leaves of a file that was never flushed: nothing, or zeros."""
    return not data.strip(b"\x00")


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return None
    except PermissionError:
        if path.is_dir():  # Windows says so for a folder
            return None
        raise


HIDDEN_FOLDERS = frozenset({".llmw2", ".archive"})  # the hidden folders the library writes in, at the top of a bundle
HIDDEN_FILES = frozenset({".closed", ".filed"})  # the hidden files it marks a folder with


def _written_by_us(parts: Sequence[str]) -> bool:
    """Whether the library itself writes, through a transaction, a path made of `parts`: a part that starts with a dot is one of its own
    hidden names (`.git` of the repository a wiki may be in, or one of its hooks, is not), and on Windows no part ends with a dot or a
    space, which that system takes off, so that `.git.` is `.git`."""
    last = len(parts) - 1
    for i, part in enumerate(parts):
        if _WINDOWS and part != part.rstrip(". "):
            return False
        if part.startswith(".") and not ((part in HIDDEN_FOLDERS and i == 0) or (part in HIDDEN_FILES and i == last)):
            return False
    return True


def valid_rel(rel: object) -> bool:
    """Whether `rel` is a path of the bundle as `Txn.rel` writes it and the library writes it: relative, posix, no empty, "." or ".."
    part, no NUL, no hidden name but its own (`_written_by_us`); on Windows no colon (a drive, a stream) and no backslash (a separator
    there, a character of a name elsewhere)."""
    if not isinstance(rel, str) or not rel or "\0" in rel or (_WINDOWS and (":" in rel or "\\" in rel)):
        return False
    parts = rel.split("/")
    return all(part not in ("", ".", "..") for part in parts) and _written_by_us(parts)


def valid_trash_name(name: object) -> bool:
    """Whether `name` is a bare file name, as the trash gives its files: no separator of any kind, no "..", no NUL, no colon on Windows."""
    if not isinstance(name, str) or not name or ".." in name or "\0" in name or (_WINDOWS and ":" in name):
        return False
    return not any(c in name for c in ("/", "\\", os.sep, os.altsep or "/"))


def _place(root: Path, rel: str) -> tuple[str, ...] | None:
    """The parts of the place of `root / rel` below the place of `root`, through the links of the folders above it and its own (and what
    the system makes of a name: a short name, a letter case); None if it is not inside."""
    try:
        return Path(os.path.realpath(root / rel)).relative_to(Path(os.path.realpath(root))).parts
    except (OSError, ValueError):
        return None


def _plain(root: Path, rel: str) -> bool:
    """Whether `rel` is now where its name says, among the notes: no link or junction on the way, nor is it one, and not in a folder the
    library keeps for itself. A folder moved whole goes back only from such a place to another, and so does each folder in it when its
    files go one by one."""
    parts, place = rel.split("/"), _place(root, rel)
    if place is None or [*map(os.path.normcase, place)] != [*map(os.path.normcase, parts)] or parts[0].startswith("."):
        return False
    try:  # asked of the disk: macOS has one folder for `RAW` and `raw`, and `normcase` does not know
        return not os.path.samefile(root / parts[0], root / RAW)
    except OSError:  # one of the two is not there
        return os.path.lexists(root / RAW) or parts[0].casefold() != RAW


def leads_outside(root: Path, rel: str) -> bool:
    """Whether the place of `root / rel`, through the links of the folders above it and its own, is not inside the bundle."""
    return _place(root, rel) is None


def _strays(root: Path, name: str) -> bool:
    """`leads_outside` for a file or a folder of the journal (`UNDO_FILE`, `TRASH_DIR`…), from `.llmw2` itself: a person may keep that
    folder on another disk through a link, but nothing in it is a link out of it."""
    own, _, rest = name.partition("/")
    return leads_outside(root / own, rest)


class _Vetter:
    """What `recover` and `conflicts` accept of a log or a file that a bundle somebody else made can hold: a path of the bundle that
    stays in it, a trash name that is a file name and a trash folder that stays in it. Each is decided once, and a refusal is said once.
    `elsewhere`: the paths refused only because a link of the wiki leads them out of it, as a folder a person keeps on another disk, and the
    moves refused."""

    def __init__(self, root: Path, *, own: bool = False) -> None:
        self.root = root
        self.own = own  # the log was written by this process: what it wrote through a link is put back through it
        self.elsewhere: list[str] = []
        self._seen: dict[tuple[str, str], bool] = {}

    def _decide(self, kind: str, value: object, ok: Callable[[], bool], what: str) -> bool:
        key = (kind, repr(value))
        if key not in self._seen:
            self._seen[key] = good = ok()
            if not good:
                log.warning("the undo log names %s %r, which is not used: %s", kind, value, what)
        return self._seen[key]

    def forget(self) -> None:
        """A folder moved: what its paths lead to is to be decided again."""
        self._seen.clear()

    def path(self, rel: object) -> bool:
        return self._decide(
            "a path", rel, lambda: valid_rel(rel) and self._ours(str(rel)), "it is not a place inside the wiki that the library writes"
        )

    def move(self, was: Any, to: Any) -> bool:
        """Whether a folder moved whole may go back from `to` to `was`. Asked again when it does: another may have gone back meanwhile."""
        good = valid_rel(was) and valid_rel(to) and not (_within(was, to) or _within(to, was))
        if good and (self.own or (_plain(self.root, was) and _plain(self.root, to))):
            return True
        self.elsewhere.append(f"{was!r}, moved to {to!r}")
        return False

    def _ours(self, rel: str) -> bool:
        """Whether the place of `rel` after its links is inside the wiki and one the library writes (a link to `.git` is not). `.llmw2/`
        and `raw/` may themselves be links to another disk: what is in the first, and a raw copy in the second, is the wiki's."""
        top, _, rest = rel.partition("/")
        if (place := _place(self.root, rel)) is not None:
            return _written_by_us(place)
        if self.own:
            return True
        if rest and (top == ".llmw2" or (top == RAW and links.RAW_NAME.fullmatch(rest))):
            below = _place(self.root / top, rest)
            return below is not None and _written_by_us((top, *below))  # a link there may lead to a `.git` beside it
        self.elsewhere.append(rel)
        return False

    def trash(self, name: object) -> bool:
        return self._decide(
            "a trash file",
            name,
            lambda: valid_trash_name(name) and not _strays(self.root, f"{TRASH_DIR}/{name}"),  # the file too: it may be a link out
            "it is not in the wiki's trash",
        )


def _fsync_fd(fd: int, *, full: bool = False) -> None:
    """`fsync`; with `full`, on macOS first `F_FULLFSYNC` (there `fsync` hands the data to the drive, which may hold it in its cache)."""
    if full and sys.platform == "darwin":
        try:
            import fcntl

            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)  # type: ignore[attr-defined]
            return
        except (ImportError, AttributeError, OSError):
            pass  # a file system that does not know it: plain fsync
    os.fsync(fd)


def _fsync_path(path: Path, *, directory: bool = False, full: bool = False) -> None:
    """Flush a file (a handle open for writing, as Windows asks) or, on POSIX, a folder; a path that is gone is skipped."""
    if directory and sys.platform == "win32":
        return  # no way to flush a folder from Python: NTFS records its metadata itself
    flags = os.O_RDONLY if directory else os.O_RDWR
    try:
        fd = os.open(path, flags | _BINARY)
    except PermissionError:
        if directory:
            return
        fd = os.open(path, os.O_RDONLY | _BINARY)
    except (FileNotFoundError, NotADirectoryError):
        return
    try:
        _fsync_fd(fd, full=full)
    except OSError:
        if not directory:
            raise
    finally:
        os.close(fd)


def _write_plain(path: Path, data: bytes) -> None:
    """Replace a file as `write_atomic` does, then flush it (the restore is not itself undone)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(data)
        for attempt in range(REPLACE_ATTEMPTS):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(0.01 * 2**attempt)
    finally:
        tmp.unlink(missing_ok=True)
    _fsync_path(path)


def _encode(record: dict[str, Any]) -> bytes:
    body = json.dumps({"v": VERSION, **record}, separators=(",", ":"), ensure_ascii=True)
    return f"{zlib.crc32(body.encode('ascii')):08x} {body}\n".encode("ascii")


def read_records(path: Path) -> list[dict[str, Any]]:
    """The records of an undo log that are whole: a torn last line (the crash came while it was written) ends the list; its
    change was never made, because a record is durable before the change it describes."""
    data = _read(path) or b""
    if data[:8] == journal.MAGIC:
        return _read_segment(data)
    records: list[dict[str, Any]] = []
    for line in data.split(b"\n"):
        if not line:
            continue
        crc, _, body = line.partition(b" ")
        try:
            if not body or int(crc, 16) != zlib.crc32(body):
                break
        except ValueError:
            break
        try:
            record = json.loads(body)
        except ValueError:
            record = UNKNOWN
        if not _says(record):
            break
        records.append(record)
    return records


def _says(record: Any) -> bool:
    """Whether a record whose checksum is right says something: its kind, or a version that is not this one. If not, the log is damaged, and
    ends there."""
    return isinstance(record, dict) and (isinstance(record.get("t"), str) or record.get("v", VERSION) != VERSION)


def _read_segment(data: bytes) -> list[dict[str, Any]]:
    """The records of a log in the journal's segment format: the chain of this section's salt, to the first record not valid."""
    header = journal.parse_header(data)
    records: list[dict[str, Any]] = []
    if header is None:
        return records
    if header.version > journal.VERSION:
        return [UNKNOWN]
    off, seq = journal.HEADER_SIZE, 1
    while True:
        parsed = journal._parse_at(data, off, header.salt)
        if parsed is None or parsed[0][2] != seq:
            return records
        decoded = journal._decode_body(parsed[1]) if parsed[0][4] == journal.T_UNDO else None
        record = decoded[0] if decoded is not None else UNKNOWN
        if not _says(record):
            return records
        records.append(record)
        off, seq = off + journal._align(journal.HEAD_SIZE + parsed[0][0]), seq + 1


class _SegmentLog:
    """The undo log as a preallocated segment: a new salt for each section in the header, a record is one write and `fdatasync`."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.fd: int | None = None
        self.salt = secrets.randbits(64)
        self.off = 0  # 0: the header is not written yet (it goes with the first record, in one write)
        self.seq = 1
        self.size = 0

    def open(self) -> None:
        fresh = not self.path.exists()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | _BINARY)
        self.size = os.fstat(self.fd).st_size
        if self.size < UNDO_SIZE:
            self._zeros(UNDO_SIZE - self.size)
            if fresh:
                _fsync_path(self.path.parent, directory=True)

    def _zeros(self, count: int) -> None:
        """Extend the file with zeros that are written (and flushed with its size), not a hole."""
        assert self.fd is not None
        at = self.size
        while count > 0:
            n = min(journal.ZERO_CHUNK, count)
            journal._pwrite(self.fd, bytes(n), at)
            at, count = at + n, count - n
        os.fsync(self.fd)
        self.size = at

    def put(self, record: dict[str, Any], *, flush: bool = True) -> None:
        assert self.fd is not None
        body = journal.encode_body({"v": VERSION, **record})
        data = journal.pack_record(self.salt, self.seq, 0, journal.T_UNDO, 0, body)
        at = self.off
        if at == 0:
            data = journal.Header(journal.VERSION, 1, self.salt, "undo").pack() + data
        if at + len(data) > self.size:
            self._zeros(max(UNDO_SIZE, len(data)))
        journal._pwrite(self.fd, data, at)
        if flush:
            journal._FLUSH(self.fd)
        self.off = (at or 0) + len(data)
        self.seq += 1

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


class Txn:
    """The undo log of one section of the bundle's lock. Thread-safe: any thread of the section may write."""

    def __init__(self, root: Path, *, id: str | None = None) -> None:
        self.root = Path(os.path.abspath(root))
        self.id = id
        self.undo = self.root / UNDO_FILE
        self._fd: int | None = None
        self._seg: _SegmentLog | None = None
        self._trash = 0  # images kept in the trash by this section
        self._trash_dir: Path | None = None
        self._guard = threading.RLock()
        self._state: dict[str, str] = {}  # rel -> the kind of its first record
        self._lens: dict[str, int] = {}  # rel -> the length a path had before this section appended to it (kinds `dlen`, `len`)
        self._images: dict[str, tuple[str, str]] = {}  # rel -> (trash file, hash) of a declared image not written yet (kind `dcopy`)
        self._gone: set[str] = set()  # the paths declared as files to delete
        self._patches: dict[str, list[tuple[int, bytes, bytes]]] = {}  # rel -> (offset, was, is) of what this section overwrote in place
        self._written: dict[str, bytes | None] = {}  # rel -> what it holds now, for a file this section wrote whole
        self._flush: dict[str, Path] = {}  # files to flush at commit
        self._folders: dict[str, Path] = {}  # folders whose entries changed: flushed at commit (POSIX)
        self.moves: list[tuple[str, str]] = []  # folders moved whole: (before, after)
        self.committed = False
        self.closed = False  # the section is over (committed and emptied, or rolled back)
        self.result: dict[str, Any] | None = None  # kept in the commit record, with `id`: see `set_result`
        self.told = False  # the `after_commit` hook ran: the `F` record is durable (`finish` marks the log only then)

    # -- the records ------------------------------------------------------------------------------------------

    def touched(self) -> list[str]:
        """The paths inside the bundle (posix) this section wrote, created, cut or deleted."""
        with self._guard:
            return list(self._state)

    def rel(self, path: str | os.PathLike[str]) -> str | None:
        """The path inside the bundle (posix), or None for a path outside it, which a transaction does not cover."""
        full = os.path.abspath(path)
        try:
            inside = os.path.relpath(full, self.root)
        except ValueError:  # another drive
            return None
        if inside == "." or inside.startswith(".."):
            return None
        return inside.replace(os.sep, "/")

    def _open(self) -> int | None:
        if self._fd is None and self._seg is None:
            ensure_journal_dir(self.root)
            if PREALLOCATED:
                self._seg = _SegmentLog(self.undo)
                self._seg.open()
                return None
            fresh = not self.undo.exists()
            self.undo.parent.mkdir(parents=True, exist_ok=True)
            self._fd = os.open(self.undo, os.O_RDWR | os.O_CREAT | _BINARY)
            if os.read(self._fd, len(journal.MAGIC)) == journal.MAGIC:
                # a segment left by a system that preallocates (a wiki moved from POSIX): it holds nothing owed (a section starts on a
                # recovered log), and lines written after it would be read as the segment and never undone, so it goes first
                os.ftruncate(self._fd, 0)
                os.fsync(self._fd)
            os.lseek(self._fd, 0, os.SEEK_END)
            if fresh:
                _fsync_path(self.undo.parent, directory=True)
        return self._fd

    @property
    def opened(self) -> bool:
        return self._fd is not None or self._seg is not None

    def _put(self, record: dict[str, Any], *, flush: bool = True) -> None:
        """Append a record and make it durable: the caller changes the bundle only after this returns. Without `flush`, written and
        not flushed: it outlives the process, not a loss of power (a `post` record of a declared image, see `_declared`)."""
        if self.moves:
            self._check_names(record)
        fd = self._open()
        if self._seg is not None:
            self._seg.put(record, flush=flush)
            return
        assert fd is not None
        view = memoryview(_encode(record))
        while view:
            view = view[os.write(fd, view) :]
        if flush:
            os.fsync(fd)

    def _stash(self, path: Path, image: bytes | None = None, *, flush: bool = True) -> str:
        """Keep the image `path` has now, as a file in the trash that is not a copy of it where the file system allows: a hard
        link (the file is replaced, so its old content lives on under the link's name). Durable before the record that names it."""
        trash = self.root / TRASH_DIR
        made = not trash.exists()
        trash.mkdir(parents=True, exist_ok=True)
        name = f"{self.salt_name}-{self._trash:05d}" + (".p" if image is not None else "")  # a written copy is erased, a link only deleted
        self._trash += 1
        target = trash / name
        if image is not None:  # an image that is not the file as it is now (a path appended to, then rewritten): a copy of it
            target.write_bytes(image)
            _fsync_path(target)
        else:
            try:
                os.link(path, target)
            except OSError:  # no hard links here (or the file is on another volume): a copy, flushed
                shutil.copyfile(path, target)
                _fsync_path(target)
        if made:
            _fsync_path(trash.parent, directory=True)
        self._trash_dir = trash
        if flush:
            _fsync_path(trash, directory=True)  # the name must be there after a crash for the record to be of use
        return name

    @property
    def salt_name(self) -> str:
        return f"{os.getpid():x}"

    def declare(
        self,
        *,
        new: Sequence[str | os.PathLike[str]] = (),
        extend: Sequence[str | os.PathLike[str]] = (),
        images: Sequence[str | os.PathLike[str]] = (),
        gone: bool = False,
    ) -> None:
        """One record for the paths this section is about to make (`new`), append to (`extend`), or rewrite or delete (`images`: their
        image goes to the trash first, all of them, and the trash is flushed once): what a path of each kind needs to be undone is known
        before the first write, so the section pays one flush for them all. A path that is not made after all, or that is rewritten
        instead of appended to, costs nothing here (a rewrite gets its own `copy` record then); an image of a path left as it is costs
        a hard link, and its undo finds the path as it was. `gone`: the `images` are of files to delete, as notes moved."""
        with self._guard:
            for rel in [self.rel(path) for path in images] if gone else ():
                if rel in self._state and rel not in self._gone:  # written in this section already: it has its record
                    self._put({"t": "post", "p": rel, "post": None}, flush=False)
                    self._gone.add(rel)
            fresh_new: list[str] = []
            lengths: dict[str, int] = {}
            copies: dict[str, list[str | None]] = {}
            for path in images:
                rel = self.rel(path)
                if rel is None or rel in self._state or rel in copies:
                    continue
                now = _read(Path(path))
                if now is None:
                    continue
                copies[rel] = [self._stash(Path(path), flush=False), digest(now)]
            if copies:
                assert self._trash_dir is not None
                _fsync_path(self._trash_dir, directory=True)  # the names are there after a crash, before the record that names them
            for path in new:
                rel = self.rel(path)
                if rel is None or rel in self._state or Path(path).exists():
                    continue
                fresh_new.append(rel)
            for path in extend:
                rel = self.rel(path)
                if rel is None or rel in self._state:
                    continue
                try:
                    lengths[rel] = os.stat(path).st_size
                except FileNotFoundError:
                    fresh_new.append(rel)
            if not fresh_new and not lengths and not copies:
                return
            record: dict[str, Any] = {"t": "decl"}
            if fresh_new:
                record["new"] = fresh_new
            if lengths:
                record["len"] = lengths
            if copies:
                record["copy"] = copies
                if gone:
                    record["gone"] = True
                    self._gone.update(copies)
            self._put(record)
            for rel, (name, pre) in copies.items():
                self._state[rel] = "dcopy"
                self._images[rel] = (str(name), str(pre))
            for rel in fresh_new:
                self._state[rel] = "dnew"
                self._flush[rel] = self.root / rel
                self._folders[str((self.root / rel).parent)] = (self.root / rel).parent
            for rel, size in lengths.items():
                self._state[rel] = "dlen"
                self._lens[rel] = size
                self._flush[rel] = self.root / rel

    def _folder_of(self, path: Path) -> None:
        self._folders[str(path.parent)] = path.parent

    def _declared(self, rel: str, full: Path, post: Callable[[bytes | None], str | None], *, in_place: bool) -> bool:
        """The first write of a path whose image a declaration holds (`post`: the hash it goes to, from what it holds now). If it still
        holds the declared image: a `post` record, not flushed (it outlives a killed process; after a loss of power without it the undo
        finds content it does not know and leaves it, as a conflict, never a loss), and, before a write in place, the hard link that is
        the image is replaced by a copy of it, flushed (the write would change the image too); True, and the path goes on as `copy`.
        If it changed since the declaration (a hand edit): False, and the write takes the record it would have had without the
        declaration, which the undo follows instead."""
        name, pre = self._images.pop(rel)
        now = _read(full)
        if now is not None and digest(now) != pre:
            del self._state[rel]
            return False
        if in_place and now is not None:
            target = self.root / TRASH_DIR / name
            tmp = target.with_name(f"{name}.tmp")
            shutil.copyfile(full, tmp)
            _fsync_path(tmp)
            os.replace(tmp, target)
            _fsync_path(target.parent, directory=True)
        if (after := post(now)) is not None or rel not in self._gone:  # said already
            self._put({"t": "post", "p": rel, "post": after}, flush=False)
        self._state[rel] = "copy"
        return True

    def before_write(self, path: str | os.PathLike[str], data: bytes) -> None:
        """A file is about to be replaced (or made) with `data`."""
        self._before(path, digest(data))

    def before_remove(self, path: str | os.PathLike[str]) -> None:
        """A file is about to be deleted."""
        self._before(path, None)

    def _before(self, path: str | os.PathLike[str], post: str | None) -> None:
        rel = self.rel(path)
        if rel is None:
            return
        full = Path(path)
        with self._guard:
            kind = self._state.get(rel)
            declared = kind == "dcopy" and self._declared(rel, full, lambda _: post, in_place=False)
            if kind == "dcopy" and not declared:
                kind = None
            if declared:
                pass
            elif kind in ("dlen", "len"):
                # appended to (declared or not) and rewritten or deleted instead: the image to put back is the first `size` bytes,
                # not the file as it is now (which holds the appended text); the state it has now is one the undo may meet
                now = _read(full)
                if now is not None:
                    size = self._lens[rel]
                    image = self._original(rel, now)[:size]  # bytes overwritten in place in this section are as they were
                    changed = len(now) != size or rel in self._patches
                    if changed:
                        self._put({"t": "post", "p": rel, "post": digest(now)})
                    stash = self._stash(full, image if changed else None)
                    self._put({"t": "copy", "p": rel, "trash": stash, "pre": digest(image), "post": post})
                    self._state[rel] = "copy"
                    self._patches.pop(rel, None)
                else:
                    self._put({"t": "post", "p": rel, "post": post})
            elif kind == "patch":
                # overwritten in place, then rewritten or deleted: the image to put back is the file as it was before the overwriting
                now = _read(full)
                if now is not None:
                    image = self._original(rel, now)
                    self._put({"t": "post", "p": rel, "post": digest(now)})
                    stash = self._stash(full, image)
                    self._put({"t": "copy", "p": rel, "trash": stash, "pre": digest(image), "post": post})
                    self._state[rel] = "copy"
                    self._patches.pop(rel, None)
                else:
                    self._put({"t": "post", "p": rel, "post": post})
            elif kind is None:
                now = _read(full)
                if now is None:
                    if post is None:
                        return  # nothing to delete
                    self._put({"t": "new", "p": rel, "post": post})
                    self._state[rel] = "new"
                else:
                    self._put({"t": "copy", "p": rel, "trash": self._stash(full), "pre": digest(now), "post": post})
                    self._state[rel] = "copy"
            elif kind == "dnew":
                if post is None:  # a path declared new and deleted again: no record needed, the declaration says it did not exist
                    self._flush.pop(rel, None)
                    self._folder_of(full)
                    return
            else:
                self._put({"t": "post", "p": rel, "post": post})
            if post is None:
                self._flush.pop(rel, None)
            else:
                self._flush[rel] = full
            self._folder_of(full)

    def _original(self, rel: str, data: bytes) -> bytes:
        """`data`, a file this section overwrote in place, as it was before the overwriting."""
        buf = bytearray(data)
        for off, was, _ in reversed(self._patches.get(rel, [])):
            if off + len(was) <= len(buf):
                buf[off : off + len(was)] = was
        return bytes(buf)

    def before_patch(self, path: str | os.PathLike[str], edits: Sequence[tuple[int, bytes, bytes]]) -> None:
        """Bytes of a file are about to be overwritten in place: `edits` are (offset, the bytes there now, the bytes of the same length
        that go there). What undoing needs is the bytes of the segments, kept in a file of the trash that is made durable first and
        erased when the section ends; the file itself, however long, is neither copied nor linked."""
        rel = self.rel(path)
        if rel is None or not edits:
            return
        full = Path(path)
        with self._guard:
            kind = self._state.get(rel)

            def patched(data: bytes | None) -> str | None:
                whole = bytearray(data or b"")
                for off, _, new in edits:
                    whole[off : off + len(new)] = new
                return digest(bytes(whole))

            if kind == "dcopy":
                if self._declared(rel, full, patched, in_place=True):
                    self._flush[rel] = full
                    return
                kind = None
            if kind in ("new", "copy", "dnew"):  # made or rewritten whole in this section: it is undone as a whole
                if kind != "dnew":
                    whole = bytearray(_read(full) or b"")
                    for off, _, new in edits:
                        whole[off : off + len(new)] = new
                    self._put({"t": "post", "p": rel, "post": digest(bytes(whole))})
                self._flush[rel] = full
                return
            was = b"".join(w for _, w, _ in edits)
            now = b"".join(n for _, _, n in edits)
            stash = self._stash(full, was + now)
            self._put(
                {"t": "patch", "p": rel, "segs": [[o, len(w)] for o, w, _ in edits], "h0": digest(was), "h1": digest(now), "trash": stash}
            )
            if kind is None:
                self._state[rel] = "patch"
            self._patches.setdefault(rel, []).extend(edits)
            self._flush[rel] = full

    def before_append(self, path: str | os.PathLike[str], add: bytes) -> None:
        """`add` is about to be appended to a file (made if it is not there)."""
        rel = self.rel(path)
        if rel is None:
            return
        full = Path(path)
        with self._guard:
            kind = self._state.get(rel)
            declared = kind == "dcopy" and self._declared(rel, full, lambda now: digest((now or b"") + add), in_place=True)
            if kind == "dcopy" and not declared:
                kind = None
            if declared:
                pass
            elif kind in ("new", "copy"):  # written whole in this section: the state it goes to is the whole file plus `add`
                self._put({"t": "post", "p": rel, "post": digest((_read(full) or b"") + add)})
            elif kind == "len":
                self._put({"t": "app", "p": rel, "addn": len(add), "addh": digest(add)})
            elif kind in ("dnew", "dlen"):
                pass  # the declaration has what undoing needs
            else:
                try:
                    size = full.stat().st_size
                except FileNotFoundError:
                    self._put({"t": "new", "p": rel, "post": digest(add)})
                    self._state[rel] = "new"
                else:
                    self._put({"t": "len", "p": rel, "n": size, "adds": [[len(add), digest(add)]]})
                    self._state[rel] = "len"
                    self._lens[rel] = size
            self._flush[rel] = full
            self._folder_of(full)

    def before_mkdir(self, path: str | os.PathLike[str]) -> None:
        """A folder, and the folders above it that are not there, are about to be made."""
        missing: list[Path] = []
        here = Path(os.path.abspath(path))
        while not here.exists() and self.rel(here) is not None:
            missing.append(here)
            here = here.parent
        with self._guard:
            for folder in reversed(missing):
                rel = self.rel(folder)
                assert rel is not None
                self._put({"t": "dir", "p": rel})
                self._state.setdefault(rel, "dir")
                self._folder_of(folder)

    def before_rmdir(self, path: str | os.PathLike[str]) -> None:
        rel = self.rel(path)
        if rel is None:
            return
        with self._guard:
            self._put({"t": "rmdir", "p": rel})
            self._state.setdefault(rel, "rmdir")
            self._folder_of(Path(path))

    def before_move(self, src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        """A folder is about to be moved whole, to a place in the wiki where nothing is: one record, whatever it holds."""
        was, to = self.rel(src), self.rel(dst)
        with self._guard:
            used = any(_within(rel, to or "") for rel in self._state) or any(_within(rel, was or "") for rel in self._images)
            if was is None or to is None or used or os.path.lexists(dst):
                raise TxnUnsupported(f"a transaction cannot move {src} to {dst}: a place not in the wiki, or used already, or declared")
            self._put({"t": "mv", "p": was, "to": to})
            self.moves.append((was, to))
            # what the section wrote in it is flushed where it is now
            self._flush = {(now := _rebased(rel, was, to)): self.root / now for rel in self._flush}
            folders = [self.root / _rebased(self.rel(folder) or "", was, to) for folder in self._folders.values()]
            self._folders = {str(folder): folder for folder in folders}
            self._folder_of(Path(src))
            self._folder_of(Path(dst))

    def _check_names(self, record: dict[str, Any]) -> None:
        """TxnUnsupported for a record that names a path where a folder moved in this section was: the name would mean two things."""
        names = [record[k] for k in ("p", "to") if k in record]
        if record["t"] == "decl":
            names = [name for k in ("new", "len", "copy") for name in record.get(k, ())]
        for name in names:
            if any(_within(name, was) for was, _ in self.moves):
                raise TxnUnsupported(f"a transaction cannot write {name}: it moved the folder that was there")

    # -- the end of the section ---------------------------------------------------------------------------------

    def set_result(self, result: dict[str, Any]) -> None:
        """What the section did, for the journal: it goes into the commit record, next to `id`, so that a process that dies after the
        commit and before it has told the journal (the `F` record) leaves what the next process needs to tell it (`recover`). It adds
        bytes to a record that is written anyway, not a flush."""
        self.result = result

    def commit(self) -> None:
        """Make every change durable, then record that it is: from here on the section is done, whatever happens."""
        with self._guard:
            if not self.opened:
                self.committed = True  # nothing was written
                return
            for full in list(self._flush.values()):
                _fsync_path(full)
            for folder in self._folders.values():
                _fsync_path(folder, directory=True)
            record: dict[str, Any] = {"t": "commit"}
            if self.id:
                record["id"] = self.id
                if self.result is not None:
                    record["r"] = self.result
            self._put(record)
            self.committed = True

    def abandon(self) -> None:
        """Close the section and leave the log as it is, commit record included: the next `recover` finds it and does what is owed."""
        with self._guard:
            self.closed = True
            seg, self._seg = self._seg, None
            fd, self._fd = self._fd, None
            if seg is not None:
                seg.close()
            if fd is not None:
                os.close(fd)

    def finish(self) -> None:
        """Empty the log (not flushed: a log that still says `commit` after a crash is only emptied again)."""
        with self._guard:
            self.closed = True
            seg, self._seg = self._seg, None
            fd, self._fd = self._fd, None
            if seg is not None:
                if self.id and self.result is not None and self.told:
                    # the entry's `F` record is durable (the hook ran): not flushed, because a mark that is lost only makes the next
                    # recovery write the `F` record once more, and a section's commit carries no flush for it
                    with contextlib.suppress(OSError):
                        seg.put({"t": "filed"}, flush=False)
                seg.close()  # a preallocated log is never emptied: the next section writes a new salt
            if fd is not None:
                try:
                    os.ftruncate(fd, 0)
                finally:
                    os.close(fd)
            self._empty_trash()

    def _empty_trash(self) -> None:
        if self._trash_dir is not None:
            for entry in os.scandir(self._trash_dir):
                _discard(entry.path)
            self._trash_dir = None

    def rollback(self) -> Restored:
        """Undo the section after an exception."""
        with self._guard:
            self.closed = True
            seg, self._seg = self._seg, None
            fd, self._fd = self._fd, None
            if seg is not None:
                seg.close()
            if fd is not None:
                os.close(fd)
        done = recover(self.root, own=True)
        self._empty_trash()
        return done


# -- the primitives of the store -------------------------------------------------------------------------------------


def unlink(path: str | os.PathLike[str], *, missing_ok: bool = False) -> None:
    """Delete a file; on Windows, one another program holds open for a moment (with no FILE_SHARE_DELETE: the library's own reads share
    it, `document.open_note`) is tried again, as a replace is."""
    if (t := current()) is not None:
        t.before_remove(path)
    _remove(path, missing_ok=missing_ok)


def _remove(path: str | os.PathLike[str], *, missing_ok: bool = False) -> None:
    """Delete a file, tried again for a moment while another program holds it open (Windows): `unlink`, and the restore of a section
    that made the file, which otherwise leaves it there (and the entry it was filing is filed again: a second note)."""
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            Path(path).unlink(missing_ok=missing_ok)
            return
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.01 * 2**attempt)


def mkdir(path: str | os.PathLike[str], *, parents: bool = False, exist_ok: bool = False) -> None:
    if (t := current()) is not None:
        t.before_mkdir(path)
    Path(path).mkdir(parents=parents, exist_ok=exist_ok)


def touch(path: str | os.PathLike[str]) -> None:
    """Make an empty file if there is none (a marker); one that is there stays as it is."""
    if (t := current()) is not None and not os.path.exists(path):
        t.before_write(path, b"")
    Path(path).touch()


def append(path: str | os.PathLike[str], text: str) -> None:
    """Append text to a file (made if missing), written in one `os.write` where the file is."""
    data = text.encode("utf-8")
    if (t := current()) is not None:
        t.before_append(path, data)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | _BINARY)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view) :]
    finally:
        os.close(fd)


def patch(path: str | os.PathLike[str], edits: Sequence[tuple[int, bytes, bytes]]) -> None:
    """Overwrite bytes of a file in place: `edits` are (offset, the bytes there now, the bytes that go there, of the same length).
    The file keeps its size and its blocks; what is written is the bytes of the edits, not the file."""
    if any(len(was) != len(new) for _, was, new in edits):
        raise ValueError("an in-place edit keeps the length of what it replaces")
    if (t := current()) is not None:
        t.before_patch(path, edits)
    fd = os.open(path, os.O_WRONLY | _BINARY)
    try:
        for off, _, new in edits:
            journal._pwrite(fd, new, off)
    finally:
        os.close(fd)


def rmtree(path: str | os.PathLike[str], *, ignore_errors: bool = False) -> None:
    """`shutil.rmtree`; inside a transaction every file and folder of the tree is recorded first (for a tree of a few notes)."""
    if (t := current()) is None or t.rel(path) is None:
        shutil.rmtree(path, ignore_errors=ignore_errors)
        return
    top = Path(path)
    if not top.is_dir():
        if not ignore_errors:
            raise FileNotFoundError(str(path))
        return
    for folder, _, files in os.walk(top, topdown=False):
        for name in files:
            t.before_remove(Path(folder) / name)
            (Path(folder) / name).unlink()
        t.before_rmdir(folder)
        os.rmdir(folder)


def replace_dir(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
    """Move a folder whole, to a place where nothing is."""
    if (t := current()) is not None and (t.rel(src) is not None or t.rel(dst) is not None):
        t.before_move(src, dst)
    _rename(src, dst)


def _rename(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
    """`os.replace`, tried again for a moment while another program holds the file (for a folder, any file in it) open (Windows)."""
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.01 * 2**attempt)


# -- recovery ---------------------------------------------------------------------------------------------------------


def ensure_journal_dir(root: Path) -> None:
    """The folder of the transient files, with the `.gitignore` that keeps them out of git."""
    ignore = root / GITIGNORE_FILE
    if ignore.exists():
        return
    ignore.parent.mkdir(parents=True, exist_ok=True)
    tmp = ignore.with_name(f".gitignore.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(GITIGNORE_TEXT, encoding="utf-8", newline="\n")
    os.replace(tmp, ignore)


REBUILD_FILE = f"{JOURNAL_DIR}/rebuild"


def read_rebuild(root: Path) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """What an interrupted rebuild's mark keeps: the external documents' content hashes and origin keys, and the origin keys of the files
    of a folder that the wiki held and it was to file again; empty when none or plain."""
    data = _read(Path(root) / REBUILD_FILE)
    try:
        parsed = json.loads(data.decode("utf-8")) if data else None
    except (UnicodeDecodeError, ValueError):
        parsed = None
    kept = parsed if isinstance(parsed, dict) else {}
    hashes, keys, held = (
        frozenset(x for x in (kept.get(name) or ()) if isinstance(x, str)) for name in ("external_hashes", "external_keys", "held")
    )
    return hashes, keys, held


def mark_rebuild(
    root: Path,
    *,
    external_hashes: Iterable[str] = (),
    external_keys: Iterable[str] = (),
    held: Iterable[str] | None = None,
) -> tuple[frozenset[str], frozenset[str]]:
    """A rebuild is starting without an undo log for each document: this mark, durable, says so, and is taken away when it is over.
    A process that dies in between leaves it, and `check` says the rebuild was interrupted and is to be run again.

    Also keeps the content hashes and origin keys of the external documents the wiki had before anything was deleted, united with
    any left by an earlier interrupted rebuild, written via a flushed temporary file and `os.replace` so a crash never loses the
    old content; and `held`, the origin keys of the files of a folder it had and is to file again (None: those of the mark there is).
    Returns the united `(hashes, keys)`."""
    root = Path(root)
    ensure_journal_dir(root)
    prev_hashes, prev_keys, prev_held = read_rebuild(root)
    hashes = prev_hashes | frozenset(external_hashes)
    keys = prev_keys | frozenset(external_keys)
    path = root / REBUILD_FILE
    payload = {
        "note": "a rebuild was running: a wiki found with this file is half built; run the rebuild again",
        "external_hashes": sorted(hashes),
        "external_keys": sorted(keys),
        "held": sorted(prev_held if held is None else held),
    }
    data = (json.dumps(payload, ensure_ascii=True) + "\n").encode("ascii")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(REPLACE_ATTEMPTS):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(0.01 * 2**attempt)
    finally:
        tmp.unlink(missing_ok=True)
    _fsync_path(path.parent, directory=True)
    return hashes, keys


def sync_tree(root: Path) -> None:
    """Make everything under the bundle durable: what a rebuild wrote has no undo log, so no commit flushed it. On Linux `os.sync()`
    (it waits for the write to end: everything the system holds, more than the bundle, and the simplest way to be sure). Elsewhere
    every file of the bundle is flushed, one by one: on macOS `os.sync()` does not wait, so each file gets `F_FULLFSYNC` there;
    on Windows `fsync` of a handle open for writing (`FlushFileBuffers`)."""
    root = Path(root)
    if sys.platform.startswith("linux") and hasattr(os, "sync"):
        os.sync()
        return
    last: Path | None = None
    for folder, _, files in os.walk(root):
        for name in files:
            with contextlib.suppress(OSError):
                _fsync_path(Path(folder) / name)
                last = Path(folder) / name
        _fsync_path(Path(folder), directory=True)
    if last is not None:  # on macOS one F_FULLFSYNC, the last, is what makes everything before it reach the drive
        with contextlib.suppress(OSError):
            _fsync_path(last, full=True)


def clear_rebuild(root: Path) -> None:
    path = Path(root) / REBUILD_FILE
    with contextlib.suppress(OSError):
        path.unlink()
        _fsync_path(path.parent, directory=True)


def rebuild_interrupted(root: Path) -> bool:
    return (Path(root) / REBUILD_FILE).exists()


def _owes_filed(records: list[dict[str, Any]]) -> bool:
    """A section that committed for an entry of the journal, with what it did, and that never marked the `F` record as written."""
    commit = next((r for r in records if r.get("t") == "commit"), None)
    return bool(commit and commit.get("id") and isinstance(commit.get("r"), dict) and not any(r.get("t") == "filed" for r in records))


def pending(root: Path) -> bool:
    """Whether an undo log with something in it is there: the section of a process that is gone, if the lock is free.

    A log in the line format is pending when it is not empty. A segment is always full of zeros: it is pending when its chain has
    records and none is a `commit` (a section that committed is done, and only waits for its salt to be replaced). The answer for
    a segment is remembered by the inode of the file and the salt of its header, so that most calls cost a read of 64 bytes."""
    path = Path(root) / UNDO_FILE
    try:
        with open(path, "rb") as f:
            head = f.read(journal.HEADER_SIZE)
            inode = os.fstat(f.fileno()).st_ino
    except OSError:
        return False
    if not head:
        return False
    header = journal.parse_header(head) if head[:8] == journal.MAGIC else None
    # the identity of a segment log is its inode and the salt its header holds, which a section replaces with a random one: a size or
    # a time stamp would not tell two sections apart on a file system whose clock is coarse (the file is preallocated, its size never
    # changes); the inode tells a file put back from a backup, whose salt may be one this process saw close, from the one it saw
    key = (str(path), inode, header.salt) if header is not None else None
    if key is not None and _clean.get(str(path)) == key:
        return False
    data = _read(path) or b""
    if data[:8] != journal.MAGIC:
        return True
    records = _read_segment(data)
    if not _newer(records) and (not records or any(r.get("t") == "commit" for r in records)):
        if _owes_filed(records):
            return True  # committed, and the `F` record of its entry was not written: somebody has to
        if key is not None:
            _clean[str(path)] = key
        return False
    return True


_clean: dict[str, tuple[Any, ...]] = {}  # a segment log known to hold nothing to undo, by the identity it had then


@dataclass
class _Path:
    kind: str
    first: int  # index of the first record of the path: where in the order it is undone
    trash: str | None = None
    pre: str | None = None
    posts: set[str | None] = field(default_factory=set)
    size: int = 0
    adds: list[tuple[int, str | None]] = field(default_factory=list)  # (length, hash) of each piece appended
    declared: bool = False  # from a `decl` record: no hash of what it was going to hold
    patches: list[dict[str, Any]] = field(default_factory=list)  # the `patch` records: bytes overwritten in place
    to: str = ""  # of a folder moved (`mv`): where it went


Moves = Sequence[tuple[str, _Path]]  # folders moved whole: where each was, and its `mv` record


def file_committed(root: Path, done: Restored) -> None:
    """The section that committed filed an entry of the journal and the process died before it said so: write the `F` record it owes
    (the id and the result are in the commit record) and make it durable. Twice is harmless (the entry's state is the same)."""
    if not done.id or done.result is None:
        return
    j = journal.Journal(root)
    try:
        j.append(journal.T_FILED, {"id": done.id, **done.result})
    finally:
        j.close()


def recover(
    root: Path,
    *,
    on_conflict: Callable[[str, str], None] | None = None,
    on_committed: Callable[[Restored], None] | None = None,
    own: bool = False,
) -> Restored:
    """Put the bundle back as an undo log says, then empty the log. The caller holds the bundle's lock.

    With a `commit` record in the log the section was done: the log is emptied and nothing else changes, except that a section that
    filed an entry of the journal (its commit carries the entry's id and what it did) has the `F` record written first, and durable,
    by `on_committed` (`file_committed` by default): the log is emptied only after, and if that fails the log stays for the next
    call. Idempotent: if the process dies again in the middle, the next call starts over and finds what is already back in place.

    A log found on disk may come with a wiki somebody else made, so nothing outside the wiki is touched for it: when it names a file in
    a folder that is a link elsewhere, the log and the trash are kept aside and `check` says where. `own`: the caller wrote the log."""
    root = Path(os.path.abspath(root))
    undo = root / UNDO_FILE
    report = Restored()
    if _strays(root, UNDO_FILE):  # the log is a link to a file elsewhere: nothing of it is read, and it is not emptied
        log.warning("the undo log of %s is a link that leads outside the wiki: it is left alone", root)
        return report
    vet = _Vetter(root, own=own)
    records = read_records(undo)
    if why := _newer(records):
        raise RestoreBlocked(why)
    if not records:
        if pending(root):  # nothing whole in it: a record torn as it was written, whose change was never made
            _truncate(undo)
        _clear_trash(root)
        return report
    if commit := next((r for r in records if r.get("t") == "commit"), None):
        report.committed = True
        report.id = commit.get("id")
        report.result = commit.get("r") if isinstance(commit.get("r"), dict) else None
        if report.id and report.result is not None and not any(r.get("t") == "filed" for r in records):
            (on_committed or (lambda d: file_committed(root, d)))(report)
        _truncate(undo)
        _clear_trash(root)
        return report
    paths: dict[str, _Path] = {}
    moves: list[tuple[str, _Path]] = []
    for i, rec in enumerate(records):
        kind = rec.get("t")
        if kind == "mv":
            if vet.move(rec.get("p"), rec.get("to")):
                moves.append((rec["p"], _Path("mv", i, to=rec["to"])))
            continue
        if kind == "decl":
            new, lengths, copies = (rec.get(k) for k in ("new", "len", "copy"))
            for name in new if isinstance(new, list) else []:
                if vet.path(name):
                    paths.setdefault(name, _Path("new", i, declared=True))
            for name, n in (lengths if isinstance(lengths, dict) else {}).items():
                if vet.path(name):
                    paths.setdefault(name, _Path("len", i, size=int(n), declared=True))
            for name, image in (copies if isinstance(copies, dict) else {}).items():
                if vet.path(name) and isinstance(image, list) and len(image) == 2 and vet.trash(image[0]):
                    posts: set[str | None] = {None} if rec.get("gone") else set()
                    paths.setdefault(name, _Path("copy", i, trash=image[0], pre=image[1], posts=posts, declared=True))
            continue
        rel = rec.get("p")
        if not isinstance(rel, str) or not vet.path(rel) or (kind in ("copy", "patch") and not vet.trash(rec.get("trash"))):
            continue
        one = paths.get(rel)
        if one is not None and one.declared and one.kind == "copy" and kind in ("copy", "len", "patch", "new"):
            # a declared image whose path changed by hand before its first write: the record that write took says how to undo it
            del paths[rel]
            one = None
        if kind == "patch":
            if one is None:
                one = paths[rel] = _Path("patch", i)
            one.patches.append(rec)
            continue
        if kind == "copy" and one is not None and one.kind in ("len", "patch"):
            # appended to or patched, then rewritten: the image undoes it
            one.kind, one.declared, one.adds, one.patches = "copy", False, [], []
            one.trash, one.pre = rec.get("trash"), rec.get("pre")
        elif kind == "len" and one is not None and one.kind == "patch":
            one.kind, one.size = "len", int(rec.get("n", 0))  # patched, then appended to
        elif kind in ("new", "copy", "len", "dir", "rmdir") and one is None:
            one = paths[rel] = _Path(str(kind), i)
            if kind == "copy":
                one.trash, one.pre = rec.get("trash"), rec.get("pre")
            if kind == "len":
                one.size = int(rec.get("n", 0))
        if one is None:
            continue
        if "post" in rec:
            one.posts.add(rec["post"])
        if kind in ("len", "app"):
            for n, h in rec.get("adds") or []:
                one.adds.append((int(n), h))
            if "addn" in rec:
                one.adds.append((int(rec["addn"]), rec.get("addh")))
    conflicts: dict[str, str] = {}
    touched_names = {root / rel for rel in [*paths, *(name for was, one in moves for name in (was, one.to))]}
    for path in touched_names:  # the temporary files of writes the crash cut go first: a folder they are in must be empty to go
        with contextlib.suppress(OSError):
            for tmp in path.parent.glob(f".{path.name}.*.tmp"):
                tmp.unlink(missing_ok=True)
    moved = moves or any(None in one.posts for one in paths.values())  # or a note moved: written in one place, deleted in the other
    undone = min((r["n"] for r in records if r.get("t") == "back" and isinstance(r.get("n"), int)), default=len(records))
    for rel, one in sorted([*paths.items(), *moves], key=lambda kv: -kv[1].first):
        if one.first > undone:  # a recovery before this one did it, and its name may be another file's now
            continue
        images = [t for t in (one.trash, *(p.get("trash") for p in one.patches)) if t is not None]
        if not (vet.move(rel, one.to) if one.kind == "mv" else vet.path(rel) and all(map(vet.trash, images))):
            continue  # asked again after a move: a folder that is back may hold a link
        if one.kind == "mv":
            left = [m for m in reversed(moves) if m[1].first <= one.first]
            conflicts = _undo_move(root, records, left, conflicts, {p.parent for p in touched_names})
            vet.forget()
            report.paths += 1
            continue
        try:
            why = _undo_one(root / rel, one, root / TRASH_DIR)
        except OSError as e:
            if moved and isinstance(e, PermissionError):  # left as it is: a note in two places, or links that lead to neither
                raise _stopped(undo, records, rel, e) from e
            why = f"could not be put back ({e})"
        if why is None:
            report.paths += 1
        else:
            conflicts[rel] = why
    for folder in {p.parent for p in touched_names}:
        _fsync_path(folder, directory=True)
    report.rolled_back = True
    for rel, why in conflicts.items():
        report.conflicts.append(f"{rel}: {why}")
        if on_conflict is not None:
            on_conflict(rel, why)
    if vet.elsewhere:  # it cannot tell a folder a person keeps elsewhere from a trap: nothing there is touched, and nothing is lost
        aside = _set_aside(root)
        conflicts = {**conflicts, aside: f"{ELSEWHERE}: {', '.join(vet.elsewhere)}"}
        report.conflicts.append(f"{aside}: {conflicts[aside]}")
        log.warning("%s: %s", aside, conflicts[aside])
    if conflicts:
        _note_conflicts(root, conflicts)
    _truncate(undo)
    _clear_trash(root)
    return report


def _set_aside(root: Path) -> str:
    """Keep the undo log and the trash of a section that was not undone whole in a folder of their own; the path of the log in it."""
    folder = f"{JOURNAL_DIR}/{ASIDE}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{secrets.token_hex(2)}"
    (root / folder).mkdir(parents=True)
    _write_plain(root / folder / "undo", _read(root / UNDO_FILE) or b"")  # first: until the log is emptied, the next call starts over
    if (root / TRASH_DIR).is_dir() and not _strays(root, TRASH_DIR):
        shutil.copytree(root / TRASH_DIR, root / folder / "trash", symlinks=True)
    return f"{folder}/undo"


def asides(root: Path) -> list[str]:
    """The folders of `_set_aside` that nobody has deleted yet."""
    return sorted(p.relative_to(root).as_posix() for p in (Path(root) / JOURNAL_DIR).glob(f"{ASIDE}-*"))


def _undo_move(
    root: Path, records: list[dict[str, Any]], moves: Moves, conflicts: dict[str, str], folders: Iterable[Path]
) -> dict[str, str]:
    """Put back the first folder of `moves` (those not undone yet, the last moved first), now that what came after its move is undone. That
    is made durable first, with the `conflicts` met, and the log says so (`back`): a recovery that starts over (a crash, a file held open)
    goes on from here. Returns the conflicts under the names their files have now."""
    was, one = moves[0]
    if (done := {"t": "back", "n": one.first}) not in [{k: r.get(k) for k in done} for r in records]:
        for folder in folders:
            _fsync_path(folder, directory=True)
        if conflicts:
            _note_conflicts(root, conflicts, moves)
        _add_record(root / UNDO_FILE, records, done)
    stayed = _move_back(root, records, one.to, was)
    return {**{_rebased(rel, one.to, was): why for rel, why in conflicts.items()}, **stayed}


def _stopped(undo: Path, records: list[dict[str, Any]], rel: str, e: OSError) -> RestoreBlocked:
    """The error of a recovery that cannot go on, as another program holds the file `rel`; the log names it, for `blocked`."""
    if (last := {"t": "held", "p": rel}) != {k: records[-1].get(k) for k in last}:
        _add_record(undo, records, last)
    return RestoreBlocked(f"{_waits_for(rel)} ({e.strerror})")


def _waits_for(rel: str) -> str:
    return (
        f"/{rel} is held by another program: close it there, and the wiki goes on by itself. If none holds it, it may not be "
        "written: give that permission back. A move was interrupted and is being undone: until then nothing is written, and what is "
        "remembered waits"
    )


def _newer(records: list[dict[str, Any]]) -> str | None:
    """What to do, when a newer version wrote the log: what it says is not known, so nothing is undone and the log is not emptied."""
    if all(r.get("v", VERSION) == VERSION and r.get("t") in KINDS for r in records):
        return None
    return (
        f"/{UNDO_FILE} was written by a newer version of llmwiki2: open the wiki with that version, which puts back a write that was cut. "
        "Until then nothing is written, and what is remembered waits. If all is well there and this message stays, delete that file: "
        "nothing is lost. If you do not have that version, delete it too: the wiki goes on as it is now, but a write that was cut stays "
        "half done (`check` says what is wrong), and what its notes held before is lost"
    )


def blocked(root: Path) -> str | None:
    """What to do, when the last recovery stopped at a file that another program holds, or a newer version wrote the log; else None. It
    tries nothing."""
    records = read_records(Path(root) / UNDO_FILE) if not _strays(Path(root), UNDO_FILE) and pending(root) else []
    if why := _newer(records):
        return why
    last = records[-1] if records else {}
    return _waits_for(last["p"]) if last.get("t") == "held" and isinstance(last.get("p"), str) else None


def _move_back(root: Path, records: list[dict[str, Any]], now: str, was: str) -> dict[str, str]:
    """Move the folder `now` back to `was`; the files that stay, and why: another file has their place (somebody made the old folder
    again), a link is on the way. RestoreBlocked when a program holds a file and does not let it go: the others are back."""
    top, back = root / now, root / was
    if not top.is_dir() or any(p.exists() and os.path.samefile(top, p) for p in (back, *back.parents)):  # it never left, or is back already
        return {}
    if not os.path.lexists(back):
        with contextlib.suppress(OSError):  # Windows: a program is in the folder, or has a file of it open. Its files may still move
            back.parent.mkdir(parents=True, exist_ok=True)
            _rename(top, back)
            return {}
    stayed: dict[str, str] = {}
    held: tuple[str, OSError] | None = None
    for folder, _, files in os.walk(top, topdown=False):
        here = Path(folder).relative_to(root).as_posix()
        if not _plain(root, here):  # a junction (Windows): what it leads to is not of this folder
            continue
        home = root / (to := _rebased(here, now, was))
        made = False
        if _plain(root, to):
            with contextlib.suppress(OSError):
                home.mkdir(parents=True, exist_ok=True)
                made = True
        for name in files:
            path, place, rel = Path(folder) / name, home / name, f"{here}/{name}"
            try:
                if made and not os.path.lexists(place):
                    _rename(path, place)
                elif made and _plain(root, f"{to}/{name}") and _plain(root, rel) and place.is_file() and _read(place) == _read(path):
                    _remove(path)
                else:
                    stayed[rel] = f"its folder went back to /{was}, where another file or a link has its place"
            except PermissionError as e:
                held = held or (place.relative_to(root).as_posix() if e.filename == str(place) else rel, e)
            except OSError as e:
                stayed[rel] = f"it could not go back to /{was} ({e})"
        if made:
            _fsync_path(home, directory=True)  # before the folder the files were in goes: the next recovery would not know of this one
        with contextlib.suppress(OSError):  # not empty, or a program is in it
            os.rmdir(folder)
    if held is not None:
        raise _stopped(root / UNDO_FILE, records, *held) from held[1]
    if top.is_dir() and not stayed:
        log.warning("/%s is not needed any more, and stays as a program is in it, or a link: delete it", now)
    return stayed


def _add_record(undo: Path, records: list[dict[str, Any]], record: dict[str, Any]) -> None:
    """Write `record` after the whole `records` of the log (over one the crash cut) and flush it."""
    data = _read(undo) or b""
    segment, off = data[:8] == journal.MAGIC, 0
    if segment:
        header, off = journal.parse_header(data), journal.HEADER_SIZE
        assert header is not None
        for _ in records:
            parsed = journal._parse_at(data, off, header.salt)
            assert parsed is not None
            off += journal._align(journal.HEAD_SIZE + parsed[0][0])
        body = journal.encode_body({"v": VERSION, **record})
        whole = journal.pack_record(header.salt, len(records) + 1, 0, journal.T_UNDO, 0, body) + bytes(journal.HEAD_SIZE)  # and an end
    else:
        for line in [line for line in data.splitlines(keepends=True) if line.strip()][: len(records)]:
            off = data.index(line, off) + len(line)
        whole = b"\n" + _encode(record)  # the end of the line before may be what a loss of power cut
    fd = os.open(undo, os.O_RDWR | _BINARY)
    try:
        journal._pwrite(fd, whole, off)
        if not segment:
            os.ftruncate(fd, off + len(whole))
        os.fsync(fd)
    finally:
        os.close(fd)
    records.append(record)


def _tail_is_ours(tail: bytes, adds: list[tuple[int, str | None]]) -> bool:
    """Whether what follows the length a path had is what the section was appending, as far as a hash can say: every piece that is
    whole must be the one hashed; a last piece that is only part of what was to be written (the crash cut it) is taken as ours;
    anything beyond the pieces is somebody else's."""
    if _torn(tail):
        return True
    pos = 0
    for n, h in adds:
        piece = tail[pos : pos + n]
        if len(piece) == n and h is not None and digest(piece) != h and not _torn(piece):
            return False
        pos += n
        if len(piece) < n:
            return True
    return pos >= len(tail)


def _undo_one(path: Path, one: _Path, trash: Path | None = None) -> str | None:
    """Put one path back; None when done, else why it was left alone."""
    now = _read(path) if one.kind not in ("dir", "rmdir") else None
    if one.kind == "new":
        if now is None:
            return None
        if one.declared or digest(now) in one.posts or _torn(now):
            _remove(path)
            return None
        return "it did not exist before the interrupted filing and now has other content"
    if one.kind == "copy":
        image = _read(trash / one.trash) if one.trash is not None and trash is not None else None
        if image is None or (one.pre is not None and digest(image) != one.pre):
            return "the image it had before the interrupted filing is not kept any more"
        if now is not None and digest(now) == one.pre:
            return None
        if now is None or digest(now) in one.posts or _torn(now):
            _write_plain(path, image)
            return None
        return "it was changed after the interrupted filing"
    if one.kind in ("len", "patch"):
        if one.patches and (why := _unpatch(path, one.patches, trash)) is not None:  # first: a line appended may have been overwritten
            return why
        now = _read(path) if one.patches else now
        if one.kind == "len" and now is not None and len(now) > one.size:
            if not (one.declared or _tail_is_ours(now[one.size :], one.adds)):
                return "it was changed after the interrupted filing"
            with open(path, "r+b") as f:
                f.truncate(one.size)
                f.flush()
                os.fsync(f.fileno())
        return None
    if one.kind == "dir":
        if not path.is_dir():
            return None
        try:
            path.rmdir()
        except OSError:
            return "the folder it made is not empty"
        return None
    if one.kind == "rmdir":
        path.mkdir(parents=True, exist_ok=True)
        return None
    return None


def _unpatch(path: Path, patches: list[dict[str, Any]], trash: Path | None) -> str | None:
    """Put back the bytes a section overwrote in place, the last overwriting first. A segment is put back when it holds the bytes the
    section put there, or the old ones, or what a write cut half way leaves (each byte one of the two, or zero); any other content is
    somebody else's and stays. A segment past the end of the file (the appended tail was cut off) is skipped."""
    if not path.exists():
        return None
    with open(path, "r+b") as f:
        size = os.fstat(f.fileno()).st_size
        restored = False
        for rec in reversed(patches):
            blob = _read(trash / rec["trash"]) if trash is not None and rec.get("trash") else None
            segs = [(int(o), int(n)) for o, n in rec.get("segs") or []]
            total = sum(n for _, n in segs)
            if blob is None or len(blob) != 2 * total or digest(blob[:total]) != rec.get("h0") or digest(blob[total:]) != rec.get("h1"):
                return "the bytes it had before the interrupted filing are not kept any more"
            at = 0
            for off, n in segs:
                was, new = blob[at : at + n], blob[total + at : total + at + n]
                at += n
                if off + n > size:  # past the end: the file was cut shorter than it was
                    continue
                f.seek(off)
                cur = f.read(n)
                if cur == was:
                    continue
                if not all(c in (w, v, 0) for c, w, v in zip(cur, was, new, strict=True)):
                    return "it was changed after the interrupted filing"
                f.seek(off)
                f.write(was)
                restored = True
        if restored:
            f.flush()
            os.fsync(f.fileno())
    return None


def _truncate(undo: Path) -> None:
    """Make the log hold nothing: a line log is emptied; a segment gets a new salt, so that nothing in it is valid."""
    with contextlib.suppress(OSError):
        data = _read(undo) or b""
        if data[:8] == journal.MAGIC:
            header = journal.parse_header(data)
            fd = os.open(undo, os.O_RDWR | _BINARY)
            try:
                node = header.node if header is not None else "undo"
                journal._pwrite(fd, journal.Header(journal.VERSION, 1, secrets.randbits(64), node).pack(), 0)
                os.fsync(fd)
            finally:
                os.close(fd)
            return
        with open(undo, "r+b") as f:
            f.truncate(0)


def wipe(root: Path) -> None:
    """Write zeros over every byte the undo log holds that is not zero, flush them, then give a segment a new salt and cut a file of lines
    to nothing: the paths and titles of the sections before are gone from it, whatever their length was. The caller holds the bundle's
    lock with no section open (`Wiki.purge`, after its sections); the trash is emptied too, and the conflicts file keeps only what
    `conflicts` still gives."""
    undo = Path(root) / UNDO_FILE
    data = None if _strays(Path(root), UNDO_FILE) else _read(undo)  # a log that is a link elsewhere is not written over
    if data is not None:
        if why := _newer(read_records(undo)):
            raise RestoreBlocked(why)
        segment = data[:8] == journal.MAGIC
        used = len(data.rstrip(b"\0"))
        start = journal.HEADER_SIZE if segment else 0
        fd = os.open(undo, os.O_RDWR | _BINARY)
        try:
            for at in range(start, used, journal.ZERO_CHUNK):
                journal._pwrite(fd, bytes(min(journal.ZERO_CHUNK, used - at)), at)
            if segment:
                header = journal.parse_header(data)
                node = header.node if header is not None else "undo"
                journal._pwrite(fd, journal.Header(journal.VERSION, 1, secrets.randbits(64), node).pack(), 0)
            os.fsync(fd)
            if not segment:
                os.ftruncate(fd, 0)
                os.fsync(fd)
        finally:
            os.close(fd)
    _clear_trash(root)
    if not _strays(Path(root), CONFLICTS_FILE) and (noted := _read(Path(root) / CONFLICTS_FILE)):  # last: another program may hold it
        kept = b"".join(line + b"\n" for _, line in _noted(Path(root)).values())  # a note that is gone, or was put right, is named no more
        fd = os.open(Path(root) / CONFLICTS_FILE, os.O_RDWR | _BINARY)
        try:
            journal._pwrite(fd, kept.ljust(len(noted), b"\n"), 0)  # empty lines: cut here, the file still takes the next one
            os.fsync(fd)
            os.ftruncate(fd, len(kept))
            os.fsync(fd)
        finally:
            os.close(fd)


def _discard(path: str | os.PathLike[str]) -> None:
    """Delete a file of the trash. One that is a copy made for the purpose (`.p`: the bytes a section overwrote in place, or the image of
    a file it overwrote and then rewrote) is zeroed and flushed first: deleting a file does not erase its blocks, and a file deleted with
    its zeros still in the page cache may never get them written. A hard link to a file that was replaced is only deleted."""
    if str(path).endswith(".p") and not os.path.islink(path):  # a link is deleted, never written through
        with contextlib.suppress(OSError):
            size = os.stat(path).st_size
            fd = os.open(path, os.O_RDWR | _BINARY)
            try:
                journal._pwrite(fd, bytes(size), 0)
                os.fsync(fd)
            finally:
                os.close(fd)
    with contextlib.suppress(OSError):
        os.unlink(path)


def trash_left(root: Path) -> bool:
    """Whether the trash holds a file."""
    try:
        with os.scandir(Path(root) / TRASH_DIR) as entries:
            return next(entries, None) is not None
    except OSError:
        return False


def sweep_trash(root: Path) -> None:
    """Erase what the trash holds when no undo log is pending: the images are made before the record that names them, so a process
    that died between the two left files nobody owes (and, for bytes overwritten in place, text nobody should keep). The caller holds
    the bundle's lock."""
    if trash_left(root):
        _clear_trash(root)


def _clear_trash(root: Path) -> None:
    """The images kept for a section that is over (undone, or found done) are not needed."""
    trash = Path(root) / TRASH_DIR
    if _strays(Path(root), TRASH_DIR):  # the folder is a link elsewhere: what is there is not the trash's
        return
    with contextlib.suppress(OSError):
        for entry in os.scandir(trash):
            _discard(entry.path)


def _note_conflicts(root: Path, conflicts: dict[str, str], moves: Moves = ()) -> None:
    """Add the paths that were left alone to `.llmw2/journal/conflicts`, with the hash of what each held then, under the names they will
    have once the folders of `moves` (the last moved first) are back."""
    ensure_journal_dir(root)
    if _strays(root, CONFLICTS_FILE):
        log.warning("the conflicts file of %s is a link that leads outside the wiki: it is not written", root)
        return
    lines = []
    for rel, why in conflicts.items():
        h = digest(_read(root / rel))
        for was, one in moves:
            rel = _rebased(rel, one.to, was)
        lines.append(json.dumps({"p": rel, "why": why, "h": h}, ensure_ascii=True))
    with open(root / CONFLICTS_FILE, "ab") as f:
        f.write(("\n".join(lines) + "\n").encode("ascii"))
        f.flush()
        os.fsync(f.fileno())


def conflicts(root: Path) -> list[tuple[str, str]]:
    """(path, why) for the paths a recovery left alone and nobody has changed since (a path edited after is settled)."""
    return sorted((rel, why) for rel, (why, _) in _noted(Path(root)).items())


def _noted(root: Path) -> dict[str, tuple[str, bytes]]:
    """`conflicts`, each path with why and its line of the file."""
    found: dict[str, tuple[str, bytes]] = {}
    vet = _Vetter(root)
    data = _read(root / CONFLICTS_FILE) or b""
    for line in data.splitlines():
        try:
            rec = json.loads(line)
            rel, why, h = rec["p"], rec["why"], rec["h"]
        except (ValueError, KeyError, TypeError):
            continue
        if not vet.path(rel):
            continue
        try:
            same = digest(_read(root / rel)) == h
        except PermissionError:  # held by another program: not known to be put right
            same = True
        if same:
            found[rel] = (why, line)
        else:
            found.pop(rel, None)
    return found
