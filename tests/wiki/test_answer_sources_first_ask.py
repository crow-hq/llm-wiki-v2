# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Regression tests for first-ask `answer_sources` without full-tree load (per-copy/per-note hashed cache validated against
`SearchIndex`), plus `PassageIndex` and `Wiki.clear` robustness fixes. Fake models only."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2 import searchindex as si
from llmw2.bundle.origin import Origin
from llmw2.bundle.store import RACY_NS, WikiStore
from llmw2.bundle.tree import RAW
from llmw2.config import CrowConfig
from llmw2.passageindex import PASSAGES_FILE, PassageIndex
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_answer_sources import ANSWER, FILLER, PLACE, ask, raw_note


def _age(root: Path) -> None:
    old = time.time_ns() - 5 * RACY_NS
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            os.utime(Path(dirpath) / fn, ns=(old, old))


def _build_multi_note_wiki(bundle: Path, llm: FakeLLM, classifier: FakeClassifier, *, n_extra: int = 24) -> tuple[str, str]:
    """Multi-note wiki with `raw/` copies, including an archive note whose raw copy holds PLACE and a multi-version origin note."""
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    raw_note(wiki, "Zebra team", "The zebra team runs the widget launch. " * 3 + FILLER, "The zebra team was set up. " + FILLER)
    archive = raw_note(wiki, "Shipping archive", "Cargo manifests of the port, by quarter.", f"{FILLER} {PLACE} {FILLER}")
    # A note citing TWO versions of the same origin: only the latest copy belongs in latest_raws
    origin = Origin("local", "", "multi-doc.md")
    old_raw = wiki.store.save_raw(
        f"{FILLER} Old secret zebra meeting in Madrid OBSOLETE_TOKEN_99. {FILLER}",
        title="Multi version",
        resource=None,
        origin=origin,
    )
    new_raw = wiki.store.save_raw(
        f"{FILLER} Updated routine status for quarterly cargo review. {FILLER}",
        title="Multi version",
        resource=None,
        origin=origin,
    )
    with wiki.store.lock():
        root = wiki.store.load()
        multi = wiki.store.write_note(
            root,
            title="Multi version note",
            summary="Tracks a revised document.",
            body="Summary of the revised document.",
            tags=[],
            source={"resource": old_raw, "title": "Multi version", "origin": origin.to_dict()},
        )
        wiki.store.update_note(
            multi,
            title="Multi version note",
            summary="Tracks a revised document.",
            body="Summary of the revised document.",
            tags=[],
            source={"resource": new_raw, "title": "Multi version", "origin": origin.to_dict()},
        )
    for i in range(n_extra):
        raw_note(
            wiki,
            f"Zebra team meeting {i}",
            f"The zebra team met to review item {i}. {FILLER}",
            f"Minutes of item {i} review with routine notes.",
        )
    wiki.close()
    _age(bundle)
    # Build complete search + passages indexes on aged files
    builder = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    builder.build_index()
    builder.close()
    return archive, multi.rel


