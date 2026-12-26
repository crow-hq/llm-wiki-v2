# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The incremental BM25 cache (`lexical.Bm25Cache`) and `steps_crow._closest`: exact scores and order across
additions, edits, deletions, renames, subsets, multiple wikis and threads."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.agents import lexical, steps_crow
from llmw2.agents.prompts import Prompts
from llmw2.agents.steps import StepContext
from llmw2.bundle.tree import Folder, Note

VOCAB = [f"term{i}" for i in range(40)] + ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "123", "45.67"]


def _doc(rng: random.Random) -> str:
    n = rng.choice([0, 1, 3, 8, 15, 25])
    return " ".join(rng.choice(VOCAB) for _ in range(n))


def _fresh(docs: dict[str, str]) -> lexical.Bm25:
    return lexical.Bm25({k: Counter(lexical.words(t)) for k, t in docs.items()})


def test_300_random_ops_match_fresh_index_bit_for_bit() -> None:
    rng = random.Random(20260419)
    cache = lexical.Bm25Cache()
    docs: dict[str, str] = {}
    next_id = 0
    queries = [
        "alpha beta",
        "gamma 123 missingword",
        "term1 term2 term3 alpha",
        "45.67 delta epsilon zeta",
        "",
    ]

    for _ in range(300):
        ops = ["add"]
        if docs:
            ops += ["edit", "delete", "rename"]
        op = rng.choice(ops)

        if op == "add":
            key = f"notes/n{next_id}.md"
            next_id += 1
            docs[key] = _doc(rng)
        elif op == "edit":
            key = rng.choice(list(docs))
            docs[key] = _doc(rng)
        elif op == "delete":
            key = rng.choice(list(docs))
            del docs[key]
        else:  # rename
            old = rng.choice(list(docs))
            new = f"moved/n{next_id}.md"
            next_id += 1
            # preserve rename semantics: old removed, new added with same (or updated) text
            text = docs.pop(old)
            docs[new] = text

        fresh = _fresh(docs)
        for q in queries:
            assert cache.rank(q, docs) == fresh.rank(q)
            assert cache._bm25.scores(q, list(docs)) == fresh.scores(q)

        # verify BM25 statistics match exactly: document count, total length, document frequencies
        assert len(cache) == len(fresh)
        assert cache._bm25.total == fresh.total
        assert cache._bm25.length == fresh.length
        assert {w: len(p) for w, p in cache._bm25.postings.items()} == {w: len(p) for w, p in fresh.postings.items()}


def test_subset_queries_and_prune_match_fresh_and_skip_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(7)
    cache = lexical.Bm25Cache()
    docs = {f"f{i % 3}/n{i}.md": _doc(rng) for i in range(60)}
    added: list[str] = []
    real_add = lexical.Bm25.add

    def tracked_add(self: lexical.Bm25, key: str, counts: Counter[str]) -> None:
        added.append(key)
        real_add(self, key, counts)

    # First call indexes all 60 (fresh reference computed outside the counted part)
    want_all = lexical.rank("alpha beta", docs)
    with monkeypatch.context() as m:
        m.setattr(lexical.Bm25, "add", tracked_add)
        assert cache.rank("alpha beta", docs, prune=False) == want_all
    assert len(added) == 60
    added.clear()

    # Query over a subset does not evict or re-index anything and matches fresh over the subset
    sub = {k: v for k, v in docs.items() if k.startswith("f0/")}
    want_sub_scores = _fresh(sub).scores("alpha gamma")
    want_sub_rank = lexical.rank("alpha gamma", sub)
    with monkeypatch.context() as m:
        m.setattr(lexical.Bm25, "add", tracked_add)
        assert cache.rank("alpha gamma", sub, prune=False) == want_sub_rank
    assert cache._bm25.scores("alpha gamma", list(sub)) == want_sub_scores
    assert added == []

    # Edit one doc and add one doc: only those two are re-indexed
    docs["f0/n0.md"] = "alpha alpha alpha unique999"
    docs["f0/new.md"] = "beta gamma unique888"
    want_edited = lexical.rank("alpha unique999", docs)
    with monkeypatch.context() as m:
        m.setattr(lexical.Bm25, "add", tracked_add)
        assert cache.rank("alpha unique999", docs, prune=False) == want_edited
    assert added == ["f0/n0.md", "f0/new.md"]

    # Prune removes deleted notes cleanly
    del docs["f1/n1.md"]
    cache.prune(docs.keys())
    assert "f1/n1.md" not in cache._bm25
    want_pruned_scores = _fresh(docs).scores("alpha beta")
    want_pruned_rank = lexical.rank("alpha beta", docs)
    assert cache.rank("alpha beta", docs, prune=False) == want_pruned_rank
    assert cache._bm25.scores("alpha beta", list(docs)) == want_pruned_scores


