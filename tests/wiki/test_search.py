# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`Wiki.search`: BM25 on the whole note, and with an embedder two by meaning and one by words."""

from __future__ import annotations

from pathlib import Path

import pytest

from llmw2 import InputError, ModelError, Wiki, WikiConfig
from llmw2.agents import lexical
from llmw2.config import EmbedderConfig
from llmw2.models.usage import UsageTracker
from llmw2.search import VECTORS_FILE, NoteSearch, VectorCache
from tests.wiki.fakes import FakeLLM

NOTES = [
    ("Refunds", "How refunds work", "Customers ask for a refund within thirty days.", "ops"),
    ("Shipping", "Delivery times", "Parcels travel by road and arrive in three days.", "ops"),
    ("Hiring", "Open roles", "The company hires engineers and designers.", "hr"),
    ("Security", "Access rules", "Passwords rotate every quarter.", "it"),
]
# where each text lies for the fake embedder: the first word found decides
MEANING = {"parcels": [1.0, 0.0, 0.0], "hires": [0.9, 0.1, 0.0], "passwords": [0.5, 0.5, 0.0], "wire": [1.0, 0.0, 0.0]}


class Embedder:
    """A vector per text from MEANING (a far one for the rest); keeps what it was asked to embed."""

    def __init__(self, meaning: dict[str, list[float]] | None = None) -> None:
        self.meaning = meaning if meaning is not None else MEANING
        self.seen: list[str] = []

    def __call__(self, texts: list[str]) -> list[list[float]]:
        self.seen += texts
        return [next((v for w, v in self.meaning.items() if w in t.lower()), [0.0, 0.0, 1.0]) for t in texts]


def make(tmp_path: Path, embedder: Embedder | None = None) -> Wiki:
    # the fusion of these tests is the one by slots; the default, "rrf", has its own tests (test_search_fusion.py)
    cfg = WikiConfig(bundle=tmp_path / "wiki", mode="classic", embedder=EmbedderConfig(fusion="slots"))
    wiki = Wiki(cfg, llm=FakeLLM(UsageTracker()), embedder=embedder)
    wiki.init()
    for title, summary, body, team in NOTES:
        wiki.store.write_note(
            wiki.store.load(), title=title, summary=summary, body=body, tags=[], source={"resource": "/raw/x.md"}, fields={"team": team}
        )
    return wiki


def paths(hits: list) -> list[str]:  # type: ignore[type-arg]
    return [h.path for h in hits]


def test_bm25_alone_finds_the_note_by_its_words(tmp_path: Path) -> None:
    hits = make(tmp_path).search("refund within thirty days", k=2)

    assert paths(hits) == ["refunds.md", "shipping.md"]
    assert (hits[0].title, hits[0].summary, hits[0].rank) == ("Refunds", "How refunds work", 1)


def test_bm25_reads_the_title_and_the_summary(tmp_path: Path) -> None:
    assert paths(make(tmp_path).search("delivery")) == ["shipping.md"]
    assert paths(make(tmp_path / "other").search("security")) == ["security.md"]


def test_bm25_leaves_out_notes_with_no_word_of_the_query(tmp_path: Path) -> None:
    assert paths(make(tmp_path).search("passwords rotate")) == ["security.md"]


def test_bm25_does_not_read_the_see_also_section(tmp_path: Path) -> None:
    wiki = make(tmp_path)
    wiki.store.link(*(n for n in wiki.store.load().all_notes() if n.rel in ("refunds.md", "hiring.md")))

    assert paths(wiki.search("hiring")) == ["hiring.md"]


def test_the_index_ranks_as_the_function_does() -> None:
    docs = {"x": "alpha beta beta", "y": "beta gamma", "z": "delta"}

    assert lexical.rank("beta alpha", docs) == ["x", "y", "z"]


def test_empty_query_raises_as_ask_does(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="empty question"):
        make(tmp_path).search("  ")


def test_where_restricts_the_notes(tmp_path: Path) -> None:
    wiki = make(tmp_path)

    assert sorted(paths(wiki.search("days", where={"team": "ops"}))) == ["refunds.md", "shipping.md"]
    assert wiki.search("passwords", where={"team": "ops"}) == []
    assert paths(wiki.search("days", k=1, where={"team": "hr"})) == []


def test_fusion_two_by_meaning_then_one_by_words(tmp_path: Path) -> None:
    wiki = make(tmp_path, Embedder())

    hits = wiki.search("wire refund", k=3)  # by meaning: shipping, hiring (a far query vector); by words: refunds

    assert paths(hits) == ["shipping.md", "hiring.md", "refunds.md"] and [h.rank for h in hits] == [1, 2, 3]


def test_fusion_does_not_repeat_a_note_and_fills_from_meaning(tmp_path: Path) -> None:
    wiki = make(tmp_path, Embedder())

    hits = wiki.search("arrive road wire", k=3)  # the best by words, shipping, is already first by meaning

    assert paths(hits) == ["shipping.md", "hiring.md", "security.md"]


