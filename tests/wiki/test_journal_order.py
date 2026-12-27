# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The order of the journal is the order of the versions, whatever the clock says or the compaction moves; a text given again after
another one is a new version of its key; a memory set aside is said so."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import json
import time
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from fastapi.testclient import TestClient

from llmw2 import Origin, searchindex
from llmw2 import filer as F
from llmw2 import wiki as W
from llmw2.bundle import journal as J
from llmw2.bundle.origin import content_hash
from llmw2.memory import queued
from llmw2.models.usage import UsageTracker
from llmw2.server import create_app
from tests.wiki.fakes import ContentLLM
from tests.wiki.test_remember import entries, make
from tests.wiki.test_search_pending import paths

V1 = "topic: anchor-1\nThe anchor budget is oldcode-1111 in phase alpha."
V2 = "topic: anchor-1\nThe anchor budget is newcode-2222 in phase beta."
ROPE = "topic: rope-1\nThe rope is new."


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(F, "RETRY_LAST", 0.2)
    monkeypatch.setattr(F, "IDLE_POLL", 0.01)


def say(w: Any, text: str, **how: Any) -> Any:
    r = w.remember(text, **how)
    r.wait(30)
    w.drain(30)
    return r


def bodies(w: Any) -> str:
    return "\n".join(n.body for n in w.store.load().all_notes())


def in_force(w: Any, key: str) -> str:
    record = w.origin(Origin("remember", "", key).key)
    return w.store.read(record.raw.lstrip("/")).body.strip()


def test_order_kept_when_entries_are_carried_forward(bundle: Path) -> None:
    w, _ = make(bundle, ContentLLM(UsageTracker(), fail_on={"anchor": ConnectionError("model down")}))
    w._stop_filer()
    rope = w.remember(ROPE)
    w.remember(V1, key="anchor")
    w._journal().journal.seal()
    w.remember(V2, key="anchor")
    w._filer_stopped = False
    w._start_filer()
    rope.wait(30)
    for _ in range(500):
        if rope.id not in [r.meta["id"] for r in entries(bundle)]:
            break
        time.sleep(0.01)
    w.close()
    assert [r.text.decode() for r in entries(bundle)] == [V2, V1]
    w, _ = make(bundle)
    say(w, "topic: rope-2\nThe rope is long.")
    assert in_force(w, "anchor") == V2
    w.close()


@pytest.mark.parametrize("what", ["search", "note"])
def test_clock_set_back_between_two_queued_versions(bundle: Path, monkeypatch: pytest.MonkeyPatch, what: str) -> None:
    w, _ = make(bundle)
    w._stop_filer()
    ore = iter(["2026-12-25T12:00:10.000000+00:00", "2026-12-25T12:00:05.000000+00:00"])
    monkeypatch.setattr(W, "format_at", lambda _: next(ore))
    w.remember(V1, key="anchor")
    second = w.remember(V2, key="anchor").id
    monkeypatch.undo()
    if what == "search":
        assert paths(w, "anchor budget") == [f"pending:{second}"]
    else:
        w._filer_stopped = False
        w._start_filer()
        w.drain(30)
        assert in_force(w, "anchor") == V2
    w.close()


