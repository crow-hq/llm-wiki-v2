# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Client-mode MCP filing reuses parsed notes (`WikiStore._parsed`) and the BM25 cache (`Wiki._lexical`) across
runs, reloads notes edited on disk, evicts deleted/purged notes from every cache, and stays thread-safe."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import itertools
import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

from llmw2 import Wiki
from llmw2 import filer as F
from llmw2.agents import steps_crow
from llmw2.bundle import document as document_module
from llmw2.bundle.store import WikiStore
from llmw2.memory import Memory
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_batch_session import aged
from tests.wiki.test_memory import client, client_wiki, through
from tests.wiki.test_memory_client_journal import file, session


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(F, "IDLE_POLL", 0.01)


def _seed(wiki: Wiki, *, main: int = 30, extra: int = 4) -> list[Path]:
    """Create aged notes under `/ops`, with `main` (> MATCH_TOP/RELATE_TOP) in `/ops/sub0` (the routed folder)."""
    paths: list[Path] = []
    ops, _ = wiki.store.create_folder(wiki.store.load(), "ops", "Operations.", log_it=False)
    for s, count in enumerate((main, extra)):
        sub, _ = wiki.store.create_folder(ops, f"sub{s}", f"Subfolder {s} topics.", log_it=False)
        for i in range(count):
            note = wiki.store.write_note(
                sub,
                title=f"Seed {s}-{i}",
                summary=f"Summary of seed {s}-{i}.",
                body=f"Seed content alpha{s} beta{i} for sub {s}.",
                tags=[],
                source={"resource": f"/raw/seed-{s}-{i}.md"},
            )
            paths.append(note.path)
    wiki.store._parsed.clear()
    aged(wiki.store)
    return paths


def _responder() -> Any:
    """Client responder: routes into `/ops/sub0`, declines merges/links, writes a distinct note each time."""
    seq = itertools.count(1)

    def answer(request: dict[str, Any]) -> str:
        if request["kind"] == "decide":
            questions = json.loads(request["prompt"].split("<questions>\n", 1)[1].split("\n</questions>", 1)[0])
            picked: dict[str, Any] = {}
            for k, q in questions.items():
                if q["type"] == "choice":
                    keys = list(q["criteria"])
                    choice = next((c for c in keys if "sub0" in c), None) or next((c for c in keys if "ops" in c), keys[0])
                    picked[k] = {choice: 1.0}
                else:
                    picked[k] = 0.0
            return json.dumps({"answers": picked})
        if request["step"] == "librarian/name_folder":
            return client(request)
        n = next(seq)
        return json.dumps({"title": f"Filed {n}", "summary": f"Filed note {n}.", "tags": [], "body": f"Filed text {n}."})

    return answer