def test_thread_safety_under_concurrent_updates_and_queries() -> None:
    cache = lexical.Bm25Cache()
    base = {f"d{i}": f"alpha term{i % 10} shared word{i}" for i in range(80)}
    cache.rank("", base)

    def worker(tid: int) -> None:
        rng = random.Random(100 + tid)
        local = dict(base)
        for step in range(40):
            key = f"w{tid}_{step % 5}"
            local[key] = _doc(rng)
            if step % 3 == 0 and f"d{tid}" in local:
                del local[f"d{tid}"]
            q = f"alpha term{step % 10} beta"
            got_rank = cache.rank(q, local, prune=False)
            assert got_rank == _fresh(local).rank(q)

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(worker, i) for i in range(6)]
        for f in futures:
            f.result()


def test_closest_uses_per_wiki_index_and_matches_fresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg1 = WikiConfig(bundle=tmp_path / "w1", mode="classic")
    cfg2 = WikiConfig(bundle=tmp_path / "w2", mode="classic")
    w1, w2 = Wiki(cfg1), Wiki(cfg2)
    try:
        assert w1._lexical is not w2._lexical
        added: list[str] = []
        real_add = lexical.Bm25.add

        def tracked_add(self: lexical.Bm25, key: str, counts: Counter[str]) -> None:
            added.append(key)
            real_add(self, key, counts)

        monkeypatch.setattr(lexical.Bm25, "add", tracked_add)

        root = Folder(tmp_path / "w1", "")
        sub = Folder(tmp_path / "w1" / "topic", "topic", parent=root)
        notes = [
            Note(
                path=sub.path / f"n{i}.md",
                rel=f"topic/n{i}.md",
                frontmatter={"title": f"Note {i}", "description": f"Summary {i}"},
                body=f"alpha term{i % 7} content number {i}",
                folder=sub,
            )
            for i in range(35)
        ]

        ctx_cached = StepContext(w1.llm, None, Prompts(), cfg1, lexical_index=w1._lexical)
        ctx_fresh = StepContext(w1.llm, None, Prompts(), cfg1)

        got = steps_crow._closest(ctx_cached, notes, "alpha term3", 10, "topic", "match")
        want = steps_crow._closest(ctx_fresh, notes, "alpha term3", 10, "topic", "match")
        assert [n.rel for n in got] == [n.rel for n in want]
        # ctx_cached indexed 35, ctx_fresh built a fresh 35
        assert len(added) == 70
        added.clear()

        # Second call with only 1 note edited: cached re-indexes only 1 note
        notes[5].body = "alpha term3 edited fresh unique777"
        got2 = steps_crow._closest(ctx_cached, notes, "alpha unique777", 10, "topic", "match")
        assert added == ["topic/n5.md"]
        want2 = steps_crow._closest(ctx_fresh, notes, "alpha unique777", 10, "topic", "match")
        assert [n.rel for n in got2] == [n.rel for n in want2]

        # Other wiki's index was untouched
        assert len(w2._lexical) == 0
    finally:
        w1.close()
        w2.close()