def test_fusion_for_another_k_takes_k_minus_one_by_meaning(tmp_path: Path) -> None:
    wiki = make(tmp_path, Embedder())

    assert paths(wiki.search("wire refund", k=4)) == ["shipping.md", "hiring.md", "security.md", "refunds.md"]
    assert paths(wiki.search("wire refund", k=2)) == ["shipping.md", "refunds.md"]


def test_fusion_respects_where(tmp_path: Path) -> None:
    wiki = make(tmp_path, Embedder())

    assert paths(wiki.search("wire refund", k=3, where={"team": "ops"})) == ["shipping.md", "refunds.md"]


def test_vectors_are_kept_and_only_a_changed_note_is_embedded_again(tmp_path: Path) -> None:
    emb = Embedder()
    wiki = make(tmp_path, emb)
    wiki.search("parcels")
    assert len(emb.seen) == len(NOTES) + 1 and (tmp_path / "wiki" / VECTORS_FILE).exists()

    emb.seen.clear()
    wiki.search("parcels")
    assert emb.seen == ["parcels"]  # the query alone

    note = next(n for n in wiki.store.load().all_notes() if n.rel == "hiring.md")
    wiki.store.update_note(note, title="Hiring", summary="Open roles", body="The company now hires pilots.", tags=[], source={})
    emb.seen.clear()
    wiki.search("parcels")
    assert len(emb.seen) == 2 and "pilots" in emb.seen[1]

    emb.seen.clear()
    Wiki(WikiConfig(bundle=tmp_path / "wiki", mode="classic"), llm=FakeLLM(UsageTracker()), embedder=emb).search("parcels")
    assert emb.seen == ["parcels"]  # a new process: the file serves every vector


def test_the_index_step_embeds_the_notes_so_the_first_search_embeds_its_query_alone(tmp_path: Path) -> None:
    emb = Embedder()
    wiki = make(tmp_path, emb)

    wiki.build_index()

    assert len(emb.seen) == len(NOTES) and (tmp_path / "wiki" / VECTORS_FILE).exists()
    expected = make(tmp_path / "cold", Embedder()).search("parcels")  # the same wiki, its vectors made by its first search
    emb.seen.clear()
    cfg = WikiConfig(bundle=tmp_path / "wiki", mode="classic", embedder=EmbedderConfig(fusion="slots"))
    fresh = Wiki(cfg, llm=FakeLLM(UsageTracker()), embedder=emb)
    assert [h.path for h in fresh.search("parcels")] == [h.path for h in expected]
    assert emb.seen == ["parcels"]  # a new process: the query alone
    emb.seen.clear()
    fresh.build_index()
    assert emb.seen == []  # every vector there: nothing embedded again


def test_without_an_embedder_the_index_step_embeds_nothing(tmp_path: Path) -> None:
    wiki = make(tmp_path, None)

    wiki.build_index()

    assert wiki._search.embed_notes(wiki.store) == 0
    assert not (tmp_path / "wiki" / VECTORS_FILE).exists()


def test_an_embedder_down_leaves_the_indexes_whole_and_says_the_vectors_were_not_made(tmp_path: Path) -> None:
    from llmw2.passageindex import PASSAGES_FILE
    from llmw2.searchindex import INDEX_FILE, build_state

    def down(texts: list[str]) -> list[list[float]]:
        raise ModelError("embedder unreachable")

    wiki = make(tmp_path, down)  # type: ignore[arg-type]
    wiki.store.save_raw("The parcels left on Monday.", title="Note", resource=None)

    with pytest.raises(ModelError, match="vectors were not made"):
        wiki.build_index()

    bundle = tmp_path / "wiki"
    assert build_state(bundle / INDEX_FILE) is None and (bundle / INDEX_FILE).is_file()  # the search index, whole
    assert (bundle / PASSAGES_FILE).is_file()  # the passages' index, made before the vectors
    emb = Embedder()
    wiki._search.embedder = emb
    wiki.build_index()  # the embedder back: the vectors are made, nothing else is redone
    assert len(emb.seen) == len(NOTES)


def test_a_damaged_file_of_vectors_is_put_aside_and_made_again(tmp_path: Path) -> None:
    emb = Embedder()
    wiki = make(tmp_path, emb)
    vectors = tmp_path / "wiki" / VECTORS_FILE
    vectors.parent.mkdir(parents=True, exist_ok=True)
    vectors.write_bytes(b"not a database, " * 512)

    wiki.build_index()

    assert len(emb.seen) == len(NOTES) and Path(f"{vectors}.bad").is_file()
    vectors.write_bytes(b"damaged again, " * 512)
    emb.seen.clear()
    assert wiki.search("parcels")[0].path == "shipping.md"  # the search too: put aside, the notes embedded again
    assert len(emb.seen) == len(NOTES) + 1