def test_two_client_filings_read_unchanged_notes_once_reload_edited_and_evict_deleted(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = client_wiki(bundle, llm, classifier, max_depth=2)
    memory = Memory(lambda: wiki)
    try:
        seeded = _seed(wiki)
        seeded_set = {str(p) for p in seeded}
        respond = _responder()

        reads: list[str] = []
        real_read = document_module.OKFDocument.read.__func__

        def counting(cls: Any, path: Any) -> Any:
            reads.append(str(Path(path)))
            return real_read(cls, path)

        monkeypatch.setattr(document_module.OKFDocument, "read", classmethod(counting))

        rank_calls = 0
        real_rank = wiki._lexical.rank

        def counting_rank(*args: Any, **kwargs: Any) -> list[str]:
            nonlocal rank_calls
            rank_calls += 1
            return real_rank(*args, **kwargs)

        monkeypatch.setattr(wiki._lexical, "rank", counting_rank)

        closest_shared: list[bool] = []
        real_closest = steps_crow._closest

        def tracking_closest(ctx: Any, *args: Any, **kwargs: Any) -> Any:
            before = rank_calls
            out = real_closest(ctx, *args, **kwargs)
            if rank_calls > before:
                closest_shared.append(ctx.lexical_index is wiki._lexical)
            return out

        monkeypatch.setattr(steps_crow, "_closest", tracking_closest)

        # First filing in client mode: fresh ClientFiling warms both store._parsed and wiki._lexical
        session(memory, ("remember", {"text": "First client entry alpha0.", "key": "k-first"}))
        done1, _ = file(memory, respond)
        assert done1.structured_content["queue"] == 0
        counts1 = Counter(p for p in reads if p in seeded_set)
        assert counts1 == {str(p): 1 for p in seeded}
        assert seeded_set <= set(wiki.store._parsed)
        assert closest_shared and all(closest_shared)
        assert len(wiki._lexical) >= 24

        # Second filing in client mode: a brand-new ClientFiling reuses both caches; unchanged notes are NOT read again
        ranked_before_second = len(closest_shared)
        session(memory, ("remember", {"text": "Second client entry beta1.", "key": "k-second"}))
        done2, _ = file(memory, respond)
        assert done2.structured_content["queue"] == 0
        assert len(closest_shared) > ranked_before_second and all(closest_shared)
        counts_both = Counter(p for p in reads if p in seeded_set)
        assert counts_both == {str(p): 1 for p in seeded}

        # Edit one seeded note on disk between filings: only that note is read again
        edited = seeded[0]
        edited.write_bytes(edited.read_bytes().replace(b"Seed content", b"Edited content on disk"))
        reads.clear()
        session(memory, ("remember", {"text": "Third client entry gamma2.", "key": "k-third"}))
        done3, _ = file(memory, respond)
        assert done3.structured_content["queue"] == 0
        seeded_reads_after_edit = [p for p in reads if p in seeded_set]
        assert set(seeded_reads_after_edit) == {str(edited)}  # a note just edited is read by each pass of the section
        loaded = wiki.store.note_at(edited.relative_to(bundle).as_posix())
        assert loaded is not None and "Edited content on disk" in loaded.body

        # Delete an unedited seeded note (one indexed in _lexical too) via MCP delete_note: evicted from both _parsed and _lexical
        victim = next(p for p in seeded if p != edited and p.relative_to(bundle).as_posix() in wiki._lexical._bm25)
        victim_rel = victim.relative_to(bundle).as_posix()
        assert str(victim) in wiki.store._parsed
        assert victim_rel in wiki._lexical._bm25
        (deleted,) = session(memory, ("delete_note", {"path": victim_rel, "confirm": True}))
        assert not deleted.is_error
        assert str(victim) not in wiki.store._parsed
        assert victim_rel not in wiki._lexical._bm25
        assert victim_rel not in wiki._lexical._digests

        # Forget (purge) a remembered memory via client-mode MCP: purged note is in neither cache
        filed_rel = next(n.rel for n in wiki.store.load().all_notes() if n.title == "Filed 1")
        filed_path = bundle / filed_rel
        wiki._lexical.rank("filed", {filed_rel: "Filed text 1."}, prune=False)
        assert filed_rel in wiki._lexical._bm25
        purged, _ = through(memory, "forget", {"key": "k-first", "confirm": True}, respond)
        assert not purged.is_error
        assert str(filed_path) not in wiki.store._parsed
        assert filed_rel not in wiki._lexical._bm25
        assert filed_rel not in wiki._lexical._digests
    finally:
        memory.close()
        wiki.close()


def test_borrowed_parsed_cache_shares_eviction_epoch_and_is_thread_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = WikiStore(tmp_path / "w", actor="test")
    owner.init()
    folder, _ = owner.create_folder(owner.load(), "area", "Area.", log_it=False)
    for i in range(10):
        owner.write_note(folder, title=f"N{i}", summary="s", body=f"Body {i}.", tags=[], source={"resource": f"/raw/{i}.md"})
    aged(owner)

    borrower = WikiStore(tmp_path / "w", actor="test")
    borrower.borrow_parsed(owner)
    assert borrower._parsed is owner._parsed

    # First session on borrower fills the shared cache because _parsed_shared is True
    with borrower.session():
        root = borrower.load()
    assert len(owner._parsed) == 10
    victim = root.all_notes()[0]

    # Concurrent unlocked load on borrower while owner deletes victim: victim must NOT be restored
    real_load = borrower._load_folder
    entered = threading.Event()
    proceed = threading.Event()

    def paused_load(*args: Any, **kwargs: Any) -> Any:
        res = real_load(*args, **kwargs)
        entered.set()
        proceed.wait(timeout=5.0)
        return res

    monkeypatch.setattr(borrower, "_load_folder", paused_load)
    t = threading.Thread(target=borrower.load)
    t.start()
    assert entered.wait(timeout=5.0)
    owner.delete_note(victim.rel)
    assert str(victim.path) not in owner._parsed
    assert str(victim.path) not in borrower._parsed
    proceed.set()
    t.join(timeout=5.0)
    assert str(victim.path) not in owner._parsed
    assert str(victim.path) not in borrower._parsed
    monkeypatch.undo()

    # Concurrent loads across threads on owner and borrower never raise or corrupt the shared dict
    def worker(i: int) -> int:
        store = owner if i % 2 == 0 else borrower
        total = 0
        for _ in range(15):
            total += len(store.load().all_notes())
        return total

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = [f.result() for f in [pool.submit(worker, i) for i in range(6)]]
    assert all(r == 15 * 9 for r in results)
