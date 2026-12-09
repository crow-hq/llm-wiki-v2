# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The prefixes of the embedder: put as is before the query and before each note's text, none by default (the texts and the keys
of the vectors of before); a note's vector is kept under its document prefix."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from pathlib import Path

from llmw2 import Wiki, WikiConfig
from llmw2.config import EmbedderConfig
from llmw2.models.usage import UsageTracker
from llmw2.search import NoteSearch, VectorCache
from tests.wiki.fakes import FakeLLM
from tests.wiki.test_search import NOTES, Embedder, make


def test_no_prefix_by_default(tmp_path: Path) -> None:
    cfg = WikiConfig.from_env({}, bundle=tmp_path).embedder
    assert (EmbedderConfig().query_prefix, EmbedderConfig().document_prefix, cfg.query_prefix, cfg.document_prefix) == ("",) * 4


def test_empty_prefixes_send_the_texts_and_keep_the_keys_of_before(tmp_path: Path) -> None:
    wiki = make(tmp_path)
    notes = wiki.store.load().all_notes()
    before, now = Embedder(), Embedder()
    plain = NoteSearch(VectorCache(tmp_path / "a.sqlite"), before, "model-a")
    empty = NoteSearch(VectorCache(tmp_path / "b.sqlite"), now, "model-a", query_prefix="", document_prefix="")

    assert plain.search(notes, notes, "parcels", 3) == empty.search(notes, notes, "parcels", 3)
    assert before.seen == now.seen
    assert plain._key("h") == empty._key("h") and NoteSearch(None)._key("h") == "h"


def test_the_query_prefix_goes_before_the_query_only(tmp_path: Path) -> None:
    emb = Embedder()
    wiki = make(tmp_path)
    notes = wiki.store.load().all_notes()

    NoteSearch(VectorCache(tmp_path / "v.sqlite"), emb, "m", query_prefix="query: ").search(notes, notes, "parcels", 3)

    assert emb.seen[0] == "query: parcels"
    assert len(emb.seen) == len(NOTES) + 1 and not any(t.startswith("query: ") for t in emb.seen[1:])


def test_the_document_prefix_goes_before_each_note_and_another_one_embeds_them_again(tmp_path: Path) -> None:
    wiki = make(tmp_path)
    notes = wiki.store.load().all_notes()
    cache = VectorCache(tmp_path / "v.sqlite")

    def search(prefix: str) -> Embedder:
        emb = Embedder()
        NoteSearch(cache, emb, "m", document_prefix=prefix).search(notes, notes, "parcels", 3)
        return emb

    first = search("passage: ")
    assert first.seen[0] == "parcels" and all(t.startswith("passage: ") for t in first.seen[1:]) and len(first.seen) == len(NOTES) + 1
    assert search("passage: ").seen == ["parcels"]  # the same prefix: every vector served from the file
    assert len(search("text: ").seen) == len(NOTES) + 1  # another prefix: embedded again
    assert len(search("").seen) == len(NOTES) + 1  # none: the keys of the text alone, which the prefixed ones are not


def test_the_settings_reach_the_search_of_the_wiki_with_a_callable_too(tmp_path: Path) -> None:
    env = {"OKF_EMBEDDER_QUERY_PREFIX": "search_query: ", "OKF_EMBEDDER_DOCUMENT_PREFIX": "search_document: "}
    cfg = WikiConfig.from_env(env, bundle=tmp_path / "wiki", mode="classic")
    emb = Embedder()
    wiki = Wiki(cfg, llm=FakeLLM(UsageTracker()), embedder=emb)
    wiki.init()
    for title, summary, body, team in NOTES:
        wiki.store.write_note(
            wiki.store.load(), title=title, summary=summary, body=body, tags=[], source={"resource": "/raw/x.md"}, fields={"team": team}
        )

    wiki.search("parcels")

    assert "search_query: parcels" in emb.seen
    assert sum(t.startswith("search_document: ") for t in emb.seen) == len(NOTES)
