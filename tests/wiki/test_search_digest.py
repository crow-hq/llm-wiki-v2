# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The search of before, to the last note: with no prefix, the slots and no numpy, the notes `Wiki.search` finds on a fixed wiki and
the keys of their vectors have the digest the code had before the prefixes, the fusion and numpy came in; with numpy, the same."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import hashlib
import json
import random
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2 import search as S
from llmw2.config import EmbedderConfig
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import FakeLLM

# computed with the code of before (no query_prefix, document_prefix, fusion nor numpy) on this wiki and these queries
BEFORE = "5d4a68a65e92ed0cfeb67ed49f56b11bcc8dcae231cc856849ff42a22e9264a5"
WORDS = ["river", "stone", "market", "winter", "garden", "letter", "engine", "signal", "harbor", "meadow", "copper", "lantern"]


def embed(texts: list[str]) -> list[list[float]]:
    out = []
    for text in texts:
        rnd = random.Random(int(hashlib.sha256(text.split("\n", 1)[0].encode()).hexdigest()[:12], 16))
        out.append([rnd.gauss(0, 1) for _ in range(24)])
    return out


def digest_of(bundle: Path) -> str:
    rnd = random.Random(8)
    cfg = WikiConfig(bundle=bundle, mode="classic", embedder=EmbedderConfig(fusion="slots"))  # the search of before: slots
    wiki = Wiki(cfg, llm=FakeLLM(UsageTracker()), embedder=embed)
    wiki.init()
    for i in range(240):
        title = f"Note {i % 200}" if i >= 200 else f"Note {i}"  # some titles twice: the same vector under two texts, a tie
        body = " ".join(rnd.choice(WORDS) for _ in range(rnd.randint(8, 40)))
        wiki.store.write_note(
            wiki.store.load(), title=title, summary="s", body=body, tags=[], source={"resource": "/raw/x.md"},
            fields={"team": rnd.choice(["a", "b"])},
        )
    queries = [" ".join(rnd.sample(WORDS, rnd.randint(1, 4))) for _ in range(30)] + ['"river stone"', "Note 7", "zzz"]
    hits = [[h.path for h in wiki.search(q, k=k, where=where)] for q in queries for k in (1, 8, 16, 40) for where in (None, {"team": "a"})]
    notes = wiki.store.load().all_notes()
    hits.append([wiki._search._key(S._hash(S._text_of(n))) for n in sorted(notes, key=lambda n: n.rel)])
    wiki.close()
    return hashlib.sha256(json.dumps(hits).encode()).hexdigest()


def test_the_search_of_before_without_numpy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S, "_NUMPY", False)
    assert digest_of(tmp_path / "wiki") == BEFORE


def test_the_search_of_before_with_numpy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    np = pytest.importorskip("numpy")
    monkeypatch.setattr(S, "_NUMPY", np)
    assert digest_of(tmp_path / "wiki") == BEFORE
