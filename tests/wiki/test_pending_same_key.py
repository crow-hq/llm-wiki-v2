# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Two `Wiki.remember` calls with the same `key` before filing: `search`, `ask` (CROW) and `read_note` see only the latest
version, while the journal and the filing stay unchanged."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from pathlib import Path

import pytest

from llmw2 import filer as F
from llmw2.bundle import journal as J
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_remember import entries
from tests.wiki.test_researcher_classic import NAVIGATE
from tests.wiki.test_researcher_crow import ANSWER, answer_prompt, make_wiki
from tests.wiki.test_search_pending import paths, seeded

V1 = "topic: anchor-1\nThe anchor budget is oldcode-1111 in phase alpha."
V2 = "topic: anchor-1\nThe anchor budget is newcode-2222 in phase beta."
V3 = "topic: anchor-1\nThe anchor budget is finalcode-3333 in phase gamma."


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(F, "IDLE_POLL", 0.01)


def test_same_key_shows_only_latest_in_search_and_read_note_while_journal_keeps_both(bundle: Path) -> None:
    w = seeded(bundle)
    first = w.remember(V1, key="anchor", title="Anchor v1")
    second = w.remember(V2, key="anchor", title="Anchor v2")

    assert paths(w, "anchor budget") == [f"pending:{second.id}"]
    assert paths(w, "oldcode-1111") == []
    assert paths(w, "newcode-2222") == [f"pending:{second.id}"]

    note = w.read_note(f"pending:{first.id}")
    assert note.rel == f"pending:{second.id}"
    assert note.title == "Anchor v2" and note.body == V2
    assert w.read_note(f"pending:{second.id}").body == V2

    # the journal still keeps both entries and the receipt of the older one
    assert [r.meta["id"] for r in entries(bundle)] == [first.id, second.id]
    old_receipt = w.receipt(first.id)
    assert old_receipt is not None and old_receipt.id == first.id and old_receipt.key == "anchor"
    w.close()


