# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The search index file seen from outside: the text its `fields` are kept in, the counts and flags a reader gets with no note read,
the notes that link to a path or cite a raw copy, and what it says while it is not built whole."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2 import searchindex as si
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import FakeLLM
from tests.wiki.test_search_index import _age, _index_file


def _linked_wiki(tmp_path: Path) -> Wiki:
    """Three notes: `hub` links to `target`, `cited` cites a raw copy, `plain` links to nothing; the index on disk is built whole."""
    wiki = Wiki(WikiConfig(bundle=tmp_path / "wiki", mode="classic"), llm=FakeLLM(UsageTracker()))
    wiki.init()
    root = wiki.store.load()
    write = wiki.store.write_note
    write(root, title="Target", summary="the one linked", body="Where the links go.", tags=[], source={"resource": "/raw/t.md"})
    write(root, title="Hub", summary="links out", body="See [the target](target.md) for more.", tags=[], source={"resource": "/raw/h.md"})
    write(root, title="Plain", summary="no links", body="Nothing points anywhere.", tags=[], source={"resource": "https://example.com"})
    _age(tmp_path / "wiki")
    wiki.build_index()
    return wiki


def test_fields_with_keys_of_every_type_come_back_with_their_types() -> None:
    fields = {"team": "ops", 1: "int key", 2.5: "float key", None: "none key"}

    got = si.unpack_fields(si.pack_fields(fields))

    assert got == fields
    assert {type(k) for k in got} == {str, int, float, type(None)}
    assert {type(k) for k in si.unpack_fields(si.pack_fields({True: "bool key"}))} == {bool}


def test_a_fields_key_that_is_not_a_string_or_a_number_is_kept_but_equals_nothing() -> None:
    got = si.unpack_fields(si.pack_fields({("a", "tuple"): "x"}))

    (key,) = got
    assert got[key] == "x"
    assert key != ("a", "tuple") and key != "('a', 'tuple')"  # no `where` can name it
    assert hash(key) == hash(si.unpack_fields(si.pack_fields({("a", "tuple"): "y"})).popitem()[0])


def test_fields_that_are_not_a_mapping_are_kept_as_null_and_hold_no_where() -> None:
    assert si.pack_fields(["a", "list"]) == "null"
    assert si.unpack_fields("null") is None


def test_the_links_of_a_note_are_its_links_and_the_raw_copies_it_cites_sorted_once_each() -> None:
    body = "See [one](b.md) and [again](b.md) and [two](sub/a.md)."

    packed = si.pack_links(body, "note.md", {"source": {"resource": "/raw/z.md"}})

    assert json.loads(packed) == sorted(json.loads(packed)) and "b.md" in json.loads(packed) and "sub/a.md" in json.loads(packed)
    assert json.loads(packed).count("b.md") == 1


def test_a_reader_counts_the_notes_of_a_file_without_building_it(tmp_path: Path) -> None:
    wiki = _linked_wiki(tmp_path)

    assert si.SearchIndex(_index_file(tmp_path)).notes() == 3
    assert wiki._search.index.notes() == 3


def test_a_file_that_is_not_a_database_counts_no_notes(tmp_path: Path) -> None:
    path = tmp_path / "index.sqlite"
    path.write_bytes(b"this is not a database" * 100)

    assert si.SearchIndex(path).notes() == 0


def test_an_index_with_no_file_yet_is_not_ready_and_counts_none(tmp_path: Path) -> None:
    index = si.SearchIndex(tmp_path / "none.sqlite")

    assert index.notes() == 0 and not index.ready() and not (tmp_path / "none.sqlite").exists()


def test_an_index_in_memory_is_ready_and_says_so() -> None:
    index = si.SearchIndex(None)

    assert index.in_memory and index.ready() and len(index) == 0


def test_the_notes_that_cite_a_raw_copy_come_with_their_stamp_hash_and_copies(tmp_path: Path) -> None:
    wiki = _linked_wiki(tmp_path)

    citers = wiki._search.index.raw_citers()

    assert citers is not None
    assert sorted(citers) == ["hub.md", "target.md"]  # `plain` cites a web page, not a raw copy
    stamp, doc_hash, raws = citers["hub.md"]
    assert raws == ["/raw/h.md"] and len(doc_hash) == 64 and len(stamp) == 3


def test_an_index_that_is_not_on_disk_cannot_say_who_cites_a_raw_copy(tmp_path: Path) -> None:
    assert si.SearchIndex(None).raw_citers() is None
    assert si.SearchIndex(tmp_path / "none.sqlite").raw_citers() is None


def test_a_file_not_built_whole_cannot_say_who_cites_a_raw_copy(tmp_path: Path) -> None:
    path = _index_file(tmp_path)
    path.parent.mkdir(parents=True)
    index = si.SearchIndex(path)
    index._open()  # the file is made, with its tables and no "complete" mark

    assert index.raw_citers() is None


def test_the_notes_that_link_to_a_path_are_found_from_the_file_with_no_note_read(tmp_path: Path) -> None:
    wiki = _linked_wiki(tmp_path)

    linked = wiki._search.index.linking(wiki.store, ["target.md"])

    assert linked is not None
    assert linked.notes == ["hub.md"] and sorted(linked.listed) == ["hub.md", "plain.md", "target.md"]
    assert linked.more(["hub.md"]) == []  # on the same listing, for other targets
    assert linked.more(["plain.md", "target.md"]) == ["hub.md"]


