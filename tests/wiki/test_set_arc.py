# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Taking off and putting back an update arc (`Wiki.set_arc` and `POST /note/arc`): the marker stays in both arc lists
as `type: removed` with `was` so readers ignore it, refiling does not recreate it, moves and deletes keep following it,
and putting it back restores both notes byte for byte."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from llmw2.agents import arcs
from llmw2.bundle import tree
from llmw2.bundle.tree import ARC_TYPES, CHANGED_BY, CHANGES, LOG, REMOVED, arcs_of
from llmw2.errors import InputError
from llmw2.server import create_app
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_update_arcs import (
    AT,
    CODE,
    LEDGER,
    MERGE,
    MODIFY,
    NEW_NOTE,
    SUMMARIZE,
    arc_wiki,
    draft,
    entry,
    file_bytes,
    front,
    make,
    route_to,
    two_arcs,
)


def _body_bytes(data: bytes) -> bytes:
    return re.split(rb"\r?\n---\r?\n", data, maxsplit=1)[1]


def test_taking_off_an_arc_clears_status_search_and_graph_edge(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = arc_wiki(bundle, llm, classifier)
    new = front(wiki, LEDGER)[CHANGED_BY][0]["note"]
    assert not any(h.path == LEDGER for h in wiki.search(CODE, in_force=True))
    assert any(e["kind"] in ARC_TYPES for e in tree.graph(wiki.tree())["links"])

    wiki.set_arc(LEDGER, new, False)

    hit = next(h for h in wiki.search(CODE) if h.path == LEDGER)
    assert hit.status == ""
    assert any(h.path == LEDGER for h in wiki.search(CODE, in_force=True))
    exists = wiki._note_exists
    assert arcs.status(front(wiki, LEDGER), LEDGER, exists) == ""
    assert arcs.status(front(wiki, new), new, exists) == ""
    assert not any(e["kind"] in ARC_TYPES for e in tree.graph(wiki.tree())["links"])


def test_taking_off_an_arc_keeps_bodies_touches_no_other_file_and_logs_author(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = arc_wiki(bundle, llm, classifier)
    new = front(wiki, LEDGER)[CHANGED_BY][0]["note"]
    before = file_bytes(bundle)

    wiki.set_arc(LEDGER, new, False, author="ada")

    after = file_bytes(bundle)
    changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
    assert changed == {LEDGER, new, LOG}
    assert _body_bytes(after[LEDGER]) == _body_bytes(before[LEDGER])
    assert _body_bytes(after[new]) == _body_bytes(before[new])
    added = after[LOG].decode("utf-8").removeprefix(before[LOG].decode("utf-8")).strip().splitlines()
    assert len(added) == 1
    assert "Changed" in added[0]
    assert f"no longer replaced by /{new}" in added[0]
    assert LEDGER in added[0]
    assert " · by ada" in added[0]


def test_refiling_a_new_version_of_the_later_document_writes_no_new_arc(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = arc_wiki(bundle, llm, classifier)
    new = front(wiki, LEDGER)[CHANGED_BY][0]["note"]
    wiki.set_arc(LEDGER, new, False)
    route_to(classifier, "alpha")
    llm.add(SUMMARIZE, draft("New ledger 2", f"# Overview\n\nThe revised ledger replaces {CODE}."))
    llm.add(MERGE, draft("New ledger", f"# Overview\n\nThe revised ledger replaces {CODE}."))
    classifier.noul_scores["match"] = {'"New ledger"': 0.9}
    classifier.noul_scores["update"] = {'"Beta ledger"': 0.9}
    classifier.add_choice("update", "replace", {"replace": 0.9}, 0.9)
    classifier.add_choice("consolidate", MODIFY, {MODIFY: 0.9, NEW_NOTE: 0.1}, 0.9)

    result = wiki.ingest(f"The revised ledger replaces {CODE}.", title="New ledger 2022", at=AT)

    assert result.action == "merged" and result.note == new
    assert next(d for d in result.decisions if d.step == "updates").scores[LEDGER] == 0.9
    ledger_arcs = front(wiki, LEDGER)[CHANGED_BY]
    new_arcs = front(wiki, new)[CHANGES]
    assert len(ledger_arcs) == 1 and ledger_arcs[0]["note"] == new and ledger_arcs[0]["type"] == REMOVED
    assert len(new_arcs) == 1 and new_arcs[0]["note"] == LEDGER and new_arcs[0]["type"] == REMOVED
    assert arcs_of(front(wiki, LEDGER), CHANGED_BY) == []
    assert arcs_of(front(wiki, new), CHANGES) == []


def test_taking_off_an_arc_inside_one_note_leaves_its_other_arcs(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make(bundle, llm, classifier)
    a, b = two_arcs(wiki)
    second = entry(b, "amends", of="/raw/t.md", of_title="T")
    note = wiki.store.read(b)
    wiki.store.change_frontmatter(note, lambda fm: fm[CHANGED_BY].append(second) or True)

    wiki.set_arc(b, b, False, of="/raw/t.md")

    kept = arcs_of(front(wiki, b), CHANGED_BY)
    assert [(e["note"], e.get("of")) for e in kept] == [(a, None), (b, "/raw/s.md")]
    assert arcs_of(front(wiki, b), CHANGED_BY, (REMOVED,)) == [{**second, "type": REMOVED, "was": "amends"}]
    assert front(wiki, a)[CHANGES] == [entry(b, "replaces")]


def test_moving_then_deleting_the_later_note_after_removal_leaves_no_dangling_entry(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = arc_wiki(bundle, llm, classifier)
    new = front(wiki, LEDGER)[CHANGED_BY][0]["note"]
    wiki.set_arc(LEDGER, new, False)

    moved = wiki.move_note(new, "beta").rel

    assert [e["note"] for e in front(wiki, LEDGER)[CHANGED_BY]] == [moved]
    assert front(wiki, LEDGER)[CHANGED_BY][0]["type"] == REMOVED

    wiki.delete_note(moved)

    assert CHANGED_BY not in front(wiki, LEDGER)


def test_invalid_set_arc_calls_raise_input_error_and_change_no_file(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = arc_wiki(bundle, llm, classifier)
    new = front(wiki, LEDGER)[CHANGED_BY][0]["note"]
    before = file_bytes(bundle)

    with pytest.raises(InputError):
        wiki.set_arc("alpha/no-such-note.md", new, False)
    with pytest.raises(InputError):
        wiki.set_arc(LEDGER, "alpha/alpha-note.md", False)
    with pytest.raises(InputError):
        wiki.set_arc(LEDGER, new, True)
    assert file_bytes(bundle) == before

    wiki.set_arc(LEDGER, new, False)
    after = file_bytes(bundle)
    with pytest.raises(InputError):
        wiki.set_arc(LEDGER, new, False)
    assert file_bytes(bundle) == after


def test_an_arc_written_by_hand_with_a_leading_slash_is_taken_off(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = arc_wiki(bundle, llm, classifier)
    text = (bundle / LEDGER).read_text(encoding="utf-8")
    new = front(wiki, LEDGER)[CHANGED_BY][0]["note"]
    (bundle / LEDGER).write_text(text.replace(f"note: {new}", f"note: /{new}"), encoding="utf-8")

    wiki.set_arc(LEDGER, new, False)

    assert front(wiki, LEDGER)[CHANGED_BY][0]["type"] == REMOVED


def test_later_note_deleted_by_hand_still_cleans_the_earlier_note(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = arc_wiki(bundle, llm, classifier)
    new = front(wiki, LEDGER)[CHANGED_BY][0]["note"]
    (bundle / new).unlink()

    wiki.set_arc(LEDGER, new, False)

    assert arcs_of(front(wiki, LEDGER), CHANGED_BY) == []
    removed = arcs_of(front(wiki, LEDGER), CHANGED_BY, (REMOVED,))
    assert len(removed) == 1 and removed[0]["note"] == new and removed[0]["was"] == "replaces"


def test_a_later_note_whose_file_is_broken_does_not_stop_it_and_is_left_as_it_is(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = arc_wiki(bundle, llm, classifier)
    new = front(wiki, LEDGER)[CHANGED_BY][0]["note"]
    (bundle / new).write_text("---\ntitle: [broken\n---\n\nText.", encoding="utf-8")
    before = file_bytes(bundle)

    wiki.set_arc(LEDGER, new, False)

    assert arcs_of(front(wiki, LEDGER), CHANGED_BY) == [] and file_bytes(bundle)[new] == before[new]


def test_the_tree_says_the_state_of_a_note_until_the_arc_is_taken_off(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    def states() -> dict[str, str]:
        def walk(folder: dict[str, Any]) -> Iterator[dict[str, Any]]:
            yield from folder["notes"]
            for sub in folder["subfolders"]:
                yield from walk(sub)

        return {n["path"]: n["state"] for n in walk(wiki.tree().to_dict()) if "state" in n}

    wiki = arc_wiki(bundle, llm, classifier)
    new = front(wiki, LEDGER)[CHANGED_BY][0]["note"]
    assert states() == {LEDGER: "superseded"}

    wiki.set_arc(LEDGER, new, False)

    assert states() == {}


@pytest.mark.parametrize(
    ("later", "state"),
    [
        ([], ""),
        ([{"type": "amends"}], "in force, amended"),
        ([{"type": "amends"}, {"type": "withdraws"}], "superseded"),
        ([{"type": "replaces", "of": "/raw/s.md"}], "partly superseded"),
        ([{"type": "amends", "of": "/raw/s.md", "on": "2025-01-01"}, {"type": "replaces", "on": "2025-06-01"}], "superseded"),
        ([{"type": "replaces", "on": "2025-06-01"}, {"type": "replaces", "of": "/raw/s.md", "on": "2025-01-01"}], "superseded"),
        ([{"type": "withdraws", "on": "2025-06-01"}, {"type": "amends", "of": "/raw/s.md", "on": "2025-09-01"}], "partly superseded"),
        ([{"type": "amends", "of": "/raw/s.md", "on": "2025-06-01"}, {"type": "replaces", "on": "2025-06-01"}], "superseded"),
        ([{"type": "replaces", "on": "2025-06-01"}, {"type": "amends", "of": "/raw/s.md", "on": "2025-06-01"}], "partly superseded"),
        ([{"type": "amends", "on": "2025-06-01"}, {"type": "replaces", "of": "/raw/s.md", "on": "2025-01-01"}], "partly superseded"),
    ],
)
def test_the_state_the_later_documents_give(later: list[dict[str, str]], state: str) -> None:
    assert tree.arc_state(later) == state


def test_a_note_changed_inside_and_then_replaced_is_not_in_force(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make(bundle, llm, classifier)
    a, b = two_arcs(wiki)
    note = wiki.store.read(b)
    inside, whole = entry(b, "amends", of="/raw/s.md", of_title="S"), entry(a, "replaces")

    def state(entries: list[dict[str, Any]]) -> tuple[str, str, bool]:
        wiki.store.change_frontmatter(note, lambda fm: fm.update(changed_by=entries) or True)
        shown = TestClient(create_app(wiki)).get("/note", params={"path": b}).json()["state"]
        hit = next(h for h in wiki.search("beta ledger") if h.path == b)
        return shown, hit.status.split(":")[0], any(h.path == b for h in wiki.search("beta ledger", in_force=True))

    assert state([{**inside, "on": "2025-01-01"}, {**whole, "on": "2025-06-01"}]) == ("superseded", "superseded", False)
    assert state([{**whole, "on": "2025-01-01"}, {**inside, "on": "2025-06-01"}]) == ("partly superseded", "partly superseded", True)


def test_putting_an_arc_back_restores_both_notes_byte_for_byte_and_their_status(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = arc_wiki(bundle, llm, classifier)
    new = front(wiki, LEDGER)[CHANGED_BY][0]["note"]
    exists = wiki._note_exists
    before = file_bytes(bundle)
    status_ledger = arcs.status(front(wiki, LEDGER), LEDGER, exists)
    status_new = arcs.status(front(wiki, new), new, exists)
    assert status_ledger and status_new

    wiki.set_arc(f"/{LEDGER}", f"/{new}", False)
    note = wiki.set_arc(LEDGER, new, True)

    after = file_bytes(bundle)
    assert after[LEDGER] == before[LEDGER]
    assert after[new] == before[new]
    assert arcs.status(front(wiki, LEDGER), LEDGER, exists) == status_ledger
    assert arcs.status(front(wiki, new), new, exists) == status_new
    assert note.frontmatter == front(wiki, LEDGER)
    assert f"replaced by /{new} again" in after[LOG].decode("utf-8")


def test_http_set_arc_returns_note_frontmatter_and_400_for_missing_arc(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = arc_wiki(bundle, llm, classifier)
    new = front(wiki, LEDGER)[CHANGED_BY][0]["note"]
    client = TestClient(create_app(wiki))

    res = client.post("/note/arc", json={"path": LEDGER, "later": new, "value": False})

    assert res.status_code == 200
    body = res.json()
    assert body["path"] == LEDGER
    assert body["frontmatter"] == front(wiki, LEDGER)
    assert body["frontmatter"][CHANGED_BY][0]["type"] == REMOVED
    assert body == client.get("/note", params={"path": LEDGER}).json()

    missing = client.post("/note/arc", json={"path": LEDGER, "later": "alpha/alpha-note.md", "value": False})

    assert missing.status_code == 400
    assert "alpha/alpha-note.md" in missing.json()["detail"]
