# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`Wiki.search`: the notes that hold what the query quotes (a code in backticks, an identifier) come first."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2 import search as search_module
from llmw2 import searchindex as si
from llmw2.models.usage import UsageTracker
from llmw2.search import EXACT_QUERY_CHARS, exact_expressions
from tests.wiki.fakes import FakeLLM

PROCESS = "annual review of the invoice process"
FILLER = [(f"Report {n}", f"The report covers the {PROCESS} and the review of every ticket.") for n in range(1, 6)]


@pytest.fixture(autouse=True)
def whole_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first search waits for the index's build: on a slow machine it can take more than `BUILD_WINDOW`, and the answer is then
    partial (`test_search_background.py` covers that); these tests are about the order of a whole answer."""
    monkeypatch.setattr(si, "BUILD_WINDOW", 30.0)


def make(tmp_path: Path, notes: list[tuple[str, str]]) -> Wiki:
    wiki = Wiki(WikiConfig(bundle=tmp_path / "wiki", mode="classic"), llm=FakeLLM(UsageTracker()))
    wiki.init()
    for title, body in notes:
        wiki.store.write_note(
            wiki.store.load(), title=title, summary=f"About {title}", body=body, tags=[], source={"resource": "/raw/x.md"}
        )
    return wiki


def paths(wiki: Wiki, query: str, k: int = 3) -> list[str]:
    return [h.path for h in wiki.search(query, k=k)]


def test_a_code_in_backticks_puts_the_note_that_holds_it_first(tmp_path: Path) -> None:
    wiki = make(tmp_path, [*FILLER, ("Release", f"Run the command sync_all before the {PROCESS}.")])

    assert paths(wiki, f"What does the {PROCESS} say about `sync_all`?", k=2)[0] == "release.md"
    assert paths(wiki, f"What does the {PROCESS} say?", k=2)[0] != "release.md"


def test_a_token_with_a_digit_and_a_hyphen_puts_its_note_first(tmp_path: Path) -> None:
    wiki = make(tmp_path, [*FILLER, ("Ticket", f"Ticket AB-1001 was closed after the {PROCESS}.")])

    assert paths(wiki, f"{PROCESS} for AB-1001", k=2)[0] == "ticket.md"


def test_an_expression_found_in_more_than_three_candidates_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    common = [(f"Memo {n}", f"The {PROCESS} follows the standard v2.0 of the review of every ticket.") for n in range(5)]
    wiki = make(tmp_path, [*common, ("Other", f"The {PROCESS} has no version v3.")])
    query = f"{PROCESS} v2.0"
    boosted = paths(wiki, query, k=4)
    monkeypatch.setattr(search_module, "exact_expressions", lambda q: [])

    assert boosted == paths(wiki, query, k=4)


def _counting_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    read: list[str] = []
    real = search_module.NoteSearch._read

    def counting(self, rel):  # type: ignore[no-untyped-def]
        read.append(rel)
        return real(self, rel)

    monkeypatch.setattr(search_module.NoteSearch, "_read", counting)
    return read


def test_a_search_made_again_reads_no_candidate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki = make(tmp_path, [*FILLER, ("Ticket", f"Ticket AB-1001 was closed after the {PROCESS}.")])
    read = _counting_reads(monkeypatch)
    query = f"{PROCESS} for AB-1001"
    first = paths(wiki, query, k=2)
    assert len(read) == 6  # every candidate, once

    assert paths(wiki, query, k=2) == first == ["ticket.md", "report-1.md"]
    assert len(read) == 6


def test_the_texts_kept_give_the_order_of_a_process_that_reads_every_candidate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Notes changed, added and taken away between the searches: the order is the one of a new process, which reads every candidate."""
    wiki = make(tmp_path, [*FILLER, ("Ticket", f"Ticket AB-1001 was closed after the {PROCESS}."), ("Other", f"The {PROCESS} of AB-2002.")])
    root = tmp_path / "wiki"
    queries = [f"{PROCESS} AB-1001", f"{PROCESS} AB-2002", f'the {PROCESS} and "every ticket"', f"{PROCESS} AB-1001 or AB-2002"]

    def edit(rel: str, old: str, new: str) -> None:
        path = root / rel
        path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")

    def add() -> None:
        body = f"AB-2002 again, in the {PROCESS}."
        wiki.store.write_note(wiki.store.load(), title="Late", summary="About Late", body=body, tags=[], source={"resource": "/raw/x.md"})

    changes = [
        lambda: None,
        lambda: edit("report-2.md", "every ticket.", "every ticket, AB-1001 among them."),  # a note now holds the code
        lambda: (root / "ticket.md").unlink(),
        add,
        lambda: edit("report-2.md", "AB-1001", "AB-30030"),  # and holds it no more
    ]
    for change in changes:
        change()
        for query in queries:
            assert paths(wiki, query, k=4) == paths(Wiki(wiki.cfg, llm=wiki.llm), query, k=4), query
    read = _counting_reads(monkeypatch)
    for query in queries:
        paths(wiki, query, k=4)
    assert read == []  # the long-lived process kept every text it read