def test_a_note_edited_by_hand_after_the_build_may_link_to_anything(tmp_path: Path) -> None:
    wiki = _linked_wiki(tmp_path)
    plain = tmp_path / "wiki" / "plain.md"
    plain.write_text(plain.read_text(encoding="utf-8") + "\nA line added by hand.\n", encoding="utf-8")

    linked = wiki._search.index.linking(wiki.store, ["nothing-links-here.md"])

    assert linked is not None and linked.notes == ["plain.md"]  # its file is not as the index holds it: it is looked at


def test_an_index_that_is_not_on_disk_or_not_whole_cannot_say_who_links_to_a_path(tmp_path: Path) -> None:
    wiki = _linked_wiki(tmp_path)
    path = tmp_path / "half.sqlite"
    half = si.SearchIndex(path)
    half._open()

    assert si.SearchIndex(None).linking(wiki.store, ["target.md"]) is None
    assert si.SearchIndex(tmp_path / "none.sqlite").linking(wiki.store, ["target.md"]) is None
    assert half.linking(wiki.store, ["target.md"]) is None


def test_an_index_whose_lock_is_held_for_longer_than_the_wait_cannot_say_who_links_to_a_path(tmp_path: Path) -> None:
    wiki = _linked_wiki(tmp_path)
    index = wiki._search.index
    holder = index.held(None)
    import threading

    answers: list[object] = []
    with holder:
        thread = threading.Thread(target=lambda: answers.append(index.linking(wiki.store, ["target.md"], 0.0)))
        thread.start()
        thread.join()

    assert answers == [None]


def test_the_state_of_a_build_is_empty_for_a_whole_file_and_for_no_file(tmp_path: Path) -> None:
    _linked_wiki(tmp_path)

    assert si.build_state(_index_file(tmp_path)) is None
    assert si.build_state(tmp_path / "none.sqlite") is None


def test_a_file_made_but_not_built_says_the_next_search_goes_on_building_it(tmp_path: Path) -> None:
    path = tmp_path / "index.sqlite"
    si.SearchIndex(path)._open()

    assert "not complete" in (si.build_state(path) or "")


def test_the_progress_of_a_build_that_never_began_is_zero(tmp_path: Path) -> None:
    assert si.progress(tmp_path / "none.sqlite") == (0, 0)
    assert si.build_began(tmp_path / "none.sqlite") is None


def test_the_progress_and_the_start_of_a_build_are_read_from_its_lease(tmp_path: Path) -> None:
    path = tmp_path / "index.sqlite"
    lease = si.lease_of(path)
    lease.write_bytes(bytes(1024))
    with open(lease, "r+b") as f:
        f.seek(si._PROGRESS_AT)
        f.write(si._PROGRESS.pack(7, 9))
        f.seek(si._BEGAN_AT)
        f.write(si._BEGAN.pack(5, 5 ^ si._LISTED_MASK))

    assert si.progress(path) == (7, 9)
    assert si.build_began(path) == 5


def test_a_start_that_is_in_the_future_or_torn_is_not_believed(tmp_path: Path) -> None:
    import time

    path = tmp_path / "index.sqlite"
    lease = si.lease_of(path)
    lease.write_bytes(bytes(1024))
    with open(lease, "r+b") as f:
        f.seek(si._BEGAN_AT)
        future = time.monotonic_ns() + 10**15
        f.write(si._BEGAN.pack(future, future ^ si._LISTED_MASK))
    assert si.build_began(path) is None
    with open(lease, "r+b") as f:
        f.seek(si._BEGAN_AT)
        f.write(si._BEGAN.pack(5, 6))  # the check does not match: a write torn half way
    assert si.build_began(path) is None


def test_waiting_for_a_build_with_no_time_left_does_not_wait(tmp_path: Path) -> None:
    import time

    assert si.wait_build(tmp_path / "index.sqlite", time.monotonic_ns() - 1) is False


def test_waiting_for_a_build_that_holds_no_lease_ends_at_once(tmp_path: Path) -> None:
    import time

    assert si.wait_build(tmp_path / "index.sqlite", time.monotonic_ns() + 5 * 10**9) is True


def test_a_database_that_is_not_ours_is_thrown_away_and_made_again(tmp_path: Path) -> None:
    path = tmp_path / "index.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE strangers (x)")
        db.execute("CREATE VIEW v AS SELECT 1")
        db.commit()

    index = si.SearchIndex(path)
    index.run(index._open)  # run: a file that is not ours is thrown away, and the work runs again on a new one

    with closing(sqlite3.connect(path)) as db:
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    assert {"meta", "docs", "docbody", "postings", "links"} <= names and "strangers" not in names and "v" not in names


@pytest.mark.parametrize("text", ["database disk image is malformed", "file is not a database"])
def test_a_database_error_that_says_the_file_is_damaged_is_told_from_the_others(text: str) -> None:
    assert si._damaged(sqlite3.DatabaseError(text)) is True
    assert si._damaged(sqlite3.OperationalError("disk I/O error")) is False
