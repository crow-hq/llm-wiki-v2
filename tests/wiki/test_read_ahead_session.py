# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Inside a session of the store (the filer's, a batch's) the reading ahead of a write (`WikiStore.read_ahead`) leaves its folders to be
listed again under the lock: whatever another process did in between is seen, and the notes whose files are as they were are taken
as they are, not made again."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from llmw2 import Item
from llmw2.agents import linking
from llmw2.bundle.store import WikiStore
from llmw2.bundle.tree import Folder
from tests.wiki.test_ask_outside_lock import Client, client_wiki

CODE = "QZX-48213"  # a rare value: what links the incoming note to the one that holds it
INCOMING = f"The courier larkspur brings the parcels of order {CODE} on Fridays."
THEN = time.time() - 3_600


def folders_as_they_were(bundle: Path) -> None:
    """The time of every folder put back: a session that trusted it would not look in the folder."""
    for path in [bundle, *(p for p in bundle.rglob("*") if p.is_dir())]:
        os.utime(path, (THEN, THEN))


@pytest.fixture
def old_wiki(tmp_path: Path) -> Path:
    bundle = tmp_path / "wiki"
    wiki = client_wiki(bundle, Client())
    wiki.init()
    folders = [wiki.create_folder("/", name, f"Notes of {name}.") for name in ("alpha", "beta", "gamma")]
    with wiki.store.lock():
        for i in range(12):
            wiki.store.write_note(
                folders[i % 3], slug=f"note-{i}", title=f"Note {i}", summary="A note.", body=f"Roasting profile {i}.",
                tags=[], source={"resource": f"/raw/note-{i}.md"},
            )
    wiki.close()
    for path in bundle.rglob("*"):
        os.utime(path, (THEN, THEN))
    folders_as_they_were(bundle)
    linking._cache.clear()
    linking._indexes.clear()
    return bundle


def rewrite(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8", newline="\n")


def by_wiki(act: Callable[[Any], object]) -> Callable[[Path], None]:
    """`act` on the wiki as another process has it open."""

    def change(bundle: Path) -> None:
        other = client_wiki(bundle, Client())
        try:
            act(other)
        finally:
            other.close()

    return change


CHANGES: dict[str, Callable[[Path], object]] = {
    "nothing": lambda b: None,
    "a note edited in place": lambda b: rewrite(b / "alpha" / "note-0.md", "Roasting profile 0.", f"Roasting of order {CODE}."),
    "edited, the size as it was": lambda b: rewrite(b / "alpha" / "note-0.md", "Roasting profile 0.", "Roasting profile 7."),
    "a note added by hand": lambda b: shutil.copy(b / "alpha" / "note-0.md", b / "beta" / "by-hand.md"),
    "a note renamed by hand": lambda b: (b / "alpha" / "note-3.md").rename(b / "gamma" / "a-new-name.md"),
    "a note moved": by_wiki(lambda w: w.move_note("alpha/note-3.md", "/beta")),
    "a note deleted": by_wiki(lambda w: w.delete_note("beta/note-1.md")),
    "a folder closed": by_wiki(lambda w: w.set_routable("/alpha", False)),
    "a folder described": by_wiki(lambda w: w.describe_folder("/alpha", "Only the couriers.")),
    "a folder made": by_wiki(lambda w: w.create_folder("/alpha", "delta", "Notes of delta.")),
    "a folder moved": lambda b: (b / "gamma").rename(b / "alpha" / "gamma"),
    "a folder deleted": lambda b: shutil.rmtree(b / "gamma"),
}


def told(root: Folder) -> tuple[dict[str, Any], dict[str, Any]]:
    """All that a filing reads of a tree."""
    folders = {f.rel: (f.description, f.routable, [s.rel for s in f.subfolders], [n.rel for n in f.notes]) for f in root.walk()}
    return folders, {n.rel: (n.frontmatter, n.body, n.folder.rel if n.folder else None) for n in root.all_notes()}


@pytest.mark.parametrize("keep", [True, False], ids=["the filer's session", "a batch's"])
@pytest.mark.parametrize("name", CHANGES)
def test_a_session_sees_what_was_done_after_the_reading_ahead(old_wiki: Path, name: str, keep: bool) -> None:
    store = client_wiki(old_wiki, Client()).store
    ahead: dict[str, Any] = {}
    with store.session(keep=keep):
        store.read_ahead(lambda: 12, lambda root: ahead.update((n.rel, n) for n in root.all_notes()))
        assert len(ahead) == 12
        CHANGES[name](old_wiki)
        folders_as_they_were(old_wiki)
        with store.lock():
            root = store.load()
            assert told(root) == told(WikiStore(old_wiki, actor="cold").load())
            made_again = {n.rel for n in root.all_notes() if n is not ahead.get(n.rel)}
            changed = {n.rel for n in root.all_notes() if n.rel not in ahead or n.stamp != ahead[n.rel].stamp}
    assert len(made_again) <= (4 if name == "a folder moved" else 1), "notes whose files did not change were made again"
    assert made_again >= changed


@pytest.mark.parametrize("how", ["queue", "batch"])
def test_a_filing_in_a_session_goes_by_what_was_done_after_the_reading_ahead(old_wiki: Path, how: str) -> None:
    client = Client(merge=False)  # it files in /alpha when that is offered
    wiki = client_wiki(old_wiki, client)
    ahead, changed = wiki.store.read_ahead, []

    def then(*args: Any) -> None:
        ahead(*args)
        if not changed:
            changed.append(True)
            for name in ("a note edited in place", "a note deleted", "a folder closed"):
                CHANGES[name](old_wiki)
            folders_as_they_were(old_wiki)

    wiki.store.read_ahead = then  # type: ignore[method-assign]
    try:
        if how == "queue":
            result = wiki.remember(INCOMING, title="Larkspur parcels").wait(30)
            action, note = result["action"], result["note"]
        else:
            [(_, filed)] = wiki.ingest_many([Item("Larkspur parcels.md", text=INCOMING)], concurrency=1).results
            action, note = filed.action, filed.note  # type: ignore[union-attr]
    finally:
        wiki.close()

    assert changed and action == "created"
    assert not note.lstrip("/").startswith("alpha/"), "filed in a folder that was closed"
    assert any(CODE in prompt and "Note 0" in prompt for _, prompt in client.asked), "the edited note was not offered"
    assert "beta/note-1.md" not in linking._indexes[str(old_wiki)].held
