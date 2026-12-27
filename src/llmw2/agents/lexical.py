# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""BM25 ranking by words, in code: no model call. Used where a classifier request cannot hold every option."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import hashlib
import heapq
import importlib
import math
import re
import threading
from array import array
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

_WORD = re.compile(r"[^\W_]{3,}|\d+(?:[.,]\d+)*")
_WORD_ASCII = re.compile(r"[a-z0-9]{3,}|[0-9]+(?:[.,][0-9]+)*")
K1, B = 1.2, 0.75  # BM25's parameters: how fast a word's count stops adding, and how much a document's length weighs
_NUMPY: Any = None


def _numpy() -> Any:
    global _NUMPY
    if _NUMPY is None:
        try:
            _NUMPY = importlib.import_module("numpy")
        except ImportError:
            _NUMPY = False
    return _NUMPY or None


def words(text: str) -> list[str]:
    """Lowercased words of three letters or more, and numbers."""
    if text.isascii():
        return _WORD_ASCII.findall(text.lower())
    return [w.lower() for w in _WORD.findall(text)]


_FUNCTION_WORDS = {
    "Italian": "il lo la gli le un una di che e è non per con del della dei delle nel nella sono come più anche questo questa si al alla "
    "ha hanno essere loro suo sua ma se nei sul sulla sui degli dello dalla dal dai dalle perché quando può tra fra già ancora molto "
    "cui quello quella questi queste ogni solo ho ha abbiamo siamo era fatto fare da in a o i ed ad "
    "ci vi mi ti lei lui noi voi sua suoi nostro nostra",
    "English": "the of and to in is that for it with as was on are by this be from at or an have not which they their has but",
    "French": "le la les des du de un une et est que qui dans pour pas sur au aux avec ce cette sont par plus ou mais nous vous il elle "
    "être ont",
    "German": "der die das und ist nicht ein eine von zu mit den dem des auf für im sich auch als es an werden aus er sie wir bei nach",
    "Spanish": "el la los las de del y que en un una es por con para no se su al lo como más pero sus le ha son está también",
    "Portuguese": "os as de do da dos das e que em um uma é por com para não se seu sua ao como mais mas são também foi tem",
}
_FUNCTION_SETS = {name: frozenset(text.split()) for name, text in _FUNCTION_WORDS.items()}
_LANGUAGE_CHARS = 20_000
MIN_HITS = 2
_LETTERS = re.compile(r"[^\W\d_]+")
_ADDRESS = re.compile(r"(?<!\S)\S+@\S+|(?:https?://|www\.)\S+")  # "com" of an address is not Portuguese


def language_of(text: str) -> str | None:
    """The language of `text` (English name) from its function words over the first 20000 characters: Italian, English,
    French, German, Spanish or Portuguese. None unless the best has at least `MIN_HITS` hits and over 1.3 times every other's."""
    return language_in(Counter(_LETTERS.findall(_ADDRESS.sub(" ", text[:_LANGUAGE_CHARS]).lower())))


def language_in(words: Mapping[str, int]) -> str | None:
    """`language_of` a text whose words were counted (word -> times)."""
    scores = sorted(((sum(words[w] for w in fw & words.keys()), name) for name, fw in _FUNCTION_SETS.items()), reverse=True)
    (best, name), (second, _) = scores[0], scores[1]
    return name if best >= MIN_HITS and best > 1.3 * second else None


def idf(n: int, found: int) -> float:
    """BM25's weight of a word that `found` of `n` documents hold."""
    return math.log(1 + (n - found + 0.5) / (found + 0.5))


def term(idf: float, f: Any, length: Any, avg: float) -> Any:
    """What a word of weight `idf` (`lexical.idf`), found `f` times in a document of `length` words, adds to its BM25 score, `avg` the
    average length of the documents ranked: the one place that writes BM25, which `Bm25` and `passageindex.PassageIndex.best` sum. `f` and
    `length` can be numpy arrays."""
    return idf * f * (K1 + 1) / (f + K1 * (1 - B + B * length / avg))


