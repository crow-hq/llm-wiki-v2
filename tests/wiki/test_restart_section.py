# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A section that ends to ask its models and run again (`ahead.Unanswered`) forgets what the session kept of the folders it wrote
in, and of no other: their notes are not made again, and what anybody else did is still seen."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from llmw2.agents.ahead import Unanswered
from llmw2.bundle import store as store_module
from llmw2.bundle import txn
from llmw2.bundle.store import WikiStore
from llmw2.bundle.tree import Folder
from tests.wiki.test_ask_outside_lock import OLD, OTHER, Client, client_wiki, queued, seeded  # noqa: F401
from tests.wiki.test_batch_session import aged

SOURCE = {"resource": "/raw/x.md"}


def make(root: Path) -> WikiStore:
    store = WikiStore(root, actor="test")
    store.init()
    area, _ = store.create_folder(store.load(), "area", "An area", log_it=False)
    other, _ = store.create_folder(store.load(), "other", "Another area", log_it=False)
    for folder, name in ((area, "one"), (area, "two"), (other, "three")):
        store.write_note(folder, title=name, summary="s", body=f"Body of {name}.", tags=[], source=SOURCE)
    aged(store)
    return store


def folder_of(store: WikiStore, name: str) -> Folder:
    found = store.load().subfolder(name)
    assert found is not None
    return found


def seen(root: Folder) -> list[Any]:
    """What a tree says, folder by folder."""
    return [
        (f.rel, f.description, f.routable, [(n.rel, n.frontmatter, n.body, n.stamp and n.stamp[:2]) for n in f.notes])
        for f in root.walk()
    ]


def undone(store: WikiStore, work: Callable[[], None]) -> None:
    with pytest.raises(Unanswered), store.lock():
        store.load()
        work()
        raise Unanswered()


def clock_stands(store: WikiStore) -> None:
    """The times of the folders say nothing, as with a clock too coarse for what just happened: each is put back to the kept one."""
    for path, (mtime, _, _) in store._dirs.items():
        if mtime > 0 and os.path.isdir(path):
            os.utime(path, ns=(mtime, mtime))


def create(store: WikiStore) -> None:
    store.write_note(folder_of(store, "area"), title="new", summary="s", body="New.", tags=[], source=SOURCE)


def modify(store: WikiStore) -> None:
    note = folder_of(store, "area").notes[0]
    store.update_note(note, title=note.title, summary="t", body="Body of ONE.", tags=[], source=SOURCE)


def new_folder(store: WikiStore) -> None:
    store.create_folder(folder_of(store, "area"), "deeper", "Deeper", log_it=False)


def rename_note(store: WikiStore) -> None:
    store.move_note("area/one.md", "other")


def split(store: WikiStore) -> None:
    store.create_folder(folder_of(store, "area"), "sub", "Sub", log_it=False)
    for name in ("one", "two"):
        store.move_note(f"area/{name}.md", "area/sub")


def delete(store: WikiStore) -> None:
    store.delete_note("area/two.md")


def describe(store: WikiStore) -> None:
    store.describe_folder("area", "Changed")


FORMS = [create, modify, new_folder, rename_note, split, delete, describe]


@pytest.mark.parametrize("work", FORMS)
def test_after_an_undone_section_the_kept_tree_is_the_tree_read_from_nothing(tmp_path: Path, work: Callable[[WikiStore], None]) -> None:
    store = make(tmp_path / "w")
    with store.session(keep=True):
        store.load()

        undone(store, lambda: work(store))
        clock_stands(store)

        assert seen(store.load()) == seen(WikiStore(store.root, actor="fresh").load())


def test_what_an_undone_section_wrote_is_not_kept_when_the_stamps_say_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # ARRANGE: a file system whose stamp is the size alone, and a change that keeps the size
    store = make(tmp_path / "w")
    monkeypatch.setattr(store_module, "same_stamp", lambda a, b: a[1] == b[1])

    def same_size(note: Any) -> bool:
        note.body = note.body.replace("one", "ONE")
        return True

    with store.session(keep=True):
        store.load()

        undone(store, lambda: store._edit(folder_of(store, "area").notes[0], same_size))

        assert folder_of(store, "area").notes[0].body.strip() == "Body of one."


def test_an_undone_section_keeps_the_notes_of_the_folders_it_did_not_write_in(tmp_path: Path) -> None:
    store = make(tmp_path / "w")
    with store.session(keep=True):
        kept = folder_of(store, "other").notes[0]

        undone(store, lambda: create(store))

        assert folder_of(store, "other").notes[0] is kept


def another_adds(store: WikiStore) -> None:
    other = WikiStore(store.root, actor="other")
    other.write_note(folder_of(other, "other"), title="four", summary="s", body="Four.", tags=[], source=SOURCE)


