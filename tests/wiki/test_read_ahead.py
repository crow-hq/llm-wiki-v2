# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Before the first write of a process asks for the wiki's lock, the tree is read and the values of its notes are computed
(`WikiStore.read_ahead`, `linking.warm`): under the lock only what changed since is read again."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from llmw2 import Item
from llmw2.agents import linking
from llmw2.bundle.document import OKFDocument
from llmw2.bundle.filelock import WaitBudget
from tests.wiki.test_ask_outside_lock import Client, client_wiki

CODE = "QZX-48213"  # a rare value: what links the incoming note to the one that holds it
INCOMING = f"Larkspur parcels\n\nThe courier larkspur brings the parcels of order {CODE} on Fridays."


@pytest.fixture
def old_wiki(tmp_path: Path) -> Path:
    """Notes long enough on disk to be trusted by their stamp."""
    wiki = client_wiki(tmp_path, Client())
    wiki.init()
    alpha = wiki.create_folder("/", "alpha", "Notes of alpha.")
    beta = wiki.create_folder("/", "beta", "Notes of beta.")
    with wiki.store.lock():
        for i in range(12):
            wiki.store.write_note(
                alpha if i % 2 else beta, slug=f"note-{i}", title=f"Note {i}", summary="A note.", body=f"Roasting profile {i}.",
                tags=[], source={"resource": f"/raw/note-{i}.md"},
            )
    wiki.close()
    then = time.time() - 60
    for path in [tmp_path, *tmp_path.rglob("*")]:
        os.utime(path, (then, then))  # the folders too: a session trusts only an old one
    linking._cache.clear()
    linking._indexes.clear()
    return tmp_path


