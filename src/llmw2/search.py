# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Search without a language model: BM25 on the whole note, and with an embedder the nearest notes by meaning.

The words of a note are counted once and kept while its text stays the same, in a BM25 index that follows the notes as they
change: a search looks at what changed since the last (a note written, edited or deleted by this process or by another one) and
indexes only that, never the whole wiki again. The vectors of an embedder are kept in a hidden file of the bundle under the
hash of the note's text, so a search embeds only the notes it has not seen.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import hashlib
import importlib
import itertools
import logging
import os
import re
import sqlite3
import threading
import time
from array import array
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from llmw2.agents import lexical
from llmw2.bundle.document import OKFDocument, OKFDocumentError
from llmw2.bundle.store import RACY_NS, WikiStore
from llmw2.bundle.tree import Note, fields_match
from llmw2.config import DEFAULT_FUSION
from llmw2.errors import ConfigError, ModelError

if TYPE_CHECKING:
    from llmw2.searchindex import Build, SearchIndex

Embedder = Callable[[list[str]], Sequence[Sequence[float]]]  # texts -> one vector each
Pending = tuple[str, str, str, Counter[str]]  # a text that is not a note yet, for `NoteSearch.find`: path, title, summary, its words
VECTORS_FILE = ".llmw2/cache/embeddings.sqlite"  # the vectors of the embedder, by the hash of a note's text
EMBED_BODY_CHARS = 3000
EMBED_BATCH = 64
EMBEDDER_REST = 60.0  # seconds after the embedder failed in which the searches go by words alone, without asking it
WORDS_ALONE = "the embedder does not answer: found by words alone"
log = logging.getLogger(__name__)
_KEYS_PER_QUERY = 500
EXACT_POOL = 16  # candidates the exact expressions of a query are looked for in
EXACT_COMMON = 3  # an expression found in more candidates than this tells them apart no more
EXACT_KEPT = 512  # texts of candidates a process keeps for the exact expressions: under 1 MB at the mean size of a note's text
RRF_K = 60  # the constant of Reciprocal Rank Fusion (Cormack, Clarke and Buettcher, SIGIR 2009), as most search engines use it
RRF_DEPTH = 100  # how far down the list by words and the list by meaning the fusion "rrf" reads
_QUOTED = re.compile(r'"([^"\n]{3,60})"|«([^»\n]{3,60})»|“([^”\n]{3,60})”|`([^`\n]{3,60})`')
EXACT_QUERY_CHARS = 20_000  # characters of a query the exact expressions are looked for in: they are a few words, not a document
_CODELIKE = re.compile(r"\b(?=[\w./:-]{0,128}?(?:\d|[a-z][A-Z]|[\w][-_./:][\w]))[\w][\w./:-]{3,}\b")


def exact_expressions(query: str) -> list[str]:
    """What a query quotes ("...", «...», “...”, `...`) and its code-like tokens (a digit, a capital inside, or - _ . / :
    between word characters; four characters or more), each once, in order."""
    query = query[:EXACT_QUERY_CHARS]
    found = [next(g for g in m.groups() if g).strip() for m in _QUOTED.finditer(query)]
    rest = _QUOTED.sub(" ", query)
    found += _CODELIKE.findall(rest)
    return list(dict.fromkeys(e for e in found if e))


@dataclass(frozen=True)
class Hit:
    """A note found by `Wiki.search`; `rank` 1 is the first."""

    path: str
    title: str
    summary: str
    rank: int
    passages: tuple[str, ...] = ()  # `search_passages`: the passages of the note's sources that match the query best, best first
    external: bool = False  # `Note.external`: text the user did not write or confirm
    day: str = ""  # latest source's event day ("YYYY-MM-DD"); "" when not known
    status: str = ""  # update-arc status line without "Status: " (superseded / partly superseded / in force, amended); "" otherwise

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        if self.passages:
            out["passages"] = list(self.passages)
        else:  # none: the keys of before
            del out["passages"]
        if not self.external:
            del out["external"]
        if not self.day:
            del out["day"]
        if not self.status:
            del out["status"]
        return out


@dataclass(frozen=True)
class Partial:
    """A search answered while the index of the wiki is being built: from the `indexed` notes its file holds so far, of the `notes` its
    build listed (0 while the build does not say yet), with the notes this process wrote since and the entries not filed yet."""

    indexed: int
    notes: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def sentence(self) -> str:
        of = f" ({self.indexed} of {self.notes} notes)" if self.notes else ""
        return f"search index being built{of}: the results may be partial"


class Found(list[tuple[str, str, str]]):
    """What `NoteSearch.find` gives: (path, title, summary) of each note, `partial` while the index is being built, and `words_alone`
    when there is an embedder and it did not answer."""

    partial: Partial | None = None
    words_alone: bool = False


class Hits(list[Hit]):
    """What `Wiki.search` gives: a list of `Hit`, and `partial` (a `Partial`) while the index is being built, else None. `unmet`: with no
    hit, a line when no note has the fields `where` asks for, else "". `words_alone`: the embedder did not answer, so the notes were found
    by their words alone. `message`: the last two in one line, "" when there is nothing to say."""

    partial: Partial | None = None
    unmet: str = ""
    words_alone: bool = False

    @property
    def message(self) -> str:
        return "; ".join(x for x in (self.unmet, WORDS_ALONE if self.words_alone else "") if x)


def _text_of(note: Note) -> str:
    return f"{note.title}\n{note.summary}\n\n{note.main_body()}"


def _embedded(note: Note) -> str:
    return f"{note.title}\n{note.summary}\n\n{note.main_body()[:EMBED_BODY_CHARS]}"


def _embedded_with_hash(note: Note) -> tuple[str, str]:
    """The text to embed and the hash of the text of the note it comes from, both from this one read of the note."""
    return _embedded(note), _hash(_text_of(note))


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _unit(vector: Sequence[float]) -> array[float]:
    norm = sum(x * x for x in vector) ** 0.5 or 1.0
    return array("f", (x / norm for x in vector))


def _cosine(a: array[float], b: array[float]) -> float:
    """The dot product of two unit vectors; vectors of different sizes share nothing."""
    return sum(map(float.__mul__, a, b)) if len(a) == len(b) else 0.0


_NUMPY: Any = None  # numpy once looked for (`numpy_or_none`); False when it is not installed


def numpy_or_none() -> Any:
    """numpy when it is installed (the extra `llmwiki2[fast]`), else None: the search by meaning then scores in Python. Looked for
    at the first search by meaning, not with the package."""
    global _NUMPY
    if _NUMPY is None:
        try:
            _NUMPY = importlib.import_module("numpy")
        except ImportError:
            _NUMPY = False
    return _NUMPY or None


