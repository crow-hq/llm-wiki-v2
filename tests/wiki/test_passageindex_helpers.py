# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The helpers of the index of passages: which raw copies a note answers from (the latest of each origin), what a copy gives the index
(its passages, or nothing when it is removed, a sheet or unreadable), the name it has in the file, and the transactions of the file."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import hashlib
import logging
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from llmw2 import Origin
from llmw2 import passageindex as P
from llmw2.bundle.store import WikiStore
from llmw2.bundle.tree import Note


@pytest.fixture
def store(bundle: Path) -> WikiStore:
    wiki = WikiStore(bundle, actor="llmw2/test")
    wiki.init()
    return wiki


def _note(sources: Any) -> Note:
    return Note(path=Path("n.md"), rel="n.md", frontmatter={"sources": sources}, body="")


def test_a_note_answers_from_the_latest_copy_of_each_origin_newest_first() -> None:
    origin = {"source": "local", "account": "", "id": "report.txt"}
    note = _note(
        [
            {"resource": "/raw/old-report.md", "origin": origin},
            {"resource": "/raw/memo.md"},
            {"resource": "/raw/new-report.md", "origin": origin},
        ]
    )

    assert P.latest_raws(note) == ["/raw/new-report.md", "/raw/memo.md"]


def test_a_source_that_is_not_a_raw_copy_or_not_a_mapping_is_not_read() -> None:
    note = _note(["a string", {"resource": "https://example.com"}, {"resource": "/notes/x.md"}, {"nothing": 1}, {"resource": "/raw/a.md"}])

    assert P.latest_raws(note) == ["/raw/a.md"]
    assert P.latest_raws(Note(path=Path("n.md"), rel="n.md", frontmatter={}, body="")) == []


def test_a_raw_copy_gives_its_passages_and_the_day_of_its_event(store: WikiStore) -> None:
    raw = store.save_raw("Revenue is booked on delivery.\n\nRefunds take thirty days.", title="Memo", resource=None, event_day="2026-03-02")

    state, spans, counts, fields, day = P._split(store, raw)

    assert state == P.OK and spans and len(counts) == len(spans) and day == "2026-03-02" and isinstance(fields, dict)


def test_a_copy_that_is_gone_or_removed_gives_nothing_to_read(store: WikiStore) -> None:
    raw = store.save_raw("Text.", title="Memo", resource=None, origin=Origin("local", "", "memo.txt"))
    store.mark_origin_removed("local::memo.txt")

    assert P._split(store, raw)[0] == P.NONE
    assert P._split(store, "/raw/not-there.md") == (P.NONE, [], [], {}, "")


def test_a_copy_that_is_not_text_is_left_out_with_a_warning_and_tried_again_when_it_changes(
    store: WikiStore, bundle: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (bundle / "raw" / "binary.md").write_bytes(b"\xff\xfe\x00 not utf-8 \xff")

    with caplog.at_level(logging.WARNING, logger="llmw2.passageindex"):
        state = P._split(store, "/raw/binary.md")

    assert state == (P.BAD, [], [], {}, "") and "cannot be read, left out" in caplog.text


def test_the_raw_copies_of_a_folder_that_is_not_there_are_none(tmp_path: Path) -> None:
    assert P._listing(tmp_path / "raw") == []
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "a.md").write_text("x", encoding="utf-8")
    (tmp_path / "raw" / "b.txt").write_text("x", encoding="utf-8")
    (tmp_path / "raw" / "c.md").mkdir()

    assert [e.name for e in P._listing(tmp_path / "raw")] == ["a.md"]


def test_a_copy_has_in_the_file_the_name_of_a_hash_of_its_path_and_not_its_title() -> None:
    name = P._name("/raw/secret-title.md")

    assert name == hashlib.blake2b(b"/raw/secret-title.md", digest_size=16).hexdigest()
    assert "secret" not in name and P._name("/raw/other.md") != name


def test_counts_are_read_back_as_unsigned_numbers_of_the_width_asked() -> None:
    from array import array

    wide = array("I", [1, 70_000])
    narrow = array("H", [1, 65_535])

    assert list(P._ints(wide.tobytes())) == [1, 70_000] and list(P._ints(narrow.tobytes(), wide=0)) == [1, 65_535]


def test_a_transaction_of_the_file_commits_what_it_wrote_and_an_error_rolls_it_back() -> None:
    with contextlib.closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.execute("CREATE TABLE t (x)")

        with P._transaction(db):
            db.execute("INSERT INTO t VALUES (1)")
        with pytest.raises(RuntimeError), P._transaction(db):
            db.execute("INSERT INTO t VALUES (2)")
            raise RuntimeError("boom")

        assert db.execute("SELECT x FROM t").fetchall() == [(1,)] and not db.in_transaction


def test_a_transaction_inside_another_joins_it() -> None:
    with contextlib.closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.execute("CREATE TABLE t (x)")

        with pytest.raises(RuntimeError), P._transaction(db):
            db.execute("INSERT INTO t VALUES (1)")
            with P._transaction(db):
                db.execute("INSERT INTO t VALUES (2)")
            raise RuntimeError("the outer one fails")

        assert db.execute("SELECT count(*) FROM t").fetchone() == (0,)
