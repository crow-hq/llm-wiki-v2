# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The search by meaning with numpy (`llmwiki2[fast]`) gives what it gives in Python: the same notes in the same order, ties
and vectors of another size included, as the vectors held change; without numpy it scores in Python."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import hashlib
import json
import random
from array import array
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2 import search as S
from llmw2 import searchindex as si
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import FakeLLM


def unit(values: list[float]) -> array[float]:
    return S._unit(values)


def vector(rnd: random.Random, size: int) -> array[float]:
    return unit([rnd.gauss(0, 1) for _ in range(size)])


def test_without_numpy_the_vectors_are_scored_in_python(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> None:
        raise ImportError(name)

    monkeypatch.setattr(S, "_NUMPY", None)
    monkeypatch.setattr(S.importlib, "import_module", missing)
    assert S.numpy_or_none() is None and S._NUMPY is False
    search = S.NoteSearch(None, lambda texts: [[1.0, 0.0] for _ in texts])
    search._by_meaning("q", [], {}, lambda rel: ("", ""), set(), 16)
    assert isinstance(search._held, S._Vectors)


np = pytest.importorskip("numpy")


@pytest.mark.parametrize("size", [3, 64, 384])
def test_the_matrix_ranks_as_python_does(size: int) -> None:
    rnd = random.Random(size)
    python, matrix = S._Vectors(), S._Matrix(np)
    held: dict[str, array[float]] = {}
    for step in range(6):
        keys = [f"k{step}-{i}" for i in range(rnd.randint(50, 400))] + [k for k in held if rnd.random() < 0.6]
        added = {k: vector(rnd, size) for k in keys if k not in held}
        for k in rnd.sample(sorted(added), min(5, len(added))):  # copies: the same vector under two keys, a tie
            added[k + "-copy"] = added[k]
            keys.append(k + "-copy")
        if step == 3:
            added["odd"] = vector(rnd, size + 1)  # a vector of another size scores 0, as `_cosine` gives it
            keys.append("odd")
        kept = {k for k in keys if k in held and len(held[k]) == size}
        for store in (python, matrix):
            assert store.have(keys, size) == kept
            store.hold(kept, added, size)
        held = {k: held[k] for k in kept} | added
        rels = [f"note-{k}" for k in keys]
        rnd.shuffle(rels)
        by_key = {rel: rel[5:] for rel in rels}
        for _ in range(5):
            asked = vector(rnd, size)
            for want in (1, 16, 100, len(rels), len(rels) + 5):
                assert matrix.ranked(asked, rels, by_key, want) == python.ranked(asked, rels, by_key, want)
            asked = held[rnd.choice(sorted(k for k in kept | set(added) if k != "odd"))]  # a query that is a note: cosine 1
            assert matrix.ranked(asked, rels, by_key, 16) == python.ranked(asked, rels, by_key, 16)


def test_the_matrix_ranks_close_cosines_ties_and_odd_sizes_as_python_does() -> None:
    rnd = random.Random(3)
    base = unit([rnd.gauss(0, 1) * 10 ** rnd.uniform(-3, 1) for _ in range(64)])
    # a query whose parts come in equal pairs: a vector with some pairs swapped has the same cosine in exact arithmetic, and sums
    # that differ in their last bits (or not), in Python and in numpy alike
    flat = unit([x for x in (rnd.gauss(0, 1) * 10 ** rnd.uniform(-3, 1) for _ in range(32)) for _ in (0, 1)])
    vectors = {"same-a": base, "same-b": base}
    for i in range(60):
        v = list(base)
        for k in range(32):
            if rnd.random() < 0.5:
                v[2 * k], v[2 * k + 1] = v[2 * k + 1], v[2 * k]
        vectors[f"swapped-{i}"] = array("f", v)
    vectors |= {f"far-{i}": vector(rnd, 64) for i in range(200)}
    sums = {S._cosine(flat, v) for k, v in vectors.items() if not k.startswith("far")}
    assert max(sums) - min(sums) < 1e-12  # within TIE: ranked by Python's own sums
    python, matrix = S._Vectors(), S._Matrix(np)
    for store in (python, matrix):
        store.hold(set(), vectors, 64)
    rels = list(vectors)
    rnd.shuffle(rels)
    keys = {r: r for r in rels}
    for asked in (base, flat):
        for want in (1, 5, 16, 50, 300):
            assert matrix.ranked(asked, rels, keys, want) == python.ranked(asked, rels, keys, want)
    odd = S._Matrix(np)
    odd.hold(set(), {"x": vector(rnd, 65), "y": vector(rnd, 65)}, 64)  # every vector of another size: no row, all score 0
    other = S._Vectors()
    other.hold(set(), {"x": vector(rnd, 65), "y": vector(rnd, 65)}, 64)
    assert odd.ranked(base, ["y", "x"], {"x": "x", "y": "y"}, 1) == other.ranked(base, ["y", "x"], {"x": "x", "y": "y"}, 1) == ["y"]


def test_a_vector_with_no_number_in_it_is_ranked_as_python_ranks_it() -> None:
    rnd = random.Random(4)
    vectors = {f"k{i}": vector(rnd, 16) for i in range(100)}
    vectors["nan"] = array("f", [float("nan")] * 16)
    python, matrix = S._Vectors(), S._Matrix(np)
    for store in (python, matrix):
        store.hold(set(), vectors, 16)
    rels = list(vectors)
    rnd.shuffle(rels)
    keys = {r: r for r in rels}
    asked = vector(rnd, 16)
    assert matrix.ranked(asked, rels, keys, 10) == python.ranked(asked, rels, keys, 10)


def test_a_vector_held_at_another_size_gives_way_to_the_one_read_from_the_file(tmp_path: Path) -> None:
    cache = S.VectorCache(tmp_path / "v.sqlite")
    rnd = random.Random(6)
    new = vector(rnd, 8)
    cache.put({"k": new}, {"k"})
    for store in (S._Vectors(), S._Matrix(np)):
        store.hold(set(), {"k": vector(rnd, 4)}, 4)  # held at the old size
        assert store.have(["k"], 8) == set()
        kept = store.load(cache, ["k"], 8)
        store.hold(kept, {}, 8)
        assert kept == {"k"} and store.ranked(new, ["k"], {"k": "k"}, 1) == ["k"]
        assert store.have(["k"], 8) == {"k"}


def test_the_matrix_takes_freed_rows_again_and_packs_a_shrunk_wiki() -> None:
    rnd = random.Random(1)
    matrix = S._Matrix(np)
    first = {f"a{i}": vector(rnd, 8) for i in range(2 * S.BLOCK + 10)}
    matrix.hold(set(), first, 8)
    assert len(matrix.blocks) == 3 and matrix.used == 2 * S.BLOCK + 10
    matrix.hold(set(list(first)[:100]), {"b": vector(rnd, 8)}, 8)  # most rows freed: packed into one block
    assert len(matrix.blocks) == 1 and matrix.used == 101 and not matrix.free
    python = S._Vectors()
    python.hold(set(), {k: first[k] for k in list(first)[:100]} | {"b": matrix_vector(matrix, "b")}, 8)
    rels = [*list(first)[:100], "b"]
    asked = vector(rnd, 8)
    assert matrix.ranked(asked, rels, {r: r for r in rels}, 20) == python.ranked(asked, rels, {r: r for r in rels}, 20)
    matrix.hold(set(rels), {}, 16)  # another size: nothing held serves
    assert matrix.have(rels, 16) == set() and matrix.width == 16


def matrix_vector(matrix: S._Matrix, key: str) -> array[float]:
    row = matrix.rows[key]
    return array("f", matrix.blocks[row // S.BLOCK][row % S.BLOCK].tobytes())


class Embedder:
    """A vector per text from its hash; some texts share one (a tie)."""

    def __call__(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            seed = int(hashlib.sha256(text.split("\n", 1)[0].removesuffix(" twin").encode()).hexdigest()[:8], 16)
            rnd = random.Random(seed)
            out.append([rnd.gauss(0, 1) for _ in range(32)])
        return out


def test_bm25_sums_in_numpy_to_the_same_scores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from collections import Counter

    from llmw2 import searchindex as SI

    rnd = random.Random(9)
    words = [f"w{i}" for i in range(40)]
    wiki = Wiki(WikiConfig(bundle=tmp_path / "wiki", mode="classic"), llm=FakeLLM(UsageTracker()))
    wiki.init()
    for i in range(400):
        body = " ".join(rnd.choice(words[: rnd.randint(3, 40)]) for _ in range(rnd.randint(5, 80)))
        wiki.store.write_note(
            wiki.store.load(), title=f"Note {i}", summary="s", body=body, tags=[], source={"resource": "/raw/x.md"},
            fields={"team": rnd.choice(["a", "b"])},
        )
    wiki.search("w1")
    index = wiki._search.index
    extra = [Counter({"w1": 3, "w2": 1}), Counter({"w39": 2})]
    queries = [" ".join(rnd.sample(words, rnd.randint(1, 6))) for _ in range(30)]

    def scored(numpy: bool) -> list:  # type: ignore[type-arg]
        monkeypatch.setattr(S, "_NUMPY", np if numpy else False)
        monkeypatch.setattr(SI, "NUMPY_POSTINGS", 0)
        return [index.scored(q, n, where, extra) for q in queries for n in (1, 16, 500) for where in (None, {"team": "a"})]

    assert scored(True) == scored(False)  # floats compared exactly
    index._hidden = {index._ids["note-3.md"], index._ids["note-7.md"]}
    assert scored(True) == scored(False)
    monkeypatch.setattr(S, "_NUMPY", np)
    assert index.scored("w1 w2", 16, {"team": "nobody"}, extra) == ([], index.scored("w1 w2", 16, {"team": "nobody"}, extra)[1])
    lengths = index._len
    index._len = {**lengths, 10_000_000: 3}  # ids too sparse for an array: summed in Python
    assert index._best_np(np, dict.fromkeys(["w1"]), index._postings(["w1"]), None, len(index._len), 10.0, 16) is None
    index._len = lengths


@pytest.mark.parametrize("fusion", ["slots", "rrf"])
def test_the_search_of_a_wiki_gives_the_same_notes_with_numpy_and_without(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fusion: str
) -> None:
    monkeypatch.setattr(si, "BUILD_WINDOW", 30.0)  # the first search answers whole, however slow the machine (else partial)
    cfg = WikiConfig.from_env({"OKF_EMBEDDER_FUSION": fusion}, bundle=tmp_path / "wiki", mode="classic")
    rnd = random.Random(5)
    words = ["river", "stone", "market", "winter", "garden", "letter", "engine", "signal", "harbor", "meadow"]
    wiki = Wiki(cfg, llm=FakeLLM(UsageTracker()), embedder=Embedder())
    wiki.init()
    for i in range(300):
        title = f"Note {i}" + (" twin" if i % 37 == 0 else "")
        body = " ".join(rnd.choice(words) for _ in range(30))
        wiki.store.write_note(wiki.store.load(), title=title, summary="a note", body=body, tags=[], source={"resource": "/raw/x.md"})
    queries = [" ".join(rnd.sample(words, 3)) for _ in range(40)] + ["Note 0", "Note 37", "nothing in common"]

    def digest(numpy: bool) -> str:
        monkeypatch.setattr(S, "_NUMPY", np if numpy else False)
        fresh = Wiki(cfg, llm=FakeLLM(UsageTracker()), embedder=Embedder())  # a process of its own: vectors from the file
        hits = [[h.path for h in fresh.search(q, k=k)] for q in queries for k in (1, 8, 16, 32)]
        assert isinstance(fresh._search._held, S._Matrix if numpy else S._Vectors)
        fresh.close()
        return hashlib.sha256(json.dumps(hits).encode()).hexdigest()

    assert digest(True) == digest(False)