class Bm25:
    """BM25 over documents whose words were counted once (`counts`: key -> word -> times), so a query reads only the
    postings of its own words and no text is tokenized again.

    Documents can be added and removed one at a time (`add`, `remove`): a change to one document costs its own words, not the
    index. A query ranks the documents of any set of keys (`keys`, default all of them) as an index of just those documents
    would: the document count, the word frequencies across documents and the average length are those of the set. Lengths are
    summed as integers, so the scores do not depend on the order in which documents were added or removed."""

    def __init__(self, counts: dict[str, Counter[str]] | None = None) -> None:
        self.length: dict[str, int] = {}  # key -> number of words
        self.total = 0  # the sum of the lengths
        self.postings: dict[str, array[int]] = {}  # word -> slot indices of documents that hold it
        self._counts: dict[str, array[int]] = {}  # word -> times in each document of `postings[word]`
        self._words: dict[str, tuple[str, ...]] = {}  # key -> its distinct words, to take it out (a tuple: the collector does not track it)
        self._idx: dict[str, int] = {}  # key -> slot index
        self._len: array[int] = array("I")  # slot index -> number of words
        self._free: list[int] = []  # freed slot indices
        for key, c in (counts or {}).items():
            self.add(key, c)

    def __len__(self) -> int:
        return len(self.length)

    def __contains__(self, key: str) -> bool:
        return key in self.length

    @property
    def keys(self) -> list[str]:
        return list(self.length)

    def add(self, key: str, counts: Counter[str]) -> None:
        """Index a document; one already there under this key is replaced."""
        if key in self.length:
            self.remove(key)
        size = sum(counts.values())
        self.length[key] = size
        self.total += size
        self._words[key] = tuple(counts)
        if self._free:
            idx = self._free.pop()
            self._len[idx] = size
        else:
            idx = len(self._len)
            self._len.append(size)
        self._idx[key] = idx
        for w, f in counts.items():
            if (docs := self.postings.get(w)) is None:
                self.postings[w], self._counts[w] = array("I", (idx,)), array("I", (f,))
            else:
                docs.append(idx)
                self._counts[w].append(f)

    def remove(self, key: str) -> None:
        """Take a document out (nothing if it is not there)."""
        size = self.length.pop(key, None)
        if size is None:
            return
        self.total -= size
        idx = self._idx.pop(key)
        self._len[idx] = 0
        self._free.append(idx)
        for w in self._words.pop(key):
            docs, cnts = self.postings[w], self._counts[w]
            if len(docs) == 1:
                del self.postings[w], self._counts[w]
            else:
                pos = docs.index(idx)
                docs[pos], cnts[pos] = docs[-1], cnts[-1]
                docs.pop()
                cnts.pop()

    def _totals(self, qwords: dict[str, None], keys: Sequence[str]) -> Any:
        """BM25 totals by slot for `qwords` over `keys` (numpy array or list of floats); slots outside `keys` stay 0.0."""
        n = len(keys)
        subset, size = (None, self.total) if n == len(self.length) else (set(keys), sum(self.length[k] for k in keys))
        avg = (size / n if n else 1.0) or 1.0
        slot_n, postings, pcounts = len(self._len), self.postings, self._counts
        if (np := _numpy()) is not None:
            dtype = np.dtype(f"u{self._len.itemsize}")
            lengths = np.frombuffer(self._len, dtype=dtype)
            keep = None
            if subset is not None:
                keep = np.zeros(slot_n, dtype=bool)
                keep[np.fromiter((self._idx[k] for k in subset), dtype=np.intp, count=len(subset))] = True
            total = np.zeros(slot_n, dtype=np.float64)
            for w in qwords:
                if (docs_arr := postings.get(w)) is None:
                    continue
                docs, cnts = np.frombuffer(docs_arr, dtype=dtype), np.frombuffer(pcounts[w], dtype=dtype)
                if keep is not None:
                    mine = keep[docs]
                    docs, cnts = docs[mine], cnts[mine]
                if len(docs):
                    total[docs] += term(idf(n, len(docs)), cnts, lengths[docs], avg)
            return total
        keep_py = None if subset is None else {self._idx[k] for k in subset}
        total_py = [0.0] * slot_n
        for w in qwords:
            if (docs_py := postings.get(w)) is None:
                continue
            found = [(i, f) for i, f in zip(docs_py, pcounts[w], strict=True) if keep_py is None or i in keep_py]
            if found:
                weight = idf(n, len(found))
                for i, f in found:
                    total_py[i] += term(weight, f, self._len[i], avg)
        return total_py

    def scores(self, query: str, keys: Sequence[str] | None = None) -> dict[str, float]:
        """The score of every key of `keys` (all the documents, in the order they were added, by default), 0.0 for one with
        none of the query's words. Every key must be indexed."""
        keys = list(self.length) if keys is None else keys
        if not keys or not (qwords := dict.fromkeys(words(query))):  # query order: a set's changes with the process, and the last bits
            return dict.fromkeys(keys, 0.0)
        total = self._totals(qwords, keys)
        vals = total if isinstance(total, list) else total.tolist()
        return {k: vals[self._idx[k]] for k in keys}

    def top_positive(self, query: str, limit: int, keys: Sequence[str] | None = None) -> list[str]:
        """Up to `limit` keys with score > 0, best match first; ties keep the order of `keys`."""
        keys = list(self.length) if keys is None else keys
        if not keys or limit <= 0 or not (qwords := dict.fromkeys(words(query))):
            return []
        total = self._totals(qwords, keys)
        if isinstance(total, list):
            pos = [v for v in total if v > 0.0]
            floor = heapq.nlargest(limit, pos)[-1] if len(pos) > limit else (min(pos) if pos else 0.0)
        else:
            pos_np = total[total > 0.0]
            m = len(pos_np)
            floor = float(_numpy().partition(pos_np, m - limit)[m - limit]) if m > limit else (float(pos_np.min()) if m else 0.0)
            total = total.tolist()
        if not floor:
            return []
        return sorted((k for k in keys if total[self._idx[k]] >= floor), key=lambda k: -total[self._idx[k]])[:limit]

    def rank(self, query: str, keys: Sequence[str] | None = None) -> list[str]:
        """The keys, best match first; ties keep the order of the keys."""
        keys = list(self.length) if keys is None else list(keys)
        scores = self.scores(query, keys)
        return sorted(keys, key=lambda key: -scores[key])


