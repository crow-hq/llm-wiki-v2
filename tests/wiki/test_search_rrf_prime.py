# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`fusion="rrf"` keeps the first note by words and the first note by meaning among the ones it returns (rrf+prime)."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import random
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.models.usage import UsageTracker
from llmw2.search import RRF_DEPTH, NoteSearch, _fused, _primed
from tests.wiki.fakes import FakeLLM


def lists() -> tuple[list[str], list[str]]:
    """Twenty notes both lists rank high, in the same order; the first note by words is the 92nd by meaning (out of the 16 best of
    the fusion), the first by meaning the 92nd by words."""
    shared = [f"s{i}" for i in range(20)]
    words = ["w0", *shared, *[f"x{i}" for i in range(70)], "m0"]
    meaning = ["m0", *shared, *[f"y{i}" for i in range(70)], "w0"]
    return words, meaning


def test_the_first_of_each_list_comes_in_after_the_others_taking_the_place_of_the_last() -> None:
    words, meaning = lists()
    fused = _fused(words, meaning)
    assert "w0" not in fused[:16] and "m0" not in fused[:16]  # the fusion alone leaves both out
    primed = _primed(fused, words, meaning, 16)
    assert len(primed) == 16 and len(set(primed)) == 16
    assert primed[:14] == fused[:14] and sorted(primed[14:]) == ["m0", "w0"]  # the two take the last two places
    assert primed[14:] == sorted(["m0", "w0"], key=fused.index)  # in the order of the fusion


def test_a_note_already_in_is_not_moved_and_nothing_is_added() -> None:
    words, meaning = ["a", "b", "c"], ["b", "a", "d"]
    fused = _fused(words, meaning)
    assert _primed(fused, words, meaning, 3) == fused[:3]
    assert _primed(fused, words, meaning, 10) == fused


@pytest.mark.parametrize("n", [1, 2, 3, 8, 16, 40])
def test_the_size_is_n_the_first_stays_and_the_two_firsts_are_in_from_n_of_3(n: int) -> None:
    words, meaning = lists()
    primed = NoteSearch(None, lambda texts: [], fusion="rrf")._order_of(n, words, meaning)
    fused = _fused(words, meaning)
    n = min(n, len(fused))
    assert len(primed) == n and len(set(primed)) == n and primed[0] == fused[0]
    if n >= 3:
        assert "w0" in primed and "m0" in primed
    if n == 2:
        assert primed[1] in ("w0", "m0")


def test_it_is_the_function_of_the_confirmation_run() -> None:
    """The function of the run that measured rrf+prime (prime of analyze_rrf_conferma.py), written there as it was."""

    def prime(bw: list[str], bm: list[str], full: list[str], n: int = 16) -> list[str]:
        base = full[:n]
        miss = [x for x in dict.fromkeys([bw[0] if bw else None, bm[0] if bm else None]) if x and x not in base]
        miss.sort(key=full.index)
        return base[: n - len(miss)] + miss

    rng = random.Random(7)
    pool = [f"n{i}" for i in range(300)]
    for _ in range(300):
        words = rng.sample(pool, rng.randint(1, 150))
        meaning = rng.sample(pool, rng.randint(1, 150))
        fused = _fused(words, meaning, RRF_DEPTH)
        assert _primed(fused, words, meaning, 16) == prime(words, meaning, fused)


def test_without_an_embedder_or_with_the_slots_nothing_changes() -> None:
    words, meaning = lists()
    assert NoteSearch(None)._order_of(16, words, []) == words[:16]
    slots = NoteSearch(None, lambda texts: [], fusion="slots")._order_of(16, words, meaning)
    assert slots[:15] == meaning[:15]


def test_a_wiki_with_no_embedder_searches_the_same_with_either_fusion(tmp_path: Path) -> None:
    found = {}
    for fusion in ("slots", "rrf"):
        cfg = WikiConfig.from_env({"OKF_EMBEDDER_FUSION": fusion}, bundle=tmp_path / fusion, mode="classic")
        wiki = Wiki(cfg, llm=FakeLLM(UsageTracker()))
        wiki.init()
        for i in range(20):
            body = " ".join(["alpha"] * (20 - i) + ["filler"] * i)
            wiki.store.write_note(
                wiki.store.load(), title=f"Note {i:02d}", summary="a note", body=body, tags=[], source={"resource": "/raw/x.md"}
            )
        found[fusion] = [h.path for h in wiki.search("alpha", k=16)]
    assert found["slots"] == found["rrf"] and len(found["rrf"]) == 16
