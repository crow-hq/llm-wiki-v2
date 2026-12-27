# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""An entry given up after its failures is in no note. No search and no answer has its text: over MCP and on the command line they say, in
one line, that there are some. `status` names the first five and `read_note` gives the text of each, with all it was given with: a client
gives it again, and takes the one set aside out by its id. Nothing closes it by itself, whatever is filed or the journal forgets."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import json
import re
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

from llmw2 import FilerError, Wiki, cli
from llmw2 import filer as F
from llmw2.bundle import journal as J
from llmw2.bundle.origin import format_at, format_day, given_at
from llmw2.errors import ReplyInvalid
from llmw2.memory import Memory
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import ContentLLM, FakeClassifier, FakeLLM
from tests.wiki.test_memory import text as said_by
from tests.wiki.test_memory import through
from tests.wiki.test_memory_journal import one
from tests.wiki.test_purge_journal import complete, leftovers
from tests.wiki.test_remember import entries, make
from tests.wiki.test_researcher_crow import ANSWER, make_wiki
from tests.wiki.test_search_pending import paths

OLD = "topic: boat-1\nThe boat is at berth 17 of the marina."
NEW = "topic: boat-2\nThe boat moved to berth 31 of the marina."
LATER = "topic: boat-3\nThe boat moved to berth 40 of the marina."
LINKED = "topic: boat-2\nThe boat moved to berth 31.\n\n# See also\n\n- [Marina](marina.md)"
WORDS = "berth 31"
LINE = "1 memories set aside are in no note and not in these results: status names them"
AFTERNOON = datetime(2026, 12, 1, 15, 30, 0, 250, tzinfo=UTC)
NIGHT = datetime(2026, 12, 1, 0, 30, tzinfo=timezone(timedelta(hours=1)))  # the day before in UTC


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(F, "IDLE_POLL", 0.01)


def aside(bundle: Path, text: str = NEW, **how: Any) -> str:
    """A wiki with OLD in a note and `text` given up after three replies cut short: its id."""
    w, _ = make(bundle, ContentLLM(UsageTracker(), fail_on={WORDS: ReplyInvalid("reply cut")}))
    w.remember(OLD).wait(30)
    receipt = w.remember(text, **how)
    while receipt.state != "failed":
        with pytest.raises(FilerError):
            receipt.wait(30)
    w.close()
    return receipt.id


def opened(bundle: Path) -> Wiki:
    w, _ = make(bundle)
    w.cfg.mcp = True
    return w


def filed(w: Wiki, text: str, **how: Any) -> str:
    """`text` remembered and filed: its note."""
    receipt = w.remember(text, **how)
    receipt.wait(30)
    note = receipt.note
    w.drain(30)
    assert note
    return note


def warning(w: Wiki) -> str:
    return next(x for x in w.status()["warnings"] if "given up" in x)


def never_shown(w: Wiki, ident: str) -> None:
    """In no result, by its words or by its key's; the line says it, and `status` and `read_note` have it."""
    for query in ("boat berth 31", "boat"):
        for hit in w.search(query, k=20):
            assert "pending:" not in hit.path and WORDS not in f"{hit.title} {hit.summary} {hit.passages}"
        found = one(Memory(lambda: w), "search", {"query": query})
        assert found.content[-1].text == LINE == found.structured_content["set_aside"]
        assert WORDS not in str(found)
    assert w.status()["failed"] == 1 and ident in warning(w) and w.read_note(f"pending:{ident}").body == NEW


def test_no_search_has_it_and_status_and_read_note_do_also_in_another_process(bundle: Path) -> None:
    ident = aside(bundle, key="boat")
    for _ in range(2):
        w = opened(bundle)
        never_shown(w, ident)
        status = w.status()
        assert (status["queue"], status["failed"]) == (0, 1)
        for said in (warning(w), w.read_note(f"pending:{ident}").status):
            assert re.search(r'\(key "boat", no title, no at, no external, no fields; remembered 20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ\)', said)
            assert F.ASIDE_HOW in said
        w.close()