class Bm25Cache:
    """Thread-safe incremental `Bm25` over `key -> text` mappings: re-counts only documents whose text changed, with the exact
    scores and order of a fresh `Bm25`."""

    def __init__(self) -> None:
        self._bm25 = Bm25()
        self._digests: dict[str, bytes] = {}
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._bm25)

    def _prune(self, live: Collection[str]) -> None:
        if not self._digests:
            return
        if not live:
            self._bm25 = Bm25()
            self._digests.clear()
            return
        for key in [k for k in self._digests if k not in live]:
            del self._digests[key]
            self._bm25.remove(key)

    def drop(self, keys: Iterable[str]) -> None:
        with self._lock:
            for key in keys:
                if self._digests.pop(key, None) is not None:
                    self._bm25.remove(key)

    def prune(self, live: Collection[str]) -> None:
        with self._lock:
            self._prune(live)

    def rank(self, query: str, docs: Mapping[str, str], *, prune: bool = True) -> list[str]:
        """Keys of `docs`, best match first; ties keep `docs` order (`prune=False` keeps other cached keys)."""
        with self._lock:
            if prune:
                self._prune(docs)
            for key, text in docs.items():
                digest = hashlib.sha256(text.encode("utf-8")).digest()
                if self._digests.get(key) != digest:
                    self._bm25.add(key, Counter(words(text)))
                    self._digests[key] = digest
            return self._bm25.rank(query, list(docs))


def rank(query: str, docs: dict[str, str]) -> list[str]:
    """The keys of `docs`, best BM25 match for `query` first; ties keep the order of `docs`."""
    return Bm25({key: Counter(words(text)) for key, text in docs.items()}).rank(query)