TIE = 1e-12  # cosines closer than this are ranked by Python's own sum: numpy's sums and Python's may differ in their last bits
BLOCK = 4096  # rows of a block of `_Matrix`: it grows a block at a time, never copying the vectors it holds


class _Vectors:
    """The vectors of the notes of the last search by meaning, by key, scored in Python (no numpy)."""

    def __init__(self) -> None:
        self._vectors: dict[str, array[float]] = {}
        self._loaded: dict[str, array[float]] = {}  # read from the file by `load`, held from the next `hold`

    def have(self, keys: list[str], size: int) -> set[str]:
        """Which of `keys` it holds a vector of `size` of."""
        return {k for k in keys if (v := self._vectors.get(k)) is not None and len(v) == size}

    def load(self, cache: VectorCache, keys: list[str], size: int) -> set[str]:
        """Read the vectors of `size` of `keys` that `cache` has; which they are."""
        self._loaded = {k: v for k, v in cache.get(keys).items() if len(v) == size}
        return set(self._loaded)

    def hold(self, kept: set[str], added: dict[str, array[float]], size: int) -> None:
        """Hold the vectors of `kept` (those held or loaded) and `added` (which wins), and no other."""
        held, loaded, self._loaded = self._vectors, self._loaded, {}
        self._vectors = {k: loaded[k] if k in loaded else held[k] for k in kept} | added  # one read now wins: its size is the query's

    def ranked(self, asked: array[float], rels: list[str], keys: dict[str, str], want: int) -> list[str]:
        """The `want` of `rels` with a vector nearest to `asked`, the nearest first; at the same cosine, in the order of `rels`."""
        score = {rel: _cosine(asked, self._vectors[keys[rel]]) for rel in rels if keys[rel] in self._vectors}
        return sorted(score, key=lambda rel: -score[rel])[:want]