def test_the_one_seen_while_it_was_queued_goes_from_the_search_when_it_is_given_up(bundle: Path) -> None:
    w = opened(bundle)
    w._stop_filer()
    ident = w.remember(NEW, key="boat").id
    assert paths(w, "boat berth 31") == [f"pending:{ident}"] and w._set_aside() is None
    w._journal().journal.append(J.T_ABANDON, {"id": ident, "error": "reply cut"})
    never_shown(w, ident)
    w.close()


def test_the_answer_does_not_read_it_and_the_line_is_beside_the_answer(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    w = make_wiki(bundle, llm, classifier)
    w._stop_filer()
    w.cfg.mcp = True
    memory = Memory(lambda: w)
    kept = w.remember(OLD, title="Boat berth", key="boat").id
    llm.add(ANSWER, *[f"The boat is at berth 17 [pending:{kept}]."] * 2)
    before = one(memory, "recall", {"question": "At which berth is the boat?"}).structured_content
    ident = w.remember(NEW, title="Boat berth", key="boat").id
    w._journal().journal.append(J.T_ABANDON, {"id": ident, "error": "reply cut"})

    after = one(memory, "recall", {"question": "At which berth is the boat?"}).structured_content

    asked = [messages[-1]["content"] for op, messages in llm.calls if op == ANSWER]
    assert len(asked) == 2 and all(WORDS not in x and "berth 17" in x for x in asked)
    assert after == {**before, "set_aside": LINE} and "set_aside" not in before
    w.close()


def test_with_the_clients_models_the_line_is_beside_the_answer_too(bundle: Path) -> None:
    aside(bundle, key="boat")
    w = opened(bundle)
    w.cfg.mcp_models = "client"
    found, asked = through(Memory(lambda: w), "recall", {"question": "At which berth is the boat?"}, lambda _: "At berth 17.")
    assert found.structured_content["set_aside"] == LINE and asked and WORDS not in json.dumps(asked)
    w.close()


def test_with_none_set_aside_the_results_are_those_of_before(bundle: Path) -> None:
    w = opened(bundle)
    memory = Memory(lambda: w)
    assert one(memory, "search", {"query": "boat"}).structured_content == {"result": []}  # nor a journal
    filed(w, OLD, key="boat")
    found = one(memory, "search", {"query": "boat"})
    hits = [h.to_dict() for h in w.search("boat")]
    assert hits and found.structured_content == {"result": hits}
    assert [json.loads(c.text) for c in found.content] == hits
    w.close()


def test_the_command_line_says_it_beside_the_results(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ident = aside(bundle, key="boat")
    monkeypatch.setattr(cli, "make_wiki", lambda **_: make(bundle)[0])
    said = ["--bundle", str(bundle), "search", "boat berth", "--json"]
    assert cli.main(said) == 0
    out, err = capsys.readouterr()
    assert json.loads(out) and WORDS not in out and err.splitlines()[-1] == LINE
    w = opened(bundle)
    w.purge(f"pending:{ident}")
    w.close()
    assert cli.main(said) == 0
    assert capsys.readouterr() == (out, "")


# -- nothing brings its value back, nor closes it ------------------------------------------------------------------------------------


def reuse_the_journal(w: Wiki, gone: str) -> None:
    """A real reuse: the forget of another key seals the segment in use and reuses those before it, of the entry of `gone` too."""
    filed(w, "topic: rope-1\nThe rope is new.", key="rope")
    assert w.purge("rope") is not None and complete(w)
    assert gone not in [r.meta["id"] for r in entries(w.cfg.bundle)]


@pytest.mark.parametrize("how, since, again", [
    ({"key": "boat"}, LATER, {"key": "boat"}),
    ({"key": "boat"}, NEW, {"key": "boat"}),
    ({}, LATER, {}),
    ({}, NEW, {}),
    ({"title": "Berth", "fields": {"stage": "final"}, "at": AFTERNOON}, NEW, {}),  # the same words, with less than it was given with
    ({"key": "boat", "at": NIGHT}, NEW, {"key": "boat", "at": NIGHT.astimezone(UTC)}),  # and on another day, at the same time
])
def test_no_reuse_of_the_journal_brings_it_back_nor_closes_it(bundle: Path, how: dict[str, Any], since: str, again: dict[str, Any]) -> None:
    """A later text of its key, or the same text given again, is filed; then the journal loses the records of that one."""
    ident = aside(bundle, **how)
    w = opened(bundle)
    receipt = w.remember(since, **again)
    receipt.wait(30)
    note = receipt.note
    for _ in range(2):  # the second carries the copy
        reuse_the_journal(w, gone=receipt.id)
        for wiki in (w, opened(bundle)):  # this process, and one that reads the journal from its start
            assert wiki.status()["failed"] == 1 and ident in warning(wiki) and wiki.read_note(f"pending:{ident}").body == NEW
            assert note in paths(wiki, "boat berth") and not [p for p in paths(wiki, "boat berth 31") if p.startswith("pending:")]
            assert wiki._set_aside() == LINE
            if wiki is not w:
                wiki.close()
    w.close()


def test_nor_a_process_that_no_longer_remembers_what_was_filed_since(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "CLOSED_KEPT", 2)
    ident = aside(bundle, key="boat")
    w = opened(bundle)
    later = w.remember(LATER, key="boat").id
    w.drain(30)
    for n in range(4):
        filed(w, f"topic: rope-{n}\nRope {n} is new.")
    assert later not in w._journal().entries
    never_shown(w, ident)
    w.close()


def test_an_earlier_version_still_queued_is_shown_as_the_last_one_that_can_be(bundle: Path) -> None:
    """The text given up is not an answer, and an id of the one before does not lead to it."""
    w = opened(bundle)
    w._stop_filer()
    first, second = w.remember(OLD, key="boat").id, w.remember(NEW, key="boat").id
    w._journal().journal.append(J.T_ABANDON, {"id": second, "error": "reply cut"})
    assert paths(w, "boat berth 31") == [f"pending:{first}"] and w._set_aside() == LINE
    assert [w.read_note(f"pending:{i}").body for i in (first, second)] == [OLD, NEW]
    w.close()


# -- given again ---------------------------------------------------------------------------------------------------------------------

SENT = [
    (NEW, {"key": "boat"}),
    (NEW, {"key": "boat", "title": 'Berth of the "boat"'}),
    (LINKED, {"key": "boat"}),
    (NEW, {}),
    (NEW + "\n", {"key": "boat", "at": AFTERNOON}),
    (NEW, {"key": 'the "old" boat', "at": NIGHT}),
    (NEW, {"external": True}),
    (NEW, {"key": "boat", "at": NIGHT, "external": True}),
]


@pytest.mark.parametrize("where", ["read_note", "status"])
@pytest.mark.parametrize("text, how", SENT)
def test_given_again_with_what_is_said_of_it_and_taken_out_by_its_id_nothing_is_lost(
    bundle: Path, where: str, text: str, how: dict[str, Any]
) -> None:
    ident = aside(bundle, text, **how)
    w = opened(bundle)
    memory = Memory(lambda: w)

    # ACT: a client that reads the text and what goes with it, sends back that alone, and takes the one set aside out
    shown = said_by(one(memory, "read_note", {"path": f"pending:{ident}"}))
    head, body = shown.split(F.ASIDE_HOW + ".\n\n")
    said = (head if where == "read_note" else warning(w)).split("; remembered ")[0]
    again: dict[str, Any] = {"text": body}
    for name in ("key", "title", "at"):
        if (given := re.search(name + r' ("(?:[^"\\]|\\.)*")', said)) is not None:
            again[name] = json.loads(given[1])
    if "external true" in said:
        again["external"] = True
    kept = one(memory, "remember", again).structured_content["id"]
    w.drain(30)
    receipt = w.receipt(kept)
    assert w.status()["failed"] == 1 and receipt is not None and receipt.note and receipt.key == w._journal().entries[ident].key
    whole = (bundle / receipt.note).read_bytes()
    report = one(memory, "forget", {"id": ident, "confirm": True}).structured_content

    assert (report["entries"], report["notes"]) == (1, []) and w.status()["failed"] == 0 and w._set_aside() is None
    assert (bundle / receipt.note).read_bytes() == whole and WORDS.encode() in whole
    saved = w.read_note(receipt.note)
    assert saved.external is how.get("external", False)
    assert w._event_day(saved) == (format_day(how["at"]) if "at" in how else "")
    assert again.get("title") == how.get("title") and body.rstrip() == text.rstrip() and ("key" in again) is ("key" in how)
    w.close()


def test_given_again_with_no_key_the_purge_of_its_key_takes_its_text_out(bundle: Path) -> None:
    ident = aside(bundle, key="boat")
    w = opened(bundle)
    other = w.remember(NEW)  # another memory, of the same words
    w.drain(30)
    note = other.note

    report = w.purge("boat")
    assert report is not None and (report.entries, report.notes) == (1, [])
    assert w.status()["failed"] == 0 and note and (bundle / note).is_file()
    with pytest.raises(FileNotFoundError):
        w.read_note(f"pending:{ident}")
    assert w.purge(other.key) is not None
    assert complete(w) and leftovers(bundle, WORDS) == []
    w.close()


@pytest.mark.parametrize("given_up", [True, False])
def test_a_text_not_filed_yet_is_read_whole_with_a_see_also_of_its_own(bundle: Path, given_up: bool) -> None:
    if given_up:
        ident = aside(bundle, LINKED, key="boat")
    else:
        made, _ = make(bundle)
        made._stop_filer()
        ident = made.remember(LINKED, key="boat").id
        made.close()
    w = opened(bundle)
    w._stop_filer()
    assert f"\n\n{LINKED}" in said_by(one(Memory(lambda: w), "read_note", {"path": f"pending:{ident}"}))
    assert w.read_note(f"pending:{ident}").full_text().endswith(LINKED)  # as `ask` reads one still queued
    w.close()


def test_the_warning_names_the_first_five_and_both_limits_of_the_queue(bundle: Path) -> None:
    w, _ = make(bundle)
    w._stop_filer()
    hub, idents = w._journal(), []
    for i in range(6):
        idents.append(w.remember(f"text {i}", key=f"k{i}", fields={"stage": "final"}).id)
        hub.journal.append(J.T_ABANDON, {"id": idents[-1], "error": "reply cut"})
    said = warning(w)
    assert [i for i in idents if i in said] == idents[:5] and "; and 1 more. " in said
    assert 'key "k4", no title, no at, no external, fields {"stage": "final"}' in said
    taken, half = hub.backlog_bytes()[1], hub.journal.segment_size // 2
    assert taken > 0 and f"6 of {F.QUEUE_LIMIT} places and {taken} of {half} bytes" in said
    w.close()


@pytest.mark.parametrize("hours", [-12, -3.5, 0, 1, 5.75, 14])
@pytest.mark.parametrize("clock", [(0, 5), (12, 0), (23, 55)])
def test_an_at_given_back_is_the_same_time_and_day(hours: float, clock: tuple[int, int]) -> None:
    at = datetime(2026, 3, 1, *clock, 7, 42, tzinfo=timezone(timedelta(hours=hours)))
    again = datetime.fromisoformat(given_at(format_at(at), format_day(at)))
    assert (format_at(again), format_day(again)) == (format_at(at), format_day(at))
