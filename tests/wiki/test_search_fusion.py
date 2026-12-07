# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`fusion="rrf"`: Reciprocal Rank Fusion of the notes by words and by meaning, the same from the index and from a list of notes,
reading further down the list by words than the 16 the slots take. The default; `OKF_EMBEDDER_FUSION=slots` is the way back."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import math
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.config import EmbedderConfig
from llmw2.models.usage import UsageTracker
from llmw2.search import RRF_DEPTH, RRF_K, NoteSearch, VectorCache, _fused
from tests.wiki.fakes import FakeLLM

N = 40
# note i holds "alpha" 40 - i times in 40 words: by words note 0 first, then 1, 2...; by meaning the other way round, but note 20,
# second by meaning and 21st by words: the fusion brings it first, from out of the 16 best by words
DENSE = [39, 20, *(i for i in range(38, -1, -1) if i != 20)]
ANGLE = {i: 0.02 * DENSE.index(i) for i in range(N)}


class Embedder:
    def __call__(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            first = text.split("\n", 1)[0]
            angle = ANGLE[int(first.split()[1])] if first.startswith("Note ") else 0.0  # the query: angle 0
            out.append([math.cos(angle), math.sin(angle)])
        return out


def make(tmp_path: Path, fusion: str) -> Wiki:
    cfg = WikiConfig.from_env({"OKF_EMBEDDER_FUSION": fusion}, bundle=tmp_path / "wiki", mode="classic")
    wiki = Wiki(cfg, llm=FakeLLM(UsageTracker()), embedder=Embedder())
    wiki.init()
    for i in range(N):
        body = " ".join(["alpha"] * (N - i) + ["filler"] * i)
        wiki.store.write_note(
            wiki.store.load(), title=f"Note {i:02d}", summary="a note", body=body, tags=[], source={"resource": "/raw/x.md"}
        )
    return wiki


def expected(wiki: Wiki) -> list[str]:
    rels = sorted(n.rel for n in wiki.store.load().all_notes())
    by_words = sorted(rels, key=lambda rel: int(rel[5:7]))
    by_meaning = sorted(rels, key=lambda rel: ANGLE[int(rel[5:7])])
    score: dict[str, float] = {}
    for ranked in (by_words, by_meaning):
        for rank, rel in enumerate(ranked[:RRF_DEPTH], 1):
            score[rel] = score.get(rel, 0.0) + 1 / (RRF_K + rank)
    return sorted(score, key=lambda rel: (-score[rel], min(by_meaning.index(rel), by_words.index(rel)), by_meaning.index(rel)))


def test_the_default_is_the_rrf(tmp_path: Path) -> None:
    assert WikiConfig.from_env({}, bundle=tmp_path).embedder.fusion == "rrf" and NoteSearch(None).fusion == "rrf"
    assert NoteSearch(None).fusion == EmbedderConfig().fusion  # a search that is not told takes the config's default: no drift
    assert WikiConfig.from_env({"OKF_EMBEDDER_FUSION": "slots"}, bundle=tmp_path).embedder.fusion == "slots"  # the way back
    with pytest.raises(ValueError, match="fusion"):
        NoteSearch(None, fusion="max")


def test_rrf_ranks_by_the_sum_of_the_reciprocal_ranks_from_the_index_and_from_a_list(tmp_path: Path) -> None:
    wiki = make(tmp_path, "rrf")
    want = expected(wiki)
    assert want[0] == "note-20.md"  # 21st by words, second by meaning

    assert [h.path for h in wiki.search("alpha", k=16)] == want[:16]
    notes = wiki.store.load().all_notes()
    search = NoteSearch(VectorCache(tmp_path / "v.sqlite"), Embedder(), fusion="rrf")
    assert [n.rel for n in search.search(notes, notes, "alpha", 16)] == want[:16]


def test_the_slots_keep_the_order_of_before(tmp_path: Path) -> None:
    wiki = make(tmp_path, "slots")
    rels = sorted(n.rel for n in wiki.store.load().all_notes())
    by_meaning = sorted(rels, key=lambda rel: ANGLE[int(rel[5:7])])

    hits = [h.path for h in wiki.search("alpha", k=16)]

    assert hits[:15] == by_meaning[:15] and "note-00.md" in hits  # 15 by meaning, then the best by words


def test_rrf_for_more_than_its_depth_reads_as_far_as_it_asks(tmp_path: Path) -> None:
    words = [f"w{i}" for i in range(150)]
    meaning = [f"m{i}" for i in range(150)]
    assert len(_fused(words, meaning)) == 2 * RRF_DEPTH and len(_fused(words, meaning, 150)) == 300
    search = NoteSearch(None, Embedder(), fusion="rrf")
    assert len(search._order_of(120, words, [])) == 120 and search._order_of(16, words, []) == words[:16]


def test_fused_at_the_same_sum_takes_meaning_first_and_reads_only_the_depth() -> None:
    assert _fused(["w"], ["m"]) == ["m", "w"]
    assert _fused(["a", "b"], ["b", "a"]) == ["b", "a"]
    words = [f"w{i}" for i in range(RRF_DEPTH + 5)]
    assert len(_fused(words, [])) == RRF_DEPTH