class _Matrix:
    """`_Vectors` with numpy: the vectors in blocks of `BLOCK` float32 rows, one row a key, a row freed when its key goes and taken
    again by the next; the query against all of them is a product of each block by a vector. What it gives is what `_Vectors` gives:
    the cosines in float32 pick the candidates (all those within twice the bound of the float32 sum's error from the `want`-th),
    and these are ranked by their cosines in float64, from the same float32 values Python reads; neighbours within `TIE` (where the
    last bits of the two sums might order them otherwise) are ranked by `_cosine` itself, as `_Vectors` ranks them."""

    def __init__(self, np: Any) -> None:
        self.np = np
        self.width = -1  # the size of the vectors held
        self.rows: dict[str, int] = {}  # key -> row
        self.free: list[int] = []  # rows of keys gone, taken again first
        self.blocks: list[Any] = []
        self.used = 0  # rows ever given out: the first free row of the last block
        self.odd: set[str] = set()  # keys added with a vector of another size: they score 0, as `_cosine` gives them

    def have(self, keys: list[str], size: int) -> set[str]:
        return {k for k in keys if k in self.rows} if size == self.width else set()

    def load(self, cache: VectorCache, keys: list[str], size: int) -> set[str]:
        """The vectors read from the file go straight into rows, a few hundred at a time: no array of each is made."""
        np = self.np
        self._resize(size)
        got: set[str] = set()
        for k, blob in cache.blobs(keys):
            if len(blob) == 4 * size:
                row = self.rows.get(k)
                if row is None:
                    row = self.rows[k] = self._row()
                self.blocks[row // BLOCK][row % BLOCK] = np.frombuffer(blob, dtype=np.float32)
                got.add(k)
        return got

    def _resize(self, size: int) -> None:
        if size != self.width:  # another size: none of the rows held serves
            self.width, self.rows, self.free, self.blocks, self.used = size, {}, [], [], 0

    def hold(self, kept: set[str], added: dict[str, array[float]], size: int) -> None:
        np = self.np
        self._resize(size)
        if not added and len(kept) == len(self.rows):  # `kept` is of the rows: all of them, none gone and none new
            self.odd = set()
            return
        for k in [k for k in self.rows if k not in kept and k not in added]:
            self.free.append(self.rows.pop(k))
        self.odd = {k for k, v in added.items() if len(v) != size}
        for k, v in added.items():
            if len(v) != size:
                continue
            row = self.rows.get(k)
            if row is None:
                row = self.rows[k] = self._row()
            self.blocks[row // BLOCK][row % BLOCK] = np.frombuffer(v, dtype=np.float32)
        if len(self.free) > max(BLOCK, len(self.rows)):  # most rows freed (a wiki that shrank): the live ones in new blocks
            self._compact()

    def _row(self) -> int:
        if self.free:
            return self.free.pop()
        if self.used == len(self.blocks) * BLOCK:
            self.blocks.append(self.np.zeros((BLOCK, self.width), dtype=self.np.float32))  # pages taken only as rows are written
        self.used += 1
        return self.used - 1

    def _compact(self) -> None:
        old, rows = self.blocks, self.rows
        self.rows, self.free, self.blocks, self.used = {}, [], [], 0
        for k, row in rows.items():
            new = self.rows[k] = self._row()
            self.blocks[new // BLOCK][new % BLOCK] = old[row // BLOCK][row % BLOCK]

    def ranked(self, asked: array[float], rels: list[str], keys: dict[str, str], want: int) -> list[str]:
        np = self.np
        present: list[str] = []
        held: list[int] = []
        get, odd = self.rows.get, self.odd
        for rel in rels:
            key = keys[rel]
            row = get(key)
            if row is None:
                if key not in odd:
                    continue
                row = -1
            present.append(rel)
            held.append(row)
        n = len(present)
        if not n or want <= 0:
            return []
        rows = np.array(held, dtype=np.intp)
        real = rows >= 0
        q32 = np.frombuffer(asked, dtype=np.float32)
        candidates = np.arange(n)
        if want < n and self.blocks:
            last = self.used - (len(self.blocks) - 1) * BLOCK  # the rows of the last block given out so far
            # einsum's own loop, not BLAS: one thread, and none of the start of BLAS's threads at each block, which costs more than the sum
            whole = np.concatenate([np.einsum("ij,j->i", block, q32) for block in [*self.blocks[:-1], self.blocks[-1][:last]]])
            rough = np.zeros(n)
            rough[real] = whole[rows[real]]
            if not np.isfinite(rough).all():  # a vector with no number in it: Python's sort of every note, as `_Vectors` gives it
                return self._as_python(asked, present, held, want)
            # the float32 sum of d products of unit vectors is within d * 2**-24 of the real one (a margin over it)
            bound = 1.1 * self.width * 2.0**-24 + TIE
            floor = np.partition(rough, n - want)[n - want]
            candidates = np.flatnonzero(rough >= floor - 2 * bound)
        exact = np.zeros(len(candidates))
        picked = rows[candidates]
        mine = picked >= 0
        if mine.any():
            vectors = np.stack([self.blocks[r // BLOCK][r % BLOCK] for r in picked[mine]]).astype(np.float64)
            exact[mine] = vectors @ q32.astype(np.float64)
        if not np.isfinite(exact).all():
            return self._as_python(asked, present, held, want)
        order = np.argsort(-exact, kind="stable")  # candidates are in the order of rels: a tie keeps it
        ranked = exact[order]
        near = np.flatnonzero(ranked[:-1] - ranked[1:] <= TIE)
        if len(near):  # neighbours this close may be in another order in Python's sums: each run of them is sorted by `_cosine`
            order = order.tolist()
            start = end = -2
            for i in [*near.tolist(), -2]:
                if i == end:  # the run goes on
                    end = i + 1
                    continue
                if start >= 0:
                    run = sorted(order[start : end + 1])  # in the order of rels
                    score = {j: self._cosine_of(asked, held[candidates[j]]) for j in run}
                    order[start : end + 1] = sorted(run, key=lambda j: -score[j])
                start, end = i, i + 1
            order = np.array(order, dtype=np.intp)
        return [present[i] for i in candidates[order[:want]]]

    def _cosine_of(self, asked: array[float], row: int) -> float:
        """The cosine Python's sum gives (`_cosine`) of `asked` and the vector of `row` (-1: a vector of another size, 0)."""
        if row < 0:
            return 0.0
        vector: array[float] = array("f")
        vector.frombytes(self.blocks[row // BLOCK][row % BLOCK].tobytes())
        return _cosine(asked, vector)

    def _as_python(self, asked: array[float], present: list[str], held: list[int], want: int) -> list[str]:
        score = {rel: self._cosine_of(asked, row) for rel, row in zip(present, held, strict=True)}
        return sorted(score, key=lambda rel: -score[rel])[:want]


def _primed(fused: list[str], by_words: list[str], by_meaning: list[str], n: int) -> list[str]:
    """The first `n` of the fusion with the first note by words and the first by meaning always among them: one the `n` do not
    hold takes the place of the last ones, and is put after the others, in the order the fusion gave. With `n` of 2 or more, the first
    of the fusion stays in place."""
    base = fused[:n]
    if n < 2:
        return base
    tops = dict.fromkeys(rel for rel in (by_words[:1] + by_meaning[:1]) if rel not in base)
    missing = sorted(tops, key=fused.index)[: n - 1]
    return base[: n - len(missing)] + missing


def _fused(by_words: list[str], by_meaning: list[str], depth: int = RRF_DEPTH) -> list[str]:
    """Reciprocal Rank Fusion of the first `depth` notes of each list: a note scores 1 / (`RRF_K` + its rank), rank 1 the first,
    in each list that holds it, and the sums rank them. At the same sum, the note met first going down the two lists side by side,
    the one by meaning before the one by words at each rank."""
    score: dict[str, float] = {}
    for rank in range(min(max(len(by_words), len(by_meaning)), depth)):
        for ranked in (by_meaning, by_words):
            if rank < len(ranked):
                rel = ranked[rank]
                score[rel] = score.get(rel, 0.0) + 1.0 / (RRF_K + rank + 1)
    return sorted(score, key=lambda rel: -score[rel])


class VectorCache:
    """Unit vectors by key in one SQLite file; each call opens its own connection, as the classifier's cache does. The rollback journal
    is kept between writes (`journal_mode=PERSIST`: its header is zeroed at each commit, and the file is not made and deleted at every
    write); it holds the pages a write changed, hashes and vectors, never a text, and a purge cuts it to nothing (`truncate_journal`)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _connect(self, wait: float = 30) -> sqlite3.Connection:
        """A connection to the file; a damaged file (not a database) is put aside (`.bad`, with its journal) and made again, as the
        passages' index is: the vectors are a cache, the searches embed the notes again. A file locked past `wait` raises."""
        try:
            return self._open(wait)
        except sqlite3.DatabaseError as e:
            if isinstance(e, sqlite3.OperationalError):  # locked, or cannot be opened: not damage
                raise
            log.warning("the file of the vectors is damaged, made again: %s", e)
            for suffix in ("", "-journal"):
                with contextlib.suppress(FileNotFoundError):
                    os.replace(f"{self.path}{suffix}", f"{self.path}{suffix}.bad")
            return self._open(wait)

    def _open(self, wait: float) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=wait)
        try:
            db.execute("PRAGMA journal_mode=PERSIST")
            db.execute("CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, value BLOB NOT NULL) WITHOUT ROWID")
        except BaseException:
            db.close()
            raise
        return db

    def truncate_journal(self, keep: set[str] | None = None, wait: float | None = None) -> bool:
        """After a purge: drop the vectors no key of `keep` names (texts no longer in the wiki; None: drop none), their pages zeroed
        (`secure_delete`), and cut the rollback journal to nothing, in one write made with no room allowed to the journal
        (`journal_size_limit = 0`). `wait`: the most it waits for the file's lock, then False with nothing done (None: as any write)."""
        if not self.path.exists():
            return True
        try:
            with closing(self._connect() if wait is None else self._connect(wait)) as db, db:
                db.execute("PRAGMA secure_delete = ON")
                db.execute("PRAGMA journal_size_limit = 0")
                if keep is not None:
                    stale = [k for (k,) in db.execute("SELECT key FROM vectors") if k not in keep]
                    db.executemany("DELETE FROM vectors WHERE key = ?", ((k,) for k in stale))
                db.execute("INSERT OR REPLACE INTO vectors VALUES ('', x'')")
                db.execute("DELETE FROM vectors WHERE key = ''")
        except sqlite3.OperationalError as e:
            if wait is None or "locked" not in str(e):
                raise
            return False
        return True

    def get(self, keys: Sequence[str]) -> dict[str, array[float]]:
        found: dict[str, array[float]] = {}
        for key, blob in self.blobs(keys):
            vector: array[float] = array("f")
            vector.frombytes(blob)
            found[key] = vector
        return found

    def blobs(self, keys: Sequence[str]) -> Iterator[tuple[str, bytes]]:
        """The stored bytes of the vectors of `keys` it has (float32), a few hundred read at a time."""
        if not keys or not self.path.exists():
            return
        with closing(self._connect()) as db:
            for i in range(0, len(keys), _KEYS_PER_QUERY):
                chunk = keys[i : i + _KEYS_PER_QUERY]
                marks = ",".join("?" * len(chunk))
                yield from db.execute(f"SELECT key, value FROM vectors WHERE key IN ({marks})", chunk)

    def held(self, keys: Sequence[str]) -> set[str]:
        """Which of `keys` it has a vector for (their vectors are not read)."""
        if not keys or not self.path.exists():
            return set()
        out: set[str] = set()
        with closing(self._connect()) as db:
            for i in range(0, len(keys), _KEYS_PER_QUERY):
                chunk = keys[i : i + _KEYS_PER_QUERY]
                marks = ",".join("?" * len(chunk))
                out.update(k for (k,) in db.execute(f"SELECT key FROM vectors WHERE key IN ({marks})", chunk))
        return out

    def put(self, vectors: dict[str, array[float]], keep: set[str] | None) -> None:
        """Store `vectors`, and drop what no key of `keep` names any more (versions of notes that changed); None: drop nothing."""
        with closing(self._connect()) as db, db:
            db.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?)", ((k, v.tobytes()) for k, v in vectors.items()))
            if keep is None:
                return
            stale = [k for (k,) in db.execute("SELECT key FROM vectors") if k not in keep and k not in vectors]
            db.executemany("DELETE FROM vectors WHERE key = ?", ((k,) for k in stale))


class NoteSearch:
    """Ranks notes for a query. Keeps the counted words and the vectors of the notes it has seen, by the hash of their text."""

    def __init__(
        self,
        vectors: VectorCache | None,
        embedder: Embedder | None = None,
        model: str = "",
        index: SearchIndex | None = None,
        *,
        query_prefix: str = "",
        document_prefix: str = "",
        fusion: Literal["slots", "rrf"] | None = None,
    ) -> None:
        from llmw2.searchindex import SearchIndex  # imported when a search is made, not with the package

        self.vectors = vectors
        self.index = index if index is not None else SearchIndex(None)  # the index of a wiki on disk, for `find`
        self.embedder = embedder
        self.model = model  # the embedder's model when the library knows it: vectors of another model are not reused
        self.query_prefix = query_prefix  # put before the query it embeds (`EmbedderConfig.query_prefix`)
        self.document_prefix = document_prefix  # put before each note's text it embeds; part of the vectors' keys when not empty
        if fusion is None:
            fusion = DEFAULT_FUSION
        if fusion not in ("slots", "rrf"):
            raise ValueError(f"fusion must be 'slots' or 'rrf', not {fusion!r}")
        self.fusion = fusion  # how the lists by words and by meaning are joined (`_order_of`)
        # note path -> (the file's stamp when it was read, or None; hash of its text); the words are in the index
        self._seen: dict[str, tuple[tuple[int, int, int] | None, str]] = {}
        self._index = lexical.Bm25()  # the words of the notes `search` was given: for a list of notes with no wiki on disk
        self._held: _Vectors | _Matrix | None = None  # the unit vectors of the notes of the last search by meaning, by key
        self._known_keys: tuple[tuple[str, str], dict[str, str]] = (("", ""), {})  # (model, document prefix): text hash -> key
        self._kept: dict[str, str] = {}  # hash of a text -> the text in lower case, for the exact expressions; the latest used last
        self._lock = threading.Lock()
        self.embedder_error = ""  # why the last call of a search to the embedder failed, "" when it did not
        self._rest_until = 0.0  # `time.monotonic` before which no search asks it
        self._root = Path()
        self._build: Build | None = None  # the build of the file this process runs in the background, if any
        self._background = True  # False once a build in the background failed here: the searches build the file as before
        # while the file is being built and this process searched it: the notes its sections wrote since, as a search takes a text that is
        # not in the index (path, title, summary, words), with the hash of the text and the `fields`; None for a note gone (`_building`)
        self._recent: dict[str, tuple[Pending, str, Any] | None] | None = None
        self._recent_lock = threading.Lock()

    def search(self, notes: list[Note], everything: list[Note], query: str, k: int) -> list[Note]:
        """The best `k` of `notes`. `everything` is every note of the wiki: the index follows all of them, and the vectors of
        the rest are stale."""
        with self._lock:
            synced = self._sync(everything if len(everything) >= len(notes) else notes)
            by_rel = {n.rel: n for n in notes}
            by_words = self._index.top_positive(query, self._want(k), list(by_rel))
            by_meaning = (
                self._by_meaning(
                    query,
                    list(by_rel),
                    {rel: synced[rel] for rel in by_rel},
                    lambda rel: _embedded_with_hash(by_rel[rel]),
                    set(self._seen_hashes(everything)),
                    self._want(k),
                )
                if self.embedder is not None
                else []
            )

            picked = self._order_of(k, by_words, by_meaning)
            exact = exact_expressions(query)
            if exact:  # the notes that hold what the query quotes come first, in the order they had
                wide = self._order_of(max(k, EXACT_POOL), by_words, by_meaning)
                pool = (picked + [rel for rel in wide if rel not in picked])[: max(k, EXACT_POOL)]
                held = {rel: self._kept_note_text(by_rel[rel], synced[rel]) for rel in pool}
                hits: set[str] = set()
                for e in exact:
                    el = e.lower()
                    matched = [rel for rel in pool if el in held[rel]]
                    if len(matched) <= EXACT_COMMON:
                        hits.update(matched)
                if hits:
                    picked = [rel for rel in pool if rel in hits] + [rel for rel in pool if rel not in hits]
            return [by_rel[rel] for rel in picked[:k]]

    def find(
        self,
        store: WikiStore,
        query: str,
        k: int,
        where: dict[str, Any] | None = None,
        pending: Sequence[Pending] | Callable[[bool], Sequence[Pending]] = (),
        began: int | None = None,
        allow: Callable[[str], bool] | None = None,
        *,
        words_only: bool = False,
    ) -> Found:
        """The best `k` notes of the wiki (those `where` keeps, if given: a filter on `fields`) as (path, title, summary), from the
        index on disk. While the index is being built (`_building`) they come from what its lots committed so far, with the notes this
        process wrote since and `pending`, and `Found.partial` says how far the build got; once it is built, as before. The wiki is
        listed (every file's time and size, nothing read) and only the notes new or changed since the index was written are read; no
        note is read to answer, but the candidates of the exact expressions of the query whose text no earlier search kept
        (`EXACT_KEPT`). It never waits for a writer of the index (`SearchIndex.sync`), and the index's lock is not held while the
        query is embedded.

        `pending`: texts that are not notes yet, as (path, title, summary, the count of their words), already filtered by `where`.
        Each is scored by its words as one more note of the index would be (`SearchIndex.scored`: the notes' scores do not change)
        and comes before the first note it scores higher than, a note first at the same score and the texts in the order given among
        themselves; then the first `k`. Or a function that gives them from whether the index is being built, called once the wait on a
        build is over (`_building`) and the index synced, so that what it asks the index (which of the entries' notes it has) is said by
        the file this search reads. `began`
        (`time.monotonic_ns`): when the search began, for the wait on a build (`_building`); None: now.

        `allow`: of a note's path, whether it may be a hit (read from the note's file, so asked only of the notes the ranking comes
        to). The hits are then those of the same search over the allowed notes: the others leave each list before the lists are
        joined and cut to `k`; their words still count in the scores."""
        began = time.monotonic_ns() if began is None else began
        with self._lock, self.index.looked():  # one look at the index's file for the whole search
            return self._find(store, query, k, where, pending, began, allow, words_only=words_only)

    def indexed(self, rels: Sequence[str]) -> set[str]:
        """Which of `rels` the index file holds (none while there is no index file); while the file is being built, also those this
        process wrote since (the searches find them, `_building`)."""
        with self._recent_lock:
            recent = {rel for rel, entry in (self._recent or {}).items() if entry is not None}
        have = {rel for rel in rels if rel in recent}
        path = self.index.path
        if path is None or not path.exists():
            return have
        return have | set(self.index.hashes(rels))

    def written(self, store: WikiStore, written: list[str] | None) -> None:
        """A section of this process wrote `written` (None: paths not known): the index takes them now, so that a search of any process
        finds them without writing. Nothing when the index was never built whole (its build lists the wiki once more after it marks the
        file built); then, if this process searched it meanwhile, the notes are kept for its searches until it is (`_building`). Takes
        only the index's lock."""
        if written is not None and self._recent is not None:
            self._keep_recent(store, written)
        path = self.index.path
        if path is None or not path.exists():
            return
        if written is None:
            self.index.sync(store, self._entry, build=False)
        else:
            self.index.update(store, written, self._entry)

    def forget(self, store: WikiStore, wait: float | None) -> bool:
        """After a purge: the index takes the notes that went out of its file (their rows zeroed), its WAL is cut to nothing, its `.bad`
        files go; the vectors of texts no longer in the wiki go too (the note purged among them: a vector is derived from its text), and
        their rollback journal is cut; the texts kept for the exact expressions go. `wait`: the most it waits in all, for the locks of the
        index and of the vectors and for the readers of the index's WAL (a purge's budget); None (the filer): the locks as long as they
        take, the readers not at all. Whether all of it was done (`SearchIndex.forget`); when a lock did not come in time, the vectors are
        left to the next look too."""
        end = None if wait is None else time.monotonic() + wait

        def left() -> float | None:
            return None if end is None else max(0.0, end - time.monotonic())

        keep: set[str] | None = None
        if not self._lock.acquire(timeout=-1 if wait is None else wait):  # a search of this process holds it (its embedder)
            return False
        try:
            path = self.index.path
            vectors = self.vectors is not None and self.vectors.path.exists()
            if (path is None or not path.exists()) and not vectors:  # never searched: neither holds anything to forget
                done = True
            else:
                with self.index.held(left()) as held:
                    done = held and self.index.forget(store, self._entry, left())
                    if vectors and held and (done or end is None):
                        keep = {self._key(h) for h in self.index.hashes().values()}
            self._kept.clear()  # no text of a note purged stays in the process
            if self._recent:  # nor what a note this process wrote while the file was being built held: read again as it is on disk now
                self._keep_recent(store, list(self._recent))
        finally:
            self._lock.release()
        if self.vectors is not None and (done or end is None):
            done = self.vectors.truncate_journal(keep, left()) and done
        return done

    def close(self) -> None:
        """Stop the build this process runs in the background (what its lots committed stays: the next search goes on from there), also
        one that marked the file complete and still closes it, and wait for its thread, so that no connection of its stays open; then let
        go of the notes kept meanwhile and of the index file."""
        from llmw2.searchindex import BUILD_WINDOW

        build, self._build = self._build, None
        if build is not None:
            build.stop(BUILD_WINDOW)  # it stops at its next read: no longer than a search would wait for it
        with self._recent_lock:
            self._recent = None
        self.index.close()

    def complete(self, store: WikiStore) -> None:
        """Return once the index file is built whole (`ready`), however long that takes: the step to run before a wiki is opened to its
        users. It is the build in the background (`Build`: its lease, its lots), never a second one: this process starts it when no
        process of the machine builds the file, or waits on the lease of the one that does, and goes on from its lots if that one stops
        (the lease let go of, its lots stay). The index's lock is held only for a look at a time: the searches of this process go on
        meanwhile, partial as ever. When the build in the background cannot run here (`_background`), the file is built by a sync, as
        the searches then do, and made complete as a build in the background ends (`SearchIndex.seal`). `OSError` when the file cannot
        be used, so that the index is kept in memory only: nothing would be on disk for the other processes."""
        from llmw2.searchindex import BUILD_WINDOW, wait_build

        while True:
            with self._lock:
                if not self._building(store, time.monotonic_ns()):  # the end of its wait is now: it starts the build or finds it, no more
                    if not self._background:
                        self.index.sync(store, self._entry)
                        if not self.index.in_memory:
                            self.index.seal(store, self._entry)
                    if self.index.in_memory:
                        raise OSError(f"the search index cannot be written at {self.index.path}: it is kept in memory only (see the log)")
                    return
                build = self._build
            path = self.index.path
            if build is not None:
                build.wait(BUILD_WINDOW)
            elif path is not None:  # another process builds it: its lease is let go of when it ends, or when it dies
                wait_build(path, time.monotonic_ns() + int(BUILD_WINDOW * 1e9))

    def _building(self, store: WikiStore, until: int | None = None) -> bool:
        """Whether the index file is being built (not built whole yet): the search then reads what the build's lots committed (they are
        durable), with the notes this process wrote since (`_recent`, from then on), and says it is partial. Starts the build (`Build`)
        when no process of the machine builds it. Every search waits for the build until `BUILD_WINDOW` after the build began, whichever
        process runs it (the time is in its lease), so a small wiki is answered whole, as before; past that, or when the lease does not
        say when the build began, it answers at once. `until` (`time.monotonic_ns`): the end of the wait of this search, `BUILD_WINDOW`
        after the search began (`Wiki.search`, once the wiki is open; None: from now, as each search of `ask`), so that one that began
        before the build (in the journal, the lock or the lease) waits no longer than that from its own start; it is lowered once the
        search waited for a build that ended without the file whole (one cut short: the next one is not waited for longer). Never waits
        for the write lock of the file."""
        from llmw2.searchindex import BUILD_WINDOW, Build, build_began, wait_build

        index = self.index
        if not self._background or index.ready():
            if self._recent is not None:
                with self._recent_lock:
                    self._recent = None
            if self._build is not None and self._build.finished:  # one that marked the file complete and still closes it stays, for `close`
                self._build = None
            return False
        build = self._build
        if build is not None and build.finished:
            self._build = None
            if build.failed:  # the file cannot be built in the background: the searches build it as before (or keep one in memory)
                self._background = False
                return False
            build = None  # it ended and another process took the file back since: build again
        window = int(BUILD_WINDOW * 1e9)
        until = time.monotonic_ns() + window if until is None else until
        if build is None and index.path is not None:
            build = Build(index.path, store, self._entry)
            try:
                started = build.start()
            except OSError:  # no lease can be made where the file goes (a file in place of the folder): the searches build it as before
                self._background = False
                return False
            if started:
                self._build = build
            else:  # another process builds it: this one waits for it within the same window, and tries again at its next search
                build = None
                began = build_began(index.path)
                if began is not None:
                    end = min(began + window, until)
                    if wait_build(index.path, end):
                        return self._building(store, end)
        if build is not None:  # this process builds it
            end = min(build.began + window, until)
            if build.wait(max(0.0, (end - time.monotonic_ns()) / 1e9)) and (build.failed or index.ready()):
                return self._building(store, end)
        if self._recent is None:
            with self._recent_lock:
                self._recent = {}
        return True

    def _keep_recent(self, store: WikiStore, written: Sequence[str]) -> None:
        """Keep the notes among `written` as they are on disk now (None for one gone), for the searches made until the file is built."""
        from llmw2.searchindex import unpack_fields

        got: dict[str, tuple[Pending, str, Any] | None] = {}
        for rel in dict.fromkeys(written):
            if not store.is_note_path(rel):
                continue
            path = store.root / rel
            try:
                st = path.stat()
                entry = self._entry(rel, str(path), (st.st_mtime_ns, st.st_size, st.st_ino))
            except OSError:
                entry = None
            if entry is None:
                got[rel] = None
                continue
            text, title, summary, fields, _ = entry
            got[rel] = ((rel, title, summary, Counter(lexical.words(text))), _hash(text), unpack_fields(fields))
        with self._recent_lock:
            if self._recent is not None:
                self._recent.update(got)

    def _find(
        self,
        store: WikiStore,
        query: str,
        k: int,
        where: dict[str, Any] | None,
        pending: Sequence[Pending] | Callable[[bool], Sequence[Pending]],
        began: int,
        allow: Callable[[str], bool] | None,
        *,
        words_only: bool = False,
    ) -> Found:
        self._root = store.root
        exact = exact_expressions(query)
        index = self.index
        from llmw2.searchindex import BUILD_WINDOW

        building = self._building(store, began + int(BUILD_WINDOW * 1e9))
        with self._recent_lock:
            recent = dict(self._recent or {}) if building else {}

        use_embedder = self.embedder is not None and not words_only
        pool = max(k, EXACT_POOL)
        if use_embedder and self.fusion == "rrf":  # the fusion reads further down the list by words
            pool = max(pool, RRF_DEPTH)
        # with `allow`, the notes wanted of the list by words: the pool only when an embedder or an exact expression reads that far
        wanted = pool if use_embedder or exact else k

        # one run: a damaged file found by a step starts them all again
        def words() -> tuple[list[tuple[str, float]], list[float], dict[str, str], list[str], list[Pending]]:
            index.sync(store, self._entry, wait=False, build=not building)  # while it is built: what its lots committed, no listing
            queue = pending(building) if callable(pending) else pending  # asked once the file is synced: which notes of the entries it has
            mine: list[Pending] = []
            shadow: set[str] = set()
            if recent:  # a note written since is taken as it is now, in place of the file's row; one the file holds as it is, from the file
                held = index.hashes(list(recent))
                for rel, entry in recent.items():
                    if entry is None or held.get(rel) != entry[1]:
                        shadow.add(rel)
                        if entry is not None and (not where or fields_match(entry[2], where)) and (allow is None or allow(rel)):
                            mine.append(entry[0])
            extra = [*mine, *queue]
            # with `allow`, a deeper list, and deeper again while too many of its notes are left out: asking for the whole ranking
            # at once would sort every match at every search
            depth = pool if allow is None else 4 * pool
            while True:
                ranked, others = index.scored(query, depth + len(shadow), where, [p[3] for p in extra])
                whole = len(ranked) < depth + len(shadow)
                ranked = [(rel, s) for rel, s in ranked if rel not in shadow]
                if allow is None:
                    ranked = ranked[:pool]
                    break
                kept = list(itertools.islice((pair for pair in ranked if allow(pair[0])), wanted))
                if len(kept) >= wanted or whole:
                    ranked = kept
                    break
                depth *= 8
            if not use_embedder:
                return ranked, others, index.hashes([rel for rel, _ in ranked]) if exact else {}, [], extra
            hashes = index.hashes()
            for rel in shadow:
                hashes.pop(rel, None)
            return ranked, others, hashes, [rel for rel in index.rels(where) if rel in hashes], extra  # a note taken away meanwhile goes

        ranked, others, hashes, rels, extra = index.run(words, reading=True)
        by_words = [rel for rel, _ in ranked]
        by_meaning: list[str] = []
        if use_embedder and rels:  # out of the index's lock: a writer does not wait for the embedder
            by_meaning = self._by_meaning(
                query,
                rels,
                hashes,
                lambda rel: _embedded_with_hash(self._read(rel)),
                set(hashes.values()),
                self._want(k) if allow is None else len(rels),  # the whole order: `allow` may leave out any of the nearest
            )
            if allow is not None:
                by_meaning = list(itertools.islice(filter(allow, by_meaning), self._want(k)))
        picked = self._order_of(k, by_words, by_meaning)
        if exact:  # the notes that hold what the query quotes come first, in the order they had
            wide = self._order_of(max(k, EXACT_POOL), by_words, by_meaning)
            read = picked + [rel for rel in wide if rel not in picked]
            texts = {rel: text for rel in read[: max(k, EXACT_POOL)] if (text := self._text_for(rel, hashes.get(rel))) is not None}
            exact = [e for e in exact if sum(e.lower() in t for t in texts.values()) <= EXACT_COMMON]
            if exact:
                read = read[: max(k, EXACT_POOL)]
                hit = [rel for rel in read if any(e.lower() in texts.get(rel, "") for e in exact)]
                picked = hit + [rel for rel in read if rel not in hit]
        picked = picked[:k]
        meta = index.meta(picked)
        found = [(rel, *meta[rel]) for rel in picked if rel in meta]  # a note taken away since is left out
        if building:  # the file holds notes gone by hand since their lot: left out (a look at each hit's file)
            found = [hit for hit in found if (store.root / hit[0]).is_file()]
        out = Found(found)
        if extra:
            score = dict(ranked)
            waiting = sorted((j for j, s in enumerate(others) if s > 0), key=lambda j: -others[j])
            out = Found()
            for item in found:
                while waiting and others[waiting[0]] > score.get(item[0], 0.0):
                    e = extra[waiting.pop(0)]
                    out.append((e[0], e[1], e[2]))
                out.append(item)
            out += [(extra[j][0], extra[j][1], extra[j][2]) for j in waiting]
            out = Found(out[:k])
        if building:
            from llmw2.searchindex import progress

            out.partial = Partial(len(index), progress(index.path)[1] if index.path is not None else 0)
        out.words_alone = bool(rels and self.embedder_error)  # with no note to rank it was not asked
        return out

    def _order_of(self, n: int, by_words: list[str], by_meaning: list[str]) -> list[str]:
        if not by_meaning:  # no embedder, or one that does not answer
            return by_words[:n]
        if self.fusion == "rrf":
            fused = _fused(by_words, by_meaning, max(RRF_DEPTH, n))  # a search of more than RRF_DEPTH reads as far as it asks
            return _primed(fused, by_words, by_meaning, n)
        picked = by_meaning[: max(n - 1, 0)]
        if by_words and by_words[0] not in picked:
            picked.append(by_words[0])
        picked += [rel for rel in by_meaning if rel not in picked][: n - len(picked)]
        return picked[:n]

    def _kept_note_text(self, note: Note, text_hash: str) -> str:
        text = self._kept.pop(text_hash, None) or _text_of(note).lower()
        self._kept[text_hash] = text
        if len(self._kept) > EXACT_KEPT:
            del self._kept[next(iter(self._kept))]
        return text

    def _text_for(self, rel: str, text_hash: str | None) -> str | None:
        """The text of a candidate in lower case: kept from an earlier search when the index holds the hash of a text kept (the
        text the index took for the note), else read from its file; None for a note another process took away since the index
        was synced. At most `EXACT_KEPT` texts are kept, the least recently used go first."""
        text = self._kept.pop(text_hash, None) if text_hash is not None else None
        if text is None:
            try:
                note_text = _text_of(self._read(rel))
            except OSError:
                return None
            text, text_hash = note_text.lower(), _hash(note_text)
            self._kept.pop(text_hash, None)
        assert text_hash is not None
        self._kept[text_hash] = text
        if len(self._kept) > EXACT_KEPT:
            del self._kept[next(iter(self._kept))]
        return text

    def _read(self, rel: str) -> Note:
        path = self._root / rel
        doc = OKFDocument.read(path)
        return Note(path, rel, doc.frontmatter, doc.body)

    def _entry(self, rel: str, path: str, stamp: tuple[int, int, int]) -> tuple[str, str, str, str, str] | None:
        """What the index takes of a note's file: (text, title, summary, `fields` as JSON, what it links to and cites as JSON); None for a
        file that is not a note."""
        try:
            doc = OKFDocument.read(Path(path))
        except OKFDocumentError as e:
            log.warning("skipping %s: %s", rel, e)
            return None
        from llmw2.searchindex import pack_fields, pack_links

        note = Note(Path(path), rel, doc.frontmatter, doc.body, stamp=stamp)
        fields = pack_fields(note.frontmatter.get("fields"))
        return _text_of(note), note.title, note.summary, fields, pack_links(note.body, rel, note.frontmatter)

    def _sync(self, notes: list[Note]) -> dict[str, str]:
        """Bring the index to `notes`: a note that is new or whose text changed is indexed (its old words go), a note that is no
        longer there is taken out; the rest is left alone. A note whose file has the stamp it had when it was read, and is not
        too recent to trust it (a file written within `RACY_NS` may change again unseen), is not read again. Returns the hash of
        the text of every note of `notes`."""
        hashes: dict[str, str] = {}
        now = time.time_ns()
        for note in notes:
            seen = self._seen.get(note.rel)
            stamp = note.stamp
            if seen is not None and stamp is not None and seen[0] == stamp and now - stamp[0] > RACY_NS:
                hashes[note.rel] = seen[1]
                continue
            text = _text_of(note)
            digest = _hash(text)
            hashes[note.rel] = digest
            if seen is None or seen[1] != digest or note.rel not in self._index:
                self._index.add(note.rel, Counter(lexical.words(text)))
            # read within RACY_NS of its time, a file may be written again with the same time and size: read it again next time
            self._seen[note.rel] = (stamp if stamp is not None and stamp[0] < now - RACY_NS else None, digest)
        if len(self._seen) > len(hashes):  # a note deleted, moved away or forgotten leaves the results at once
            for rel in [rel for rel in self._seen if rel not in hashes]:
                del self._seen[rel]
                self._index.remove(rel)
        return hashes

    def _key(self, text_hash: str) -> str:
        """The key of a note's vector in the cache: its text's hash, and the model's name when there is one, and the document prefix
        when there is one (the vector of a text embedded with another prefix is not reused)."""
        if self.document_prefix:
            return _hash(f"{self.model}\0{text_hash}\0{self.document_prefix}")
        return _hash(f"{self.model}\0{text_hash}") if self.model else text_hash

    def _keys_of(self, rels: list[str], hashes: dict[str, str], every: int) -> dict[str, str]:
        """The key of the vector of each of `rels` (`_key`), from those of the last searches while the model and the document prefix
        stay the same: a hash of each note at every search costs more than the cosines, at tens of thousands of notes. `every`: how
        many notes the wiki has (the keys kept for notes gone are dropped past twice as many)."""
        tag = (self.model, self.document_prefix)
        if self._known_keys[0] != tag or len(self._known_keys[1]) > 2 * every + 1024:  # another model, or keys of notes gone
            self._known_keys = (tag, {})
        known = self._known_keys[1]
        keys: dict[str, str] = {}
        for rel in rels:
            text_hash = hashes[rel]
            key = known.get(text_hash)
            if key is None:
                key = known[text_hash] = self._key(text_hash)
            keys[rel] = key
        return keys

    def _want(self, k: int) -> int:
        """How many of the notes nearest by meaning a search of `k` can use (`_order_of`: the slots and the exact expressions read
        the first `max(k, EXACT_POOL)`, the fusion "rrf" the first `RRF_DEPTH`)."""
        return max(k, EXACT_POOL, RRF_DEPTH if self.fusion == "rrf" else 0)

    def _by_meaning(
        self,
        query: str,
        rels: list[str],
        hashes: dict[str, str],
        embed_text: Callable[[str], tuple[str, str]],
        keep: set[str],
        want: int,
    ) -> list[str]:
        """`_nearest`, or no note when the embedder fails: the search goes on by words alone, and so do those of the next
        `EMBEDDER_REST` seconds, which do not wait for it. The notes that have no vector meanwhile get it at the first search it answers."""
        if time.monotonic() < self._rest_until:
            return []
        try:
            near = self._nearest(query, rels, hashes, embed_text, keep, want)
        except ModelError as e:
            log.warning("%s: %s", WORDS_ALONE, e)
            self.embedder_error, self._rest_until = str(e), time.monotonic() + EMBEDDER_REST
            return []
        self.embedder_error = ""
        return near

    def _nearest(
        self,
        query: str,
        rels: list[str],
        hashes: dict[str, str],
        embed_text: Callable[[str], tuple[str, str]],
        keep: set[str],
        want: int,
    ) -> list[str]:
        """The `want` notes of `rels` nearest to the query by meaning, the nearest first (at the same cosine, in the order of
        `rels`). `hashes`: the hash of each note's text; `embed_text`: for a note without a vector, the text to embed and the hash
        of the note's text, both from one read (a file that changed since the index was synced is stored under the hash of what was
        embedded); `keep`: the hashes of every note of the wiki (the cache drops the vectors of the rest)."""
        asked = _unit(self._embed([self.query_prefix + query])[0])
        size = len(asked)
        if self._held is None:
            np = numpy_or_none()
            self._held = _Matrix(np) if np is not None else _Vectors()
        keys = self._keys_of(rels, hashes, len(keep))
        wanted = list(dict.fromkeys(keys.values()))
        have = self._held.have(wanted, size)
        missing = [h for h in wanted if h not in have]
        if missing and self.vectors is not None:
            have |= self._held.load(self.vectors, missing, size)
        todo: dict[str, list[str]] = {}  # the notes with one text share a vector: one of them is read, the next if it cannot be
        for rel in rels if len(have) < len(wanted) else ():
            if keys[rel] not in have:
                todo.setdefault(keys[rel], []).append(rel)
        fresh: dict[str, array[float]] = {}
        pairs = list(todo.items())
        for i in range(0, len(pairs), EMBED_BATCH):
            texts: list[tuple[str, str]] = []
            readable: list[str] = []
            for _, same in pairs[i : i + EMBED_BATCH]:
                for rel in same:
                    try:
                        texts.append(embed_text(rel))
                        readable.append(rel)
                        break
                    except OSError:  # a note another process took away since the index was synced
                        continue
            if not readable:
                continue
            vectors = self._embed([self.document_prefix + text for text, _ in texts])
            for rel, (_, digest), v in zip(readable, texts, vectors, strict=True):
                keys[rel] = self._key(digest)  # the key follows the text that was embedded, never the one seen before
                fresh[keys[rel]] = _unit(v)
        if fresh and self.vectors is not None:
            self.vectors.put(fresh, {self._key(h) for h in keep} | set(fresh))
        self._held.hold(have, fresh, size)  # the vectors of this search's notes, and no other
        return self._held.ranked(asked, rels, keys, want)  # a note with no vector is left out

    def embed_notes(self, store: WikiStore) -> int:
        """Embed every note of the index whose vector the file does not have, and store the vectors (`Wiki.build_index`), in the
        batches the first search would make (the notes in the order of the tree): that search then embeds its query alone. The lock of
        the searches is held a batch at a time: a search of this process waits for one batch at most (and one that embeds what is
        missing meanwhile leaves it out of the batches that follow, and keeps what it made). The vectors of texts no note has any more go
        before the first batch. How many notes were embedded; none without an embedder or without the file of vectors."""
        if self.embedder is None or self.vectors is None:
            return 0
        index = self.index

        def look() -> tuple[dict[str, str], list[str]]:  # as a search reads them: the index brought to the files, then its notes
            index.sync(store, self._entry)
            hashes = index.hashes()
            return hashes, [rel for rel in index.rels() if rel in hashes]

        with self._lock, index.looked():
            self._root = store.root
            hashes, rels = index.run(look)
            keys = self._keys_of(rels, hashes, len(hashes))
            have = self.vectors.held(list(dict.fromkeys(keys.values())))
            todo: dict[str, list[str]] = {}  # as `_by_meaning`: the notes with one text share a vector
            for rel in rels:
                if keys[rel] not in have:
                    todo.setdefault(keys[rel], []).append(rel)
            if todo:  # the vectors no note of the index names go now, under the lock they were worked out with; the batches drop
                # nothing, so that a note changed and embedded by a search between two of them keeps its vector
                self.vectors.put({}, {self._key(h) for h in hashes.values()})
        done = 0
        pairs = list(todo.items())
        for i in range(0, len(pairs), EMBED_BATCH):
            with self._lock:  # let go of between the batches: the searches of this process go on meanwhile
                batch = pairs[i : i + EMBED_BATCH]
                held = self.vectors.held([key for key, _ in batch])  # a search of this process may have embedded them since
                texts: list[tuple[str, str]] = []
                for key, same in batch:
                    for rel in same if key not in held else ():
                        try:
                            texts.append(_embedded_with_hash(self._read(rel)))
                            break
                        except OSError:  # a note another process took away since the index was synced
                            continue
                if not texts:
                    continue
                vectors = self._embed([self.document_prefix + text for text, _ in texts])
                fresh = {self._key(digest): _unit(v) for (_, digest), v in zip(texts, vectors, strict=True)}
                self.vectors.put(fresh, None)  # each batch kept as it is made: a stop loses only the batch being embedded
                self.embedder_error, self._rest_until = "", 0.0
                done += len(texts)
        return done

    def _seen_hashes(self, notes: list[Note]) -> list[str]:
        """The hash of the text of each of `notes`, as the last `_sync` saw them."""
        return [self._seen[n.rel][1] for n in notes if n.rel in self._seen]

    def _embed(self, texts: list[str]) -> Sequence[Sequence[float]]:
        assert self.embedder is not None
        vectors = self.embedder(texts)
        if len(vectors) != len(texts):
            raise ConfigError(f"the embedder returned {len(vectors)} vectors for {len(texts)} texts")
        return vectors
