# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The passages' index when many raw copies change their time at once: a wiki copied, restored from a backup or checked out by git.
The copies hold the same texts, so the index must hold the same rows. Before, the words that several of them share went with the old
rows of the next copy, and all but the last were no longer found by those words, with no error."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from llmw2 import passageindex
from llmw2.bundle.store import WikiStore
from llmw2.passageindex import PASSAGES_FILE, PassageIndex

COPIES = 12


@pytest.fixture
def store(bundle: Path) -> WikiStore:
    store = WikiStore(bundle, actor="test")
    store.init()
    for i in range(COPIES):
        text = f"# Report {i}\n\nThe harbour committee met about the northern crane. Its number is code{i}."
        store.save_raw(text, title=f"Report {i}", resource=None)
    return store


def rows(bundle: Path) -> set[tuple[str, str | None, bytes]]:
    """(copy, word, posting) of the whole file; None for a posting whose word is gone."""
    with closing(sqlite3.connect(bundle / PASSAGES_FILE)) as db:
        held = "postings p JOIN copies c ON c.id = p.copy LEFT JOIN words w ON w.id = p.word"
        return set(db.execute(f"SELECT c.name, w.word, p.data FROM {held}"))


def look(store: WikiStore) -> set[tuple[str, str | None, bytes]]:
    """The rows after a process opened the wiki and brought its index in step."""
    index = PassageIndex(store.root)
    index.sync(store)
    index.close()
    return rows(store.root)


def touch(store: WikiStore) -> None:
    for path in (store.root / "raw").glob("*.md"):
        st = path.stat()
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))


@pytest.mark.parametrize("batch", [passageindex.BATCH, 5])
def test_the_index_holds_the_same_rows_after_every_copy_changed_its_time(
    store: WikiStore, monkeypatch: pytest.MonkeyPatch, batch: int
) -> None:
    monkeypatch.setattr(passageindex, "BATCH", batch)
    before = look(store)
    assert sum(word == "crane" for _, word, _ in before) == COPIES
    touch(store)

    assert look(store) == before


def test_a_copy_whose_text_changed_leaves_none_of_its_old_words(store: WikiStore) -> None:
    look(store)
    touch(store)
    path = next(p for p in sorted((store.root / "raw").glob("*.md")) if "code3." in p.read_text(encoding="utf-8"))
    path.write_text(path.read_text(encoding="utf-8").replace("code3", "code99"), encoding="utf-8")

    after = look(store)

    with closing(sqlite3.connect(store.root / PASSAGES_FILE)) as db:
        words = {w for (w,) in db.execute("SELECT word FROM words")}
    assert "code99" in words and "code3" not in words
    assert None not in {word for _, word, _ in after} and sum(word == "crane" for _, word, _ in after) == COPIES


def test_a_file_an_earlier_version_left_without_words_is_made_again(store: WikiStore) -> None:
    whole = look(store)
    with closing(sqlite3.connect(store.root / PASSAGES_FILE)) as db, db:  # as 2.1.1 left it
        db.execute("DELETE FROM words WHERE word = 'crane'")
        db.execute("UPDATE meta SET value = ? WHERE key = 'format'", (f"{passageindex.PASSAGE}/{passageindex.PASSAGE_STEP}/6",))
    assert rows(store.root) != whole

    assert look(store) == whole