def test_a_purge_drops_the_texts_kept(tmp_path: Path) -> None:
    wiki = make(tmp_path, [*FILLER, ("Ticket", f"Ticket AB-1001 was closed after the {PROCESS}.")])
    paths(wiki, f"{PROCESS} for AB-1001")
    assert wiki._search._kept

    wiki._search.forget(wiki.store, 0.1)

    assert not wiki._search._kept


def test_a_query_with_no_expression_keeps_the_order(tmp_path: Path) -> None:
    wiki = make(tmp_path, FILLER)
    query = "annual review invoice process ticket"

    assert exact_expressions(query) == []
    assert paths(wiki, query, k=4) == paths(wiki, query, k=4) and len(paths(wiki, query, k=4)) == 4


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ('is "late fee" charged?', ["late fee"]),
        ("che cosa dice «Tabella oneri»?", ["Tabella oneri"]),
        ("see “net 30” and `a_b`", ["net 30", "a_b"]),
        ("order AB-1001 and getUser at v2.1 or a/b", ["AB-1001", "getUser", "v2.1"]),
        ("plain words only", []),
        ('"ab" is short', []),
        ('the "AB-1001" order, AB-1001', ["AB-1001"]),
    ],
)
def test_exact_expressions(query: str, expected: list[str]) -> None:
    assert exact_expressions(query) == expected


def test_only_the_last_texts_a_process_read_are_kept_and_the_order_is_still_the_whole_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = make(tmp_path, [*FILLER, ("Ticket", f"Ticket AB-1001 was closed after the {PROCESS}.")])
    expected = paths(Wiki(wiki.cfg, llm=wiki.llm), f"{PROCESS} for AB-1001", k=3)
    monkeypatch.setattr(search_module, "EXACT_KEPT", 2)

    got = paths(wiki, f"{PROCESS} for AB-1001", k=3)

    assert got == expected and got[0] == "ticket.md"
    assert len(wiki._search._kept) == 2  # the others were let go, the least recently used first


def test_a_candidate_taken_away_while_the_search_reads_it_does_not_stop_the_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = make(tmp_path, [*FILLER, ("Ticket", f"Ticket AB-1001 was closed after the {PROCESS}.")])
    real = search_module.NoteSearch._read

    def read(self: search_module.NoteSearch, rel: str) -> object:
        if rel == "ticket.md":
            raise FileNotFoundError(rel)
        return real(self, rel)

    monkeypatch.setattr(search_module.NoteSearch, "_read", read)

    got = paths(wiki, f"{PROCESS} for AB-1001", k=4)

    assert len(got) == 4 and sorted(got) == sorted(paths(Wiki(wiki.cfg, llm=wiki.llm), f"{PROCESS} for AB-1001", k=4))


@pytest.mark.parametrize("unit", ["a.-", "a", 'x "', '"ab', "`ab", "«ab", "a:", "a1 "])
def test_a_long_query_costs_time_in_proportion_to_its_size(unit: str) -> None:
    # ARRANGE: a pasted document of 100 000 characters, of one kind of run
    query = unit * (100_000 // len(unit))
    started = time.perf_counter()

    # ACT
    exact_expressions(query)

    # ASSERT: bounded (the query is cut, and what is read costs a fixed time per character)
    assert time.perf_counter() - started < 3


def test_expressions_in_the_first_characters_of_a_long_query_are_found_and_the_rest_is_not_read() -> None:
    query = 'the "late fee" and AB-1001 ' + "word " * (EXACT_QUERY_CHARS // 5) + 'then "far away" and ZZ-9999'

    assert exact_expressions(query) == ["late fee", "AB-1001"]


def test_a_code_like_token_longer_than_the_lookahead_is_still_found_when_it_shows_its_mark_early() -> None:
    token = "ab-" + "c" * 5000

    assert exact_expressions(f"see {token} now") == [token]