def test_the_first_write_reads_the_notes_and_computes_their_values_with_the_lock_free(
    old_wiki: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = client_wiki(old_wiki, Client(merge=False))
    read, values, under = OKFDocument.read, linking.note_values, []
    index_lock_taken = []

    def reading(path: Path) -> OKFDocument:
        if path.name.startswith("note-") and not wiki.store.lock_is_free():
            under.append(path.name)
        return read(path)

    def valued(note: Any) -> frozenset[str]:
        if wiki.store.lock_is_free():
            index_lock_taken.append(linking._lock.locked())  # another thread's `rare_scores` must not wait for this
        return values(note)

    monkeypatch.setattr(OKFDocument, "read", staticmethod(reading))
    monkeypatch.setattr(linking, "note_values", valued)

    assert wiki.ingest(INCOMING).action == "created"

    assert under == [], "old notes read again under the lock"
    assert len(index_lock_taken) == 12 and not any(index_lock_taken)


def changed_between(wiki: Any, change: Callable[[], None]) -> None:
    """`change` happens after the reading ahead, before the lock is asked for."""
    ahead = wiki.store.read_ahead

    def then(*args: Any) -> None:
        ahead(*args)
        assert wiki.store.lock_is_free()
        change()

    wiki.store.read_ahead = then


@pytest.mark.parametrize("young", [True, False], ids=["just written", "long ago"])
def test_the_write_sees_what_another_process_did_after_the_reading_ahead(old_wiki: Path, young: bool) -> None:
    client = Client(merge=False)
    wiki = client_wiki(old_wiki, client)

    def change() -> None:
        edited = old_wiki / "beta" / "note-0.md"
        edited.write_text(edited.read_text(encoding="utf-8").replace("Roasting profile 0.", f"Roasting of order {CODE}."), "utf-8")
        if not young:  # another size, and a time that is not the one read ahead
            then = time.time() - 30
            os.utime(edited, (then, then))
        (old_wiki / "alpha" / "note-1.md").unlink()
        (old_wiki / "alpha" / "note-3.md").rename(old_wiki / "beta" / "moved.md")

    changed_between(wiki, change)

    result = wiki.ingest(INCOMING)

    index = linking._indexes[str(old_wiki)]
    assert "beta/note-0.md" in index.posting[CODE.lower()]
    assert "alpha/note-1.md" not in index.held and "alpha/note-3.md" not in index.held and "beta/moved.md" in index.held
    assert result.action == "created" and any(CODE in prompt and "Note 0" in prompt for _, prompt in client.asked)


def test_with_no_place_to_read_the_write_reads_under_the_lock(old_wiki: Path) -> None:
    wiki = client_wiki(old_wiki, Client(merge=False))
    wiki.store.reading = lambda notes: contextlib.nullcontext(False)  # type: ignore[method-assign, assignment]

    assert wiki.ingest(INCOMING).action == "created"
    assert not wiki.store._parsed_cache.warm


@pytest.mark.parametrize("plan", [False, True], ids=["no plan", "planned"])  # `plan` reads the tree before the first document
def test_a_batch_in_a_first_session_reads_each_old_note_once_and_never_under_the_lock(
    old_wiki: Path, monkeypatch: pytest.MonkeyPatch, plan: bool
) -> None:
    wiki = client_wiki(old_wiki, Client(merge=False))
    read, reads = OKFDocument.read, []
    old = {f"note-{i}.md" for i in range(12)}

    def reading(path: Path) -> OKFDocument:
        if path.name in old:
            reads.append((path.name, wiki.store.lock_is_free()))
        return read(path)

    monkeypatch.setattr(OKFDocument, "read", staticmethod(reading))
    items = [Item(f"doc-{i}.md", text=f"Document {i}\n\nThe courier larkspur brings parcel {i} on Fridays.") for i in range(3)]

    report = wiki.ingest_many(items, concurrency=1, plan=plan)

    assert len(report.results) == 3 and not report.stopped
    assert sorted(reads) == sorted((name, True) for name in old)
    assert wiki.store._parsed_cache.warm  # read ahead once: before the plan when there is one


def test_a_call_that_bounds_its_waits_does_not_wait_for_another_thread_reading_ahead(old_wiki: Path) -> None:
    wiki = client_wiki(old_wiki, Client(merge=False))
    cache, done = wiki.store._parsed_cache, []

    def bounded() -> None:
        with wiki.store.waiting(WaitBudget(1.0)):
            wiki.store.read_ahead(lambda: 12, linking.warm)
        done.append(True)

    with cache.warming:  # another thread of the process is reading ahead
        thread = threading.Thread(target=bounded, daemon=True)
        thread.start()
        thread.join(5)

    assert done and not cache.warm


def test_a_session_sees_a_note_edited_in_place_after_the_reading_ahead(old_wiki: Path) -> None:
    store = client_wiki(old_wiki, Client()).store
    edited = old_wiki / "beta" / "note-0.md"
    folder = os.stat(edited.parent).st_mtime_ns

    with store.session(keep=True):  # the filer's: it keeps a folder whose time did not change
        store.read_ahead(lambda: 12, linking.warm)
        edited.write_text(edited.read_text(encoding="utf-8").replace("Roasting profile 0.", f"Roasting of order {CODE}."), "utf-8")
        os.utime(edited.parent, ns=(folder, folder))  # an editor writing in place leaves the folder as it was
        with store.lock():
            bodies = {note.rel: note.body for note in store.load().all_notes()}

    assert CODE in bodies["beta/note-0.md"]


def test_a_reading_ahead_that_fails_leaves_the_write_to_read_under_the_lock(old_wiki: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki = client_wiki(old_wiki, Client(merge=False))
    load, failed = wiki.store.load, []

    def moved() -> Any:
        if wiki.store.lock_is_free() and not failed:
            failed.append(True)
            raise PermissionError("a folder another process is moving")
        return load()

    monkeypatch.setattr(wiki.store, "load", moved)

    assert wiki.ingest(INCOMING).action == "created"
    assert failed and not wiki.store._parsed_cache.warm