def another_edits(store: WikiStore) -> None:
    path = store.root / "other" / "three.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nEdited by hand.\n", encoding="utf-8")


def another_moves(store: WikiStore) -> None:
    WikiStore(store.root, actor="other").move_note("other/three.md", "area")


def another_deletes(store: WikiStore) -> None:
    WikiStore(store.root, actor="other").delete_note("other/three.md")


def another_renames_the_folder(store: WikiStore) -> None:
    WikiStore(store.root, actor="other").move_folder("other", "renamed")


@pytest.mark.parametrize("act", [another_adds, another_edits, another_moves, another_deletes, another_renames_the_folder])
@pytest.mark.parametrize("coarse", [False, True])
def test_what_another_writer_does_between_two_passes_is_seen(tmp_path: Path, act: Callable[[WikiStore], None], coarse: bool) -> None:
    store = make(tmp_path / "w")
    with store.session(keep=True):
        store.load()
        undone(store, lambda: create(store))

        act(store)
        if coarse:
            clock_stands(store)

        assert seen(store.load()) == seen(WikiStore(store.root, actor="fresh").load())


@pytest.mark.parametrize("in_place", [True, False])
def test_a_note_this_session_wrote_and_another_writer_changed_in_the_same_tick_is_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_place: bool
) -> None:
    # ARRANGE: a clock so coarse that every write here has one time, long past when the section ends to ask its models
    store = make(tmp_path / "w")
    tick = os.stat(store.root / "other" / "three.md").st_mtime_ns
    write = store_module.write_atomic

    def coarse(path: Path, *args: Any, **how: Any) -> None:
        write(path, *args, **how)
        os.utime(path, ns=(tick, tick))

    monkeypatch.setattr(store_module, "write_atomic", coarse)
    path = store.root / "other" / "three.md"
    with store.session(keep=True):
        with store.lock():  # the entry before, filed
            note = folder_of(store, "other").notes[0]
            store.update_note(note, title="three", summary="s", body="Old text.", tags=[], source=SOURCE)
        undone(store, lambda: create(store))

        # ACT: the same size, the same time
        if in_place:
            path.write_bytes(path.read_bytes().replace(b"Old text.", b"New text."))
            os.utime(path, ns=(tick, tick))
        else:
            other = WikiStore(store.root, actor="other")
            other._edit(folder_of(other, "other").notes[0], lambda one: setattr(one, "body", one.body.replace("Old", "New")) or True)
        clock_stands(store)

        # ASSERT
        assert "New text." in folder_of(store, "other").notes[0].body


def test_any_other_error_still_forgets_the_whole_tree(tmp_path: Path) -> None:
    store = make(tmp_path / "w")
    with store.session(keep=True):
        kept = folder_of(store, "other").notes[0]

        with pytest.raises(ValueError), store.lock():
            raise ValueError("boom")

        assert folder_of(store, "other").notes[0] is not kept


def test_a_filing_that_asks_the_client_and_runs_again_never_forgets_the_whole_tree(
    seeded: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    queued(client_wiki(seeded, Client(merge=False)), OLD)
    forgot: list[bool] = []
    monkeypatch.setattr(WikiStore, "forget", lambda self, **how: forgot.append(self._depth > 0))
    client = Client()

    result = queued(client_wiki(seeded, client), OTHER)

    assert result.action == "merged" and len(client.asked) > 2, client.steps
    assert True not in forgot


def everything(store: WikiStore) -> None:
    for work in (create, modify, new_folder, rename_note, delete, describe):
        work(store)


@pytest.mark.parametrize("at", ["_undo_one", "_truncate", "_clear_trash", "_fsync_path"])
def test_an_undo_that_breaks_forgets_the_whole_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at: str) -> None:
    store = make(tmp_path / "w")
    whole: list[bool] = []
    forget = WikiStore.forget
    monkeypatch.setattr(WikiStore, "forget", lambda self, **how: whole.append(True) or forget(self, **how))
    with store.session(keep=True):
        store.load()
        whole.clear()
        real, calls = getattr(txn, at), [0]

        def broken(*args: Any, **how: Any) -> Any:
            calls[0] += 1
            if calls[0] == 2 or at in ("_truncate", "_clear_trash"):
                raise RuntimeError("cut half way")
            return real(*args, **how)

        with pytest.raises(RuntimeError), store.lock():
            everything(store)
            monkeypatch.setattr(txn, at, broken)
            raise Unanswered()
        monkeypatch.setattr(txn, at, real)

        assert whole
        with store.lock():  # the next section finishes the undo
            pass
        assert seen(store.load()) == seen(WikiStore(store.root, actor="fresh").load())