def test_the_index_step_lets_the_searches_in_between_its_batches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from llmw2 import search

    monkeypatch.setattr(search, "EMBED_BATCH", 2)
    wiki = make(tmp_path, Embedder())
    held: list[str] = []

    class Counted:  # the lock of the searches, its takings counted
        def __init__(self) -> None:
            self.lock = threading.Lock()

        def __enter__(self) -> None:
            self.lock.acquire()
            held.append("taken")

        def __exit__(self, *exc: object) -> None:
            self.lock.release()

    wiki._search.complete(wiki.store)
    wiki._search._lock = Counted()  # type: ignore[assignment]

    assert wiki._search.embed_notes(wiki.store) == len(NOTES)
    assert len(held) == 1 + len(NOTES) // 2  # once to see what is missing, then once a batch: let go of in between


def test_a_note_changed_and_searched_between_the_batches_keeps_its_vector(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from llmw2 import search

    # ARRANGE: the index step embeds two notes a batch (hiring and refunds, then security and shipping); after the first, hiring changes
    # and a search that reads it alone embeds its new text
    monkeypatch.setattr(search, "EMBED_BATCH", 2)
    emb = Embedder()
    wiki = make(tmp_path, emb)
    wiki._search.complete(wiki.store)

    def between() -> None:
        note = next(n for n in wiki.store.load().all_notes() if n.rel == "hiring.md")
        with wiki.store.lock():  # a section, as the wiki writes: the search index takes the change
            wiki.store.update_note(note, title="Hiring", summary="Open roles", body="The company now hires pilots.", tags=[], source={})
        assert paths(wiki.search("pilots", where={"team": "hr"})) == ["hiring.md"]
        assert "pilots" in emb.seen[-2]  # its new text, embedded by the search

    class Hooked:  # the lock of the searches: `between` runs once it is let go of after the first batch
        def __init__(self) -> None:
            self.lock, self.released = threading.Lock(), 0

        def __enter__(self) -> None:
            self.lock.acquire()

        def __exit__(self, *exc: object) -> None:
            self.lock.release()
            self.released += 1
            if self.released == 2:
                between()

    wiki._search._lock = Hooked()  # type: ignore[assignment]

    # ACT
    wiki._search.embed_notes(wiki.store)

    # ASSERT: the vector the search made is still in the file: the first search of a new process embeds its query alone
    emb.seen.clear()
    cfg = WikiConfig(bundle=tmp_path / "wiki", mode="classic", embedder=EmbedderConfig(fusion="slots"))
    assert paths(Wiki(cfg, llm=FakeLLM(UsageTracker()), embedder=emb).search("pilots", where={"team": "hr"})) == ["hiring.md"]
    assert emb.seen == ["pilots"]


def test_only_the_first_3000_characters_of_the_body_are_embedded(tmp_path: Path) -> None:
    emb = Embedder()
    wiki = make(tmp_path, emb)
    note = next(n for n in wiki.store.load().all_notes() if n.rel == "hiring.md")
    wiki.store.update_note(note, title="Hiring", summary="Open roles", body="x" * 3000 + "TAIL", tags=[], source={})

    wiki.search("parcels")

    assert not any("TAIL" in text for text in emb.seen) and any("Hiring\nOpen roles\n\n" + "x" * 3000 in text for text in emb.seen)


def test_the_vectors_of_another_model_are_not_reused_and_those_of_the_same_model_are(tmp_path: Path) -> None:
    wiki = make(tmp_path)
    notes = wiki.store.load().all_notes()
    cache = VectorCache(tmp_path / "vectors.sqlite")

    def search(model: str, emb: Embedder) -> None:
        NoteSearch(cache, emb, model).search(notes, notes, "parcels", 3)

    first, again, other, old = Embedder(), Embedder(), Embedder(), Embedder()
    search("model-a", first)
    search("model-a", again)
    search("model-b", other)
    search("", old)  # an embedder whose model the library does not know: the keys of the note's text alone

    assert len(first.seen) == len(NOTES) + 1
    assert again.seen == ["parcels"]  # same model: every vector served from the file
    assert len(other.seen) == len(NOTES) + 1  # another model: embedded again
    assert len(old.seen) == len(NOTES) + 1  # entries written without a model simply miss


def test_the_vectors_keep_their_rollback_journal_between_writes_and_a_purge_cuts_it(tmp_path: Path) -> None:
    from array import array

    cache = VectorCache(tmp_path / "vectors.sqlite")
    cache.put({"a": array("f", [1.0, 0.0])}, {"a"})
    cache.put({"b": array("f", [0.0, 1.0])}, {"a", "b"})
    journal = tmp_path / "vectors.sqlite-journal"
    assert journal.exists() and journal.stat().st_size > 0  # PERSIST: not made and deleted at every write
    cache.truncate_journal()
    assert journal.stat().st_size == 0 and set(cache.get(["a", "b", ""])) == {"a", "b"}


def test_an_embedder_that_gives_a_different_number_of_vectors_than_texts_is_a_configuration_error(tmp_path: Path) -> None:
    from llmw2.errors import ConfigError

    def short(texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0]]

    wiki = make(tmp_path, short)  # type: ignore[arg-type]

    with pytest.raises(ConfigError, match=r"the embedder returned 1 vectors for \d+ texts"):
        wiki.search("refund within thirty days", k=2)