def test_first_ask_skips_store_load_and_matches_full_load_prompt_byte_for_byte(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive, _ = _build_multi_note_wiki(bundle, llm, classifier)

    # Fast path on a brand-new Wiki: store.load must NOT be called; note_at only loads selected + winners
    loads = 0
    note_ats: list[str] = []
    real_load = WikiStore.load
    real_note_at = WikiStore.note_at

    def count_load(self: WikiStore, *a: object, **kw: object) -> object:
        nonlocal loads
        loads += 1
        return real_load(self, *a, **kw)  # type: ignore[arg-type]

    def count_note_at(self: WikiStore, rel: str) -> object:
        note_ats.append(rel)
        return real_note_at(self, rel)

    monkeypatch.setattr(WikiStore, "load", count_load)
    monkeypatch.setattr(WikiStore, "note_at", count_note_at)

    fast_wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    try:
        fast_prompt, fast_ans = ask(fast_wiki, llm, f"In Lisbon [{archive}].")
    finally:
        fast_wiki.close()

    assert loads == 0, f"expected 0 store.load calls on indexed first ask, got {loads}"
    assert len(set(note_ats)) < 20, f"expected lazy winner loading, loaded {len(set(note_ats))} distinct notes"
    assert PLACE in fast_prompt
    assert "OBSOLETE_TOKEN_99" not in fast_prompt  # older version of same origin excluded by latest_raws

    # Full-load path on a brand-new Wiki (force raw_citers -> None)
    monkeypatch.setattr(si.SearchIndex, "raw_citers", lambda self, wait=1.0: None)
    loads = 0
    full_wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    try:
        full_prompt, full_ans = ask(full_wiki, llm, f"In Lisbon [{archive}].")
    finally:
        full_wiki.close()

    assert loads >= 1
    assert fast_prompt == full_prompt
    assert fast_ans.notes == full_ans.notes  # type: ignore[attr-defined]
    assert fast_ans.citations == full_ans.citations  # type: ignore[attr-defined]


def test_latest_raws_excludes_superseded_origin_copy_on_fast_path(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    _build_multi_note_wiki(bundle, llm, classifier, n_extra=4)

    monkeypatch.setattr(WikiStore, "load", lambda self: (_ for _ in ()).throw(AssertionError("store.load must not be called")))
    w = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    try:
        llm.add(ANSWER, "Answer.")
        w.ask("Where did the zebra team meet regarding OBSOLETE_TOKEN_99 in Madrid?")
        prompt = next(msgs[-1]["content"] for op, msgs in reversed(llm.calls) if op == ANSWER)
        assert "Old secret zebra meeting" not in prompt
    finally:
        w.close()


def test_hand_edit_invalidates_cached_said_on_fast_path(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive, _ = _build_multi_note_wiki(bundle, llm, classifier, n_extra=4)
    monkeypatch.setattr(si, "LISTING_LOOK", 0.0)

    # First ask reads PLACE from archive's raw copy (archive note does not say PLACE yet)
    w1 = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    try:
        p1, _ = ask(w1, llm)
        assert PLACE in p1
    finally:
        w1.close()

    # Hand-edit archive note on disk to say its source word-for-word (every passage, PLACE's among them: a passage is said only
    # whole, and PLACE shares one with the filler), then age past RACY_NS
    note_path = bundle / archive
    note_path.write_text(note_path.read_text(encoding="utf-8") + f"\n\n{FILLER} {PLACE} {FILLER}\n", encoding="utf-8")
    _age(bundle)

    # New Wiki: SearchIndex updates docs stamp/hash, PassageIndex invalidates cached said -> PLACE is no longer added as a passage
    loads = 0
    real_load = WikiStore.load

    def count_load(self: WikiStore, *a: object, **kw: object) -> object:
        nonlocal loads
        loads += 1
        return real_load(self, *a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(WikiStore, "load", count_load)
    w2 = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    try:
        p2, _ = ask(w2, llm)
        assert loads == 0
        # Because shipping-archive.md now states its source itself, `said` was invalidated and PLACE is NOT added as a source excerpt
        # (an excerpt is the paragraph after its heading: the note's own text, PLACE included, may come after another note's excerpt)
        assert not [e for e in re.findall(r"Source excerpt:\n\n(.*?)(?:\n\n|$)", p2, re.S) if PLACE in e]
    finally:
        w2.close()


def test_passages_db_privacy_no_plaintext_note_paths_and_zero_bytes_after_purge(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    secret_origin = Origin("local", "", "confidential-dossier.md")
    secret_word = "ZIRCONIUM_SECRET_7741"
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    raw_note(wiki, "Public topic", "General summary text. " + FILLER, "General public raw source.")
    raw = wiki.store.save_raw(
        f"{FILLER} Confidential finding {secret_word} recorded in vault. {FILLER}",
        title="Confidential Dossier",
        resource=None,
        origin=secret_origin,
    )
    with wiki.store.lock():
        wiki.store.write_note(
            wiki.store.load(),
            title="Confidential Dossier",
            summary="Private dossier summary.",
            body="Private dossier body.",
            tags=[],
            source={"resource": raw, "title": "Confidential Dossier", "origin": secret_origin.to_dict()},
        )
    wiki.close()
    _age(bundle)

    w = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    try:
        w.build_index()
        ask(w, llm)
        db_bytes = (bundle / PASSAGES_FILE).read_bytes()
        # Privacy: no plaintext note path or title in passages-v1.sqlite
        assert b"confidential-dossier.md" not in db_bytes
        assert b"Confidential Dossier" not in db_bytes
        assert b"public-topic.md" not in db_bytes
        # Purge the secret origin and check 0 bytes remain across DB, WAL, SHM
        w.purge(secret_origin.key)
        for suffix in ("", "-wal", "-shm"):
            f = Path(f"{bundle / PASSAGES_FILE}{suffix}")
            if f.exists():
                blob = f.read_bytes()
                assert secret_word.lower().encode() not in blob.lower()
                assert b"confidential-dossier" not in blob.lower()
    finally:
        w.close()


def test_partial_or_absent_search_index_falls_back_cleanly(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive, _ = _build_multi_note_wiki(bundle, llm, classifier, n_extra=4)

    # Simulate partial (incomplete) search index by deleting meta 'complete'
    idx_path = bundle / si.INDEX_FILE
    with contextlib.closing(sqlite3.connect(idx_path)) as db, db:  # `with db` commits, `closing` closes
        db.execute("DELETE FROM meta WHERE k = 'complete'")

    loads = 0
    real_load = WikiStore.load

    def count_load(self: WikiStore, *a: object, **kw: object) -> object:
        nonlocal loads
        loads += 1
        return real_load(self, *a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(WikiStore, "load", count_load)
    monkeypatch.setattr(si, "BUILD_WINDOW", 0.0)  # keep background build partial so raw_citers() returns None
    w = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    try:
        prompt, _ = ask(w, llm, f"In Lisbon [{archive}].")
        assert loads >= 1
        assert PLACE in prompt
    finally:
        w.close()


# -- PassageIndex & Wiki.clear regressions -------------------------------------------------------------------------------------


def test_passage_index_format_init_is_safe_under_concurrent_open(tmp_path: Path) -> None:
    """Concurrent connections opening a fresh or upgraded passages DB must not race on DROP TABLE."""
    errors: list[BaseException] = []

    def opener() -> None:
        try:
            idx = PassageIndex(tmp_path)
            try:
                assert len(idx) == 0
            finally:
                idx.close()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=opener) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert not errors


def test_passage_index_corrupt_moves_wal_and_shm_and_forget_cleans_bad_even_when_unmade(tmp_path: Path) -> None:
    store = WikiStore(tmp_path, actor="test")
    store.init()
    db_path = tmp_path / PASSAGES_FILE
    # Build a real WAL-mode SQLite file, corrupt its main DB while leaving WAL/SHM on disk
    init_idx = PassageIndex(tmp_path)
    store.save_raw("Initial copy text for WAL creation.", title="init", resource=None)
    init_idx.sync(store)
    init_idx.close()
    db_path.write_bytes(b"not a sqlite database at all" * 20)
    Path(f"{db_path}-wal").write_bytes(b"stale wal bytes")
    Path(f"{db_path}-shm").write_bytes(b"stale shm bytes")

    idx = PassageIndex(tmp_path)
    try:
        assert len(idx) == 0  # recovers cleanly by moving DB (+ WAL/SHM if still present) aside
        assert Path(f"{db_path}.bad").exists()
        assert not Path(f"{db_path}-wal").exists() or Path(f"{db_path}-wal").read_bytes() != b"stale wal bytes"
    finally:
        idx.close()

    # Delete the main DB so `made()` is False, place a `.bad` sidecar, and verify `forget()` removes all `.bad` files
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    Path(f"{db_path}-wal.bad").write_bytes(b"leftover bad wal")
    fresh = PassageIndex(tmp_path)
    try:
        assert not fresh.made()
        assert fresh.forget(store)
        assert list(db_path.parent.glob(f"{db_path.name}*.bad")) == []
    finally:
        fresh.close()


def test_passage_index_sync_handles_vanished_file_and_racy_raw_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = WikiStore(tmp_path, actor="test")
    store.init()
    raw1 = store.save_raw("First copy text.", title="first", resource=None)
    raw2 = store.save_raw("Second copy text.", title="second", resource=None)
    idx = PassageIndex(tmp_path)
    try:
        # Simulate concurrent deletion of raw2 between scandir and entry.stat()
        from llmw2 import passageindex as pi

        real_listing = pi._listing

        class _GhostEntry:
            def __init__(self, name: str) -> None:
                self.name = name

            def stat(self) -> os.stat_result:
                raise FileNotFoundError(self.name)

        monkeypatch.setattr(pi, "_listing", lambda folder: [*real_listing(folder), _GhostEntry("ghost.md")])
        idx.sync(store)
        assert idx.states([raw1, raw2]) == {raw1: 0, raw2: 0}
        # Because raw/ was just written (< RACY_NS), _listed stays -1 so a same-tick addition is seen on next sync
        assert idx._listed == -1
    finally:
        idx.close()


def test_wiki_clear_closes_index_handles_and_passage_index_detects_replaced_file(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    raw_note(wiki, "Zebra team", "Zebra team met to plan.", "Zebra team raw text.")
    ask(wiki, llm)
    assert wiki._sources.passages.made()

    # clear() must close _search and _sources cleanly (no Windows file-lock errors)
    wiki.clear()
    assert wiki._sources.passages._db is None

    # Also verify PassageIndex._open detects external deletion/replacement of its SQLite file
    raw_note(wiki, "Beta", "Beta body.", "Beta raw text.")
    wiki._sources.passages.sync(wiki.store, again=True)
    assert len(wiki._sources.passages) >= 1
    db_path = bundle / PASSAGES_FILE
    old_db = wiki._sources.passages._db
    assert old_db is not None
    # Replace DB file from another handle after closing or on POSIX/Windows via a second PassageIndex
    wiki._sources.passages.close()
    assert not (bundle / RAW / "nonexistent.md").exists()
    db_path.unlink(missing_ok=True)
    assert not wiki._sources.passages.made()
    wiki._sources.passages.sync(wiki.store, again=True)
    assert len(wiki._sources.passages) >= 1
    wiki.close()


def test_copies_indexed_cold_notes_table_populates_cache_and_second_ask_hits_it(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When `SearchIndex` is complete but `passages-v1.sqlite` has an empty `notes` table (no `build_index` priming),
    the first `ask` exercises the uncached `else:` branch of `copies_indexed` without `store.load()`, populates `notes`,
    and a second `ask` from a new `Wiki` hits the warm `notes` cache with identical prompt output."""
    archive, _ = _build_multi_note_wiki(bundle, llm, classifier, n_extra=24)
    # Remove passages-v1.sqlite so `notes` is cold while SearchIndex remains complete
    for suffix in ("", "-wal", "-shm"):
        Path(f"{bundle / PASSAGES_FILE}{suffix}").unlink(missing_ok=True)

    loads = 0
    note_ats: list[str] = []
    real_load = WikiStore.load
    real_note_at = WikiStore.note_at

    def count_load(self: WikiStore, *a: object, **kw: object) -> object:
        nonlocal loads
        loads += 1
        return real_load(self, *a, **kw)  # type: ignore[arg-type]

    def count_note_at(self: WikiStore, rel: str) -> object:
        note_ats.append(rel)
        return real_note_at(self, rel)

    monkeypatch.setattr(WikiStore, "load", count_load)
    monkeypatch.setattr(WikiStore, "note_at", count_note_at)

    w1 = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    try:
        p1, _ = ask(w1, llm, f"In Lisbon [{archive}].")
    finally:
        w1.close()

    assert loads == 0
    assert PLACE in p1
    cold_note_ats = len(set(note_ats))
    with contextlib.closing(sqlite3.connect(bundle / PASSAGES_FILE)) as db, db:  # `with db` commits, `closing` closes
        cached_count = db.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    assert cached_count >= 10  # cold path populated `notes` for all non-front aged notes

    # Second ask from a brand-new Wiki hits the warm `notes` table and reads far fewer notes
    note_ats.clear()
    w2 = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    try:
        p2, _ = ask(w2, llm, f"In Lisbon [{archive}].")
    finally:
        w2.close()

    assert loads == 0
    assert p2 == p1
    assert len(set(note_ats)) < cold_note_ats


def test_hand_edit_of_non_front_note_invalidates_cached_said_and_recomputes(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hand-editing a note that is NOT in `front` invalidates its cached `notes` row via `SearchIndex.docs`,
    triggers the `else:` reload branch in `copies_indexed`, and recomputes `said` without calling `store.load()`."""
    detail = "The quartz depot opened in Antwerp on Tuesday morning."
    question = "zebra team widget launch alpha0 beta1 gamma2 Antwerp"
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    for i in range(20):
        raw_note(
            wiki,
            f"Zebra launch {i}",
            "zebra team widget launch alpha0 beta1 gamma2 Antwerp " * 6 + FILLER,
            f"Routine administrative memo number {i}.",
        )
    archive = raw_note(wiki, "Port ledger", "Quarterly cargo ledger.", detail)
    wiki.close()
    _age(bundle)

    builder = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    builder.build_index()
    builder.close()

    monkeypatch.setattr(si, "LISTING_LOOK", 0.0)
    w1 = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    try:
        assert archive not in [h.path for h in w1.search(question, k=16)]
        llm.add(ANSWER, "Answer.")
        w1.ask(question)
        p1 = next(msgs[-1]["content"] for op, msgs in reversed(llm.calls) if op == ANSWER)
        assert detail in p1
    finally:
        w1.close()

    # Hand-edit the non-front note to include `detail` verbatim, then age past RACY_NS
    note_path = bundle / archive
    note_path.write_text(note_path.read_text(encoding="utf-8") + f"\n\n{detail}\n", encoding="utf-8")
    _age(bundle)

    loads = 0
    real_load = WikiStore.load

    def count_load(self: WikiStore, *a: object, **kw: object) -> object:
        nonlocal loads
        loads += 1
        return real_load(self, *a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(WikiStore, "load", count_load)
    w2 = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    try:
        assert archive not in [h.path for h in w2.search(question, k=16)]
        llm.add(ANSWER, "Answer.")
        w2.ask(question)
        p2 = next(msgs[-1]["content"] for op, msgs in reversed(llm.calls) if op == ANSWER)
        assert loads == 0
        assert "Source excerpt" not in p2 or detail not in p2.split("Source excerpt", 1)[1]
    finally:
        w2.close()


def test_racy_notes_are_not_persisted_in_notes_table(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither `prime_notes` nor `copies_indexed` persists a `notes` row while a note's mtime is within `RACY_NS`."""
    from llmw2 import passageindex as pi

    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    rel = raw_note(wiki, "Fresh note", "Fresh summary.", "Fresh raw body.")
    # Force a huge RACY_NS so the newly written note is guaranteed racy even on slow disks
    monkeypatch.setattr(pi, "RACY_NS", 60_000_000_000)
    monkeypatch.setattr(si, "RACY_NS", 60_000_000_000)
    try:
        wiki._sources.passages.sync(wiki.store, again=True)
        wiki._sources.prime(wiki.store, wiki.store.load().all_notes(), sync=False)
        with contextlib.closing(sqlite3.connect(bundle / PASSAGES_FILE)) as db, db:  # `with db` commits, `closing` closes
            assert db.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 0

        wiki._search.complete(wiki.store)
        citers = wiki._search.index.raw_citers()
        assert citers is not None and rel in citers
        copies, unread = wiki._sources.copies_indexed(wiki.store, [], citers)
        assert len(copies) == 1 and unread == 0
        with contextlib.closing(sqlite3.connect(bundle / PASSAGES_FILE)) as db, db:  # `with db` commits, `closing` closes
            assert db.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 0

        # Once the note ages past RACY_NS, `prime` persists its hashed row
        _age(bundle)
        monkeypatch.setattr(pi, "RACY_NS", RACY_NS)
        wiki._sources.prime(wiki.store, wiki.store.load().all_notes(), sync=False)
        with contextlib.closing(sqlite3.connect(bundle / PASSAGES_FILE)) as db, db:  # `with db` commits, `closing` closes
            assert db.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 1
    finally:
        wiki.close()


def test_lazy_copy_head_said_cache_miss_and_bad_copy_in_copies_indexed(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    """Exercise `head()` on lazy `Copy`, `_said_by()` cache misses (with and without `body_hash` and vanished note),
    and `BAD` raw copies across both `front` and non-`front` branches of `copies_indexed`."""
    from llmw2.agents.reading import Copy

    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    rel_ok = raw_note(wiki, "Alpha note", "Alpha summary.", f"{FILLER} Alpha unique signal 42. {FILLER}")
    rel_other = raw_note(wiki, "Beta note", "Beta summary.", f"{FILLER} Beta unique signal 99. {FILLER}")
    rel_bad = raw_note(wiki, "Broken note", "Broken summary.", "Will be corrupted.")
    note_ok = wiki.store.note_at(rel_ok)
    note_other = wiki.store.note_at(rel_other)
    note_bad = wiki.store.note_at(rel_bad)
    assert note_ok is not None and note_other is not None and note_bad is not None
    raw_ok = "/" + note_ok.frontmatter["sources"][0]["resource"].lstrip("/")
    raw_other = "/" + note_other.frontmatter["sources"][0]["resource"].lstrip("/")
    raw_bad = "/" + note_bad.frontmatter["sources"][0]["resource"].lstrip("/")
    # Corrupt raw_bad so PassageIndex marks it BAD
    (bundle / raw_bad.lstrip("/")).write_bytes(b"\xff\xfe\x00\x00invalid-utf8")
    _age(bundle)

    try:
        wiki._search.complete(wiki.store)
        wiki._sources.passages.sync(wiki.store, again=True)
        citers = wiki._search.index.raw_citers()
        assert citers is not None

        # BAD copy in `front` + uncached non-front notes
        copies_front, unread_front = wiki._sources.copies_indexed(wiki.store, [note_bad], citers)
        assert unread_front == 1 and len(copies_front) == 2

        # BAD copy in non-`front`: first call (uncached else:) and second call (cached if:)
        copies_uncached, unread_uncached = wiki._sources.copies_indexed(wiki.store, [], citers)
        assert unread_uncached == 1 and len(copies_uncached) == 2
        copies_cached, unread_cached = wiki._sources.copies_indexed(wiki.store, [], citers)
        assert unread_cached == 1 and len(copies_cached) == 2

        # head() on lazy Copy resolves its note lazily; vanished note returns None cleanly
        resolved: list[str] = []

        def load_ok() -> object:
            resolved.append(rel_ok)
            return note_ok

        lazy_ok = Copy(raw_ok, "", load=load_ok, body_hash=b"\x01" * 16)  # type: ignore[arg-type]
        head_out = wiki._sources.passages.head(lazy_ok)
        assert head_out is not None and head_out[0].note is note_ok
        assert resolved == [rel_ok]
        assert wiki._sources.passages.head(Copy(raw_other, "", load=lambda: None, body_hash=b"\x02" * 16)) is None

        # _said_by() cache misses on lazy Copy: body_hash=None, body_hash set (uncached in DB), and vanished note
        pi = wiki._sources.passages
        with pi._lock:
            db = pi._open()
            k_ok = pi._kept()[next(iter(k for k, v in pi._kept().items() if v.state == 0))]
            db.execute("DELETE FROM said")
            pi._said.clear()
            pi._said_all = False
            c_no_hash = Copy(raw_ok, "", load=lambda: note_ok)
            pi._said_by(db, k_ok.id, raw_ok, c_no_hash)
            assert c_no_hash.note is note_ok

            db.execute("DELETE FROM said")
            pi._said.clear()
            c_with_hash = Copy(raw_ok, "", load=lambda: note_ok, body_hash=b"\x03" * 16)
            pi._said_by(db, k_ok.id, raw_ok, c_with_hash)
            assert c_with_hash.note is note_ok

            c_gone_no_hash = Copy(raw_ok, "", load=lambda: None)
            assert pi._said_by(db, k_ok.id, raw_ok, c_gone_no_hash) == frozenset()
            c_gone_with_hash = Copy(raw_ok, "", load=lambda: None, body_hash=b"\x04" * 16)
            assert pi._said_by(db, k_ok.id, raw_ok, c_gone_with_hash) == frozenset()
    finally:
        wiki.close()


def test_discard_file_failure_falls_back_to_memory_instead_of_reopening_beside_stale_wal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If moving a corrupt DB's `-wal` sidecar fails, `_discard_file()` returns False and `_open()` falls back to
    `:memory:` rather than creating a fresh on-disk DB beside the stale `-wal`."""
    from llmw2 import passageindex as pi

    assert PassageIndex(None)._discard_file() is False

    store = WikiStore(tmp_path, actor="test")
    store.init()
    db_path = tmp_path / PASSAGES_FILE
    init_idx = PassageIndex(tmp_path)
    store.save_raw("Seed text for WAL creation.", title="seed", resource=None)
    init_idx.sync(store)
    init_idx.close()

    db_path.write_bytes(b"corrupt database header" * 20)
    wal_path = Path(f"{db_path}-wal")
    wal_path.write_bytes(b"stale locked wal bytes")

    real_replace = os.replace

    def locked_wal_replace(src: object, dst: object) -> None:
        if Path(str(src)) == wal_path:
            raise PermissionError("locked -wal")
        real_replace(str(src), str(dst))
        if Path(str(src)) == db_path:
            # Ensure -wal is present on disk (as when another process holds it open so SQLite could not unlink it)
            wal_path.write_bytes(b"stale locked wal bytes")

    monkeypatch.setattr(os, "replace", locked_wal_replace)
    monkeypatch.setattr(pi.time, "sleep", lambda _s: None)

    idx = PassageIndex(tmp_path)
    try:
        assert len(idx) == 0
        # Fell back to :memory: instead of opening a fresh on-disk DB beside stale -wal
        assert idx._db is not None and idx._db_id is None
        assert not db_path.exists() and wal_path.exists()
    finally:
        idx.close()


def test_copy_resolve_is_thread_safe_and_vanished_copy_eq_hash_do_not_raise(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    """`Copy.resolve()` invokes its loader at most once under concurrent threads, and `__eq__`/`__hash__` do not raise
    `FileNotFoundError` when a lazy note has disappeared from disk."""
    from llmw2.agents.reading import Copy

    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    rel = raw_note(wiki, "Thread note", "Thread summary.", "Thread raw body.")
    note = wiki.store.note_at(rel)
    assert note is not None
    wiki.close()

    calls = 0
    barrier = threading.Barrier(8)

    def slow_loader() -> object:
        nonlocal calls
        calls += 1
        time.sleep(0.05)
        return note

    lazy = Copy("/raw/thread.md", "", load=slow_loader, body_hash=b"\x01" * 16)  # type: ignore[arg-type]
    results: list[object] = []

    def worker() -> None:
        barrier.wait()
        results.append(lazy.resolve())

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert calls == 1
    assert len(results) == 8 and all(r is note for r in results)

    # Vanished lazy note: __eq__ and __hash__ succeed without raising; .note still raises FileNotFoundError
    gone1 = Copy("/raw/gone.md", "", load=lambda: None)
    gone2 = Copy("/raw/gone.md", "", load=lambda: None)
    other = Copy("/raw/other.md", "", load=lambda: None)
    assert gone1 == gone2
    assert gone1 != other
    assert (gone1 == "not-a-copy") is False
    assert hash(gone1) == hash(gone2)
    assert len({gone1, gone2, other}) == 2
    with pytest.raises(FileNotFoundError):
        _ = gone1.note


def test_passage_index_helper_edge_cases_and_empty_kept(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover defensive helpers and edge branches in `passageindex.py`: `_parse_stamp`, `_note_file_stamp`,
    empty `kept` in `copies_indexed`, duplicate raw across notes + `with_status`, `forget()` errors, and `_open()` OSError."""
    from dataclasses import replace

    from llmw2 import passageindex as pi

    # _parse_stamp malformed inputs
    assert pi._parse_stamp("1:2") is None
    assert pi._parse_stamp("notint:2:3") is None
    assert pi._parse_stamp("10:20:30") == (10, 20, 30)

    # _ident on None / missing path
    mem = PassageIndex(None)
    assert mem._ident() is None
    assert mem.made() is True
    mem.close()

    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    try:
        # Empty `kept` (no raw/ copies yet) returns ([], 0); sync handles missing raw/ dir and repeated mtime
        copies, unread = wiki._sources.copies_indexed(wiki.store, [], {})
        assert copies == [] and unread == 0
        wiki._sources.passages.sync(wiki.store)  # hits early return when listed == self._listed
        wiki._sources.passages.written(wiki.store, None)  # full sync path

        rel1 = raw_note(wiki, "First note", "First summary.", "Shared raw text.")
        note1 = wiki.store.note_at(rel1)
        assert note1 is not None
        raw_rel = note1.frontmatter["sources"][0]["resource"]
        # Second note citing the exact same raw copy
        with wiki.store.lock():
            wiki.store.write_note(
                wiki.store.load(),
                title="Second note",
                summary="Second summary.",
                body="Second body.",
                tags=[],
                source={"resource": raw_rel, "title": "Shared"},
            )
        _age(bundle)

        # _note_file_stamp with note.stamp is None (reads os.stat) and missing file (returns None)
        racy_before = time.time_ns() - RACY_NS
        unstamped = replace(note1, stamp=None)
        assert pi._note_file_stamp(unstamped, racy_before) is not None
        missing = replace(note1, stamp=None, path=bundle / "does-not-exist.md")
        assert pi._note_file_stamp(missing, racy_before) is None

        # Sources.prime(..., sync=True) path
        wiki._sources.prime(wiki.store, [note1], sync=True)

        # copies_indexed with with_status callback, duplicate raw across two non-front notes, and a vanished citer
        wiki._search.complete(wiki.store)
        wiki._sources.passages.sync(wiki.store, again=True)
        citers = dict(wiki._search.index.raw_citers() or {})
        citers["vanished-note.md"] = ((1, 10, 0), "deadhash", [raw_rel])
        status_seen: list[str] = []

        def tag_status(notes: list[object]) -> list[object]:
            status_seen.extend(getattr(n, "rel", "") for n in notes)
            return notes

        copies, unread = wiki._sources.copies_indexed(wiki.store, [], citers, with_status=tag_status)  # type: ignore[arg-type]
        assert len(copies) == 1 and unread == 0 and len(status_seen) == 1
        # Cached hit invokes lazy loader with with_status when resolved
        copies2, unread2 = wiki._sources.copies_indexed(wiki.store, [], citers, with_status=tag_status)  # type: ignore[arg-type]
        assert len(copies2) == 1 and unread2 == 0 and copies2[0].resolve() is not None
        assert len(status_seen) == 2

        # Sources.read() handles missing and corrupt raw files
        ghost_note = replace(note1, frontmatter={**note1.frontmatter, "sources": [{"resource": "/raw/missing-copy.md"}]})
        assert wiki._sources.read(wiki.store, [ghost_note]) == ([], 0)
        corrupt_raw = bundle / RAW / "20260101-000000-corrupt-read.md"
        corrupt_raw.write_bytes(b"\xff\xfe\x00\x00bad")
        bad_note = replace(note1, frontmatter={**note1.frontmatter, "sources": [{"resource": f"/{RAW}/{corrupt_raw.name}"}]})
        assert wiki._sources.read(wiki.store, [bad_note]) == ([], 1)
        corrupt_raw.unlink()

        # Sources.written / Sources.forget catch unexpected exceptions without raising
        monkeypatch.setattr(wiki._sources.passages, "written", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
        wiki._sources.written(wiki.store, [rel1])
        monkeypatch.setattr(wiki._sources.passages, "forget", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
        assert wiki._sources.forget(wiki.store) is False
        monkeypatch.undo()

        # _open OSError falls back to :memory:
        bad_idx = PassageIndex(bundle)
        monkeypatch.setattr(Path, "mkdir", lambda *a, **kw: (_ for _ in ()).throw(OSError("ro fs")))
        try:
            db = bad_idx._open()
            assert db is not None and bad_idx._db_id is None
        finally:
            bad_idx.close()
        monkeypatch.undo()

        # forget() handles unlink OSError cleanly (returns False)
        bad_file = bundle / f"{PASSAGES_FILE}.bad"
        bad_file.write_bytes(b"locked")
        real_unlink = Path.unlink

        def fail_bad_unlink(self: Path, *a: object, **kw: object) -> None:
            if self == bad_file:
                raise OSError("cannot unlink")
            real_unlink(self, *a, **kw)  # type: ignore[arg-type]

        monkeypatch.setattr(Path, "unlink", fail_bad_unlink)
        assert wiki._sources.passages.forget(wiki.store) is False
        monkeypatch.undo()
        bad_file.unlink(missing_ok=True)
    finally:
        wiki.close()