def test_set_aside_in_a_new_segment_is_not_searched(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(searchindex, "LISTING_LOOK", 1.0)
    w, _ = make(bundle)
    w._stop_filer()
    ident = w.remember(V1, key="anchor").id
    assert paths(w, "anchor budget") == [f"pending:{ident}"]
    j = w._journal().journal
    j.seal()
    j.append(J.T_ABANDON, {"id": ident, "error": "reply cut"})
    assert paths(w, "anchor budget") == []
    w.close()


def test_http_note_says_a_memory_is_set_aside(bundle: Path) -> None:
    w, _ = make(bundle)
    w._stop_filer()
    ident = w.remember(V1, key="anchor").id
    w._journal().journal.append(J.T_ABANDON, {"id": ident, "error": "reply cut"})
    got = TestClient(create_app(w)).get("/note", params={"path": f"pending:{ident}"})
    assert got.status_code == 200 and "Set aside" in json.dumps(got.json())
    w.close()


def test_a_late_copy_of_a_forgotten_entry_keeps_the_later_one(tmp_path: Path) -> None:
    late, j = F.Hub(tmp_path), J.Journal(tmp_path)
    j.prepare()
    at = "2026-12-25T12:00:00.000000+00:00"
    j.append_entry(V1, key="anchor", hash="h", at=at, id="old")
    j.append(J.T_ABANDON, {"id": "old", "error": "reply cut"})
    late.refresh()
    first = late.entries["old"].seg
    j.seal()
    j.append_entry("", state={"forget": {"files": True, "ids": ["old"]}})
    j.append_entry(V1, key="anchor", hash="h", at=at, id="again")
    late.journal.sync(F.carry(late, late.entries["old"]))
    assert j.recycle(first)
    fresh = F.Hub(tmp_path)
    fresh.refresh()
    assert fresh.by_sig.get(fresh.entries["again"].sig) == "again"


@pytest.mark.parametrize("reopened", [False, True])
def test_a_b_a_with_one_key_leaves_a(bundle: Path, reopened: bool) -> None:
    w, _ = make(bundle)
    say(w, V1, key="anchor")
    say(w, V2, key="anchor")
    if reopened:
        w.close()
        w, _ = make(bundle)
    say(w, V1, key="anchor")
    assert in_force(w, "anchor") == V1
    w.close()


@pytest.mark.parametrize("external", [False, True])
def test_status_and_remember_say_what_holds_the_queue(bundle: Path, external: bool) -> None:
    w, _ = make(bundle, ContentLLM(UsageTracker(), fail_on={"anchor": ConnectionError("timed out")}))
    first, later = (w.remember(text, key="anchor", external=external) for text in (V1, V2))
    rope = w.remember(ROPE)
    for _ in range(500):
        if first.held() and rope.state == "filed":
            break
        time.sleep(0.02)
    said = [x for x in w.status()["warnings"] if x.startswith(f"pending:{first.id} (")]
    assert len(said) == 1 and "times in a row" in said[0] and "with 1 more of its key" in said[0] and "timed out" in said[0]
    assert ('key "anchor"' in said[0]) is not external and ("anchor-1" in said[0]) is not external
    assert queued(later)["warning"].startswith(f"pending:{first.id} (") and later.state == "queued"  # its key is not passed over
    assert rope.state == "filed" and rope.held() is None
    assert queued(later, True)["warning"].endswith("call reply with `job` and {}")  # the client's models go on only so
    w.close()


def test_a_queue_that_moves_adds_nothing(bundle: Path) -> None:
    w, _ = make(bundle)
    w._stop_filer()
    kept = w.remember(V1, key="anchor")
    assert "warning" not in queued(kept) and not [x for x in w.status()["warnings"] if "held" in x]
    w.close()


@pytest.mark.parametrize("at", [None, datetime(2026, 3, 1, tzinfo=UTC)])
def test_a_retry_returns_the_first_receipt(bundle: Path, at: datetime | None) -> None:
    w, _ = make(bundle)
    w._stop_filer()
    first = w.remember(V1, key="anchor", at=at).id
    assert w.remember(V1, key="anchor", at=at).id == first  # still the key's last version
    w.remember(V2, key="anchor")
    again = w.remember(V1, key="anchor", at=at).id
    assert (again == first) == (at is not None)  # the same `at` says it is the same observation
    if at is None:
        assert w.remember(V1, key="anchor").id == again
    w.close()


@pytest.mark.parametrize("copied", [True, False])
@pytest.mark.parametrize("boot", [True, False])
@pytest.mark.parametrize("what", ["search", "note"])
def test_a_queue_of_an_earlier_release(bundle: Path, what: str, boot: bool, copied: bool) -> None:
    """Records with no place of their own: V1 copied after V2 by a reuse, or (not `copied`) written in order with a clock set back."""
    if not copied and not boot:
        pytest.skip("nothing tells a clock set back from a copy with no boot clock")
    j = J.Journal(bundle)
    j.prepare()
    origin = Origin("remember", "", "anchor").to_dict()

    def put(text: str, ident: str, second: int, tick: float) -> None:
        j.append_entry(
            text, key="anchor", hash=content_hash(text), origin=origin, at=f"2026-12-25T12:00:{second:02}.000000+00:00",
            boot=["b1", tick] if boot else None, id=ident,
        )

    put(V1, "v1", 10 if not copied else 1, 10.0)
    j.seal()
    put(V2, "v2", 5, 20.0)
    if copied:
        put(V1, "v1", 1, 10.0)
        assert j.recycle(1)
    j.close()
    w, _ = make(bundle)
    w._stop_filer()
    if what == "search":
        assert paths(w, "anchor budget") == ["pending:v2"]
    else:
        w._filer_stopped = False
        w._start_filer()
        w.drain(30)
        assert in_force(w, "anchor") == V2
    w.close()


def test_reading_a_journal_of_an_earlier_release_does_not_walk_the_entries(bundle: Path) -> None:
    walked = [0]

    class Counting(OrderedDict[str, Any]):
        def values(self) -> Any:
            for v in super().values():
                walked[0] += 1
                yield v

    j = J.Journal(bundle)
    j.prepare()
    last = None
    for i in range(1500):
        at = f"2026-12-25T12:{i // 60:02}:{i % 60:02}.000000+00:00"
        last = j.append_entry(f"text {i}", key=f"k{i}", hash=str(i), at=at, boot=["b1", float(i)], sync=False)
        j.append(J.T_DONE, {"id": last.id}, sync=False)
    assert last is not None
    j.sync(last)
    hub = F.Hub(bundle)
    hub.entries = Counting()
    hub.refresh()
    assert walked[0] < 20 * 1500


@pytest.mark.parametrize("copied", [False, True])
def test_a_restart_with_the_clock_set_back_keeps_the_later_version(bundle: Path, monkeypatch: pytest.MonkeyPatch, copied: bool) -> None:
    """V1, the machine restarts with its clock set back, V2; then (copied) a reuse copies V1 after V2."""
    v1, v2 = "topic: anchor-1\nThe budget is 1111.", "topic: anchor-1\nThe budget is 2222."
    monkeypatch.setattr(W, "format_at", lambda _: "2026-12-25T12:00:10.000000+00:00")
    monkeypatch.setattr(J, "boot_clock", lambda: ("b1", 10.0))
    w, _ = make(bundle)
    w._stop_filer()
    w.remember(v1, key="anchor")
    first = w._journal().journal.seal() - 1
    monkeypatch.setattr(W, "format_at", lambda _: "2026-12-25T12:00:05.000000+00:00")
    monkeypatch.setattr(J, "boot_clock", lambda: ("b2", 1.0))
    second = w.remember(v2, key="anchor").id
    if copied:
        assert F.reuse(w._journal(), first)
    fresh = F.Hub(bundle)
    fresh.refresh()
    assert fresh.latest()["anchor", False] == second
    w.close()


def test_a_retry_finds_the_last_entry_also_after_a_copy(bundle: Path) -> None:
    v1, v2 = "topic: anchor-1\nThe budget is 1111.", "topic: anchor-1\nThe budget is 2222."
    w, _ = make(bundle)
    w._stop_filer()
    w.remember(v1, key="anchor")
    first = w._journal().journal.seal() - 1
    w.remember(v2, key="anchor")
    last = w.remember(v1, key="anchor").id
    assert F.reuse(w._journal(), first)
    w.close()
    w, _ = make(bundle)
    w._stop_filer()
    assert w.remember(v1, key="anchor").id == last
    w.close()


def test_a_b_a_given_without_waiting_leaves_a(bundle: Path) -> None:
    """The last one is prepared while the one before it is not filed yet: what was "unchanged" then is looked at again."""
    w, _ = make(bundle)
    say(w, V1, key="anchor")
    w._stop_filer()
    for text in (V2, V1):
        w.remember(text, key="anchor")
    w._filer_stopped = False
    w._start_filer()
    w.drain(30)
    assert in_force(w, "anchor") == V1
    w.close()