def test_same_key_equal_at_breaks_tie_by_journal_read_order(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When two entries share the exact same `at` timestamp, the one read later from the journal wins."""
    w = seeded(bundle)
    monkeypatch.setattr("llmw2.wiki.format_at", lambda _dt: "2026-12-24T10:00:00.000000+00:00")
    first = w.remember(V1, key="anchor", title="Anchor v1")
    second = w.remember(V2, key="anchor", title="Anchor v2")
    third = w.remember(V3, key="anchor", title="Anchor v3")
    assert first.at == second.at == third.at

    assert paths(w, "anchor budget") == [f"pending:{third.id}"]
    assert paths(w, "oldcode-1111") == []
    assert paths(w, "newcode-2222") == []
    assert w.read_note(f"pending:{first.id}").rel == f"pending:{third.id}"
    assert w.read_note(f"pending:{second.id}").rel == f"pending:{third.id}"
    w.close()


def test_same_key_ask_crow_reads_only_latest(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki._stop_filer()
    first = wiki.remember(V1, key="anchor", title="Anchor v1")
    second = wiki.remember(V2, key="anchor", title="Anchor v2")
    llm.add(ANSWER, f"The anchor budget is newcode-2222 [pending:{second.id}].")

    answer = wiki.ask("What is the anchor budget?")

    assert f"pending:{second.id}" in answer.notes
    assert f"pending:{first.id}" not in answer.notes
    prompt = answer_prompt(llm)
    assert "newcode-2222" in prompt and "oldcode-1111" not in prompt
    wiki.close()


def test_superseded_entry_stays_hidden_even_when_where_excludes_the_newer(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki._stop_filer()
    wiki.remember(V1, key="anchor", title="Anchor v1", fields={"stage": "draft"})
    second = wiki.remember(V2, key="anchor", title="Anchor v2", fields={"stage": "final"})

    assert paths(wiki, "anchor budget", where={"stage": "draft"}) == []
    assert paths(wiki, "anchor budget", where={"stage": "final"}) == [f"pending:{second.id}"]

    llm.add(NAVIGATE, {"select": []})
    answer = wiki.ask("What is the anchor budget?", where={"stage": "draft"})
    assert answer.notes == []
    assert all("oldcode-1111" not in msgs[-1]["content"] for _, msgs in llm.calls)
    wiki.close()


def test_newer_already_done_hides_older_and_read_note_gives_filed_note(bundle: Path) -> None:
    w = seeded(bundle)
    first = w.remember(V1, key="anchor", title="Anchor v1")
    second = w.remember(V2, key="anchor", title="Anchor v2")

    filed = w.store.write_note(
        w.store.load(), title="Anchor v2", summary="s2", body=V2, tags=[], source={"resource": "/r-anchor"}
    )
    hub = w._journal()
    hub.journal.append(J.T_FILED, {"id": second.id, "action": "created", "note": filed.rel, "folder": "/", "title": "Anchor v2"})
    hub.journal.append(J.T_DONE, {"id": second.id})
    hub.refresh()

    assert f"pending:{first.id}" not in paths(w, "anchor budget")
    assert paths(w, "oldcode-1111") == []
    note = w.read_note(f"pending:{first.id}")
    assert note.rel == filed.rel and "newcode-2222" in note.body
    w.close()


def test_failed_or_forgotten_newer_does_not_supersede_and_forgotten_old_stays_not_found(bundle: Path) -> None:
    w = seeded(bundle)
    first = w.remember(V1, key="anchor", title="Anchor v1")
    second = w.remember(V2, key="anchor", title="Anchor v2")
    hub = w._journal()
    hub.journal.append(J.T_ABANDON, {"id": second.id, "error": "given up"})
    hub.refresh()

    assert paths(w, "anchor budget") == [f"pending:{first.id}"]
    assert w.read_note(f"pending:{first.id}").body == V1

    assert w.purge("anchor") is not None
    fresh = w.remember(V3, key="anchor", title="Anchor v3")
    assert paths(w, "anchor budget") == [f"pending:{fresh.id}"]
    with pytest.raises(FileNotFoundError):
        w.read_note(f"pending:{first.id}")
    w.close()


def test_older_already_filed_keeps_its_note_on_read_note(bundle: Path) -> None:
    w = seeded(bundle)
    first = w.remember(V1, key="anchor", title="Anchor v1")
    w._filer_stopped = False
    w.drain(60)
    assert first.note

    w._stop_filer()
    second = w.remember(V2, key="anchor", title="Anchor v2")

    assert w.read_note(f"pending:{first.id}").rel == first.note
    assert w.read_note(f"pending:{second.id}").body == V2
    w.close()


def test_different_keys_and_no_key_remain_unchanged(bundle: Path) -> None:
    w = seeded(bundle)
    a = w.remember(V1, key="anchor-a", title="Anchor A")
    b = w.remember(V2, key="anchor-b", title="Anchor B")
    c = w.remember("topic: coral-1\nCoral reef alpha code CR-101.", title="Coral A")
    d = w.remember("topic: coral-1\nCoral reef beta code CR-202.", title="Coral B")

    assert set(paths(w, "anchor budget")) == {f"pending:{a.id}", f"pending:{b.id}"}
    assert w.read_note(f"pending:{a.id}").body == V1
    assert w.read_note(f"pending:{b.id}").body == V2

    assert set(paths(w, "coral reef")) == {f"pending:{c.id}", f"pending:{d.id}"}
    assert "CR-101" in w.read_note(f"pending:{c.id}").body
    assert "CR-202" in w.read_note(f"pending:{d.id}").body
    w.close()


def test_drain_files_both_and_produces_normal_notes(bundle: Path) -> None:
    w = seeded(bundle)
    first = w.remember(V1, key="anchor", title="Anchor v1")
    second = w.remember(V2, key="anchor", title="Anchor v2")

    w._filer_stopped = False
    w.drain(60)

    assert first.state == "filed" and first.note
    assert second.state == "filed" and second.note
    assert (bundle / second.note).is_file()
    assert not any(p.startswith("pending:") for p in paths(w, "anchor budget"))
    assert second.note in paths(w, "newcode-2222")
    assert [r.meta["id"] for r in entries(bundle)] == [first.id, second.id]
    assert w.receipt(first.id) is not None
    w.close()
