# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A text that the model refuses does not hold the others: they are filed before it, and when it is filed at last it is as old as it was."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import random
import re
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from llmw2 import FilerError, ModelError, Origin, Wiki, WikiConfig
from llmw2 import filer as F
from llmw2.bundle import journal as J
from llmw2.bundle.document import OKFDocument
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import ContentLLM, FakeClassifier
from tests.wiki.test_purge_journal import wait_for
from tests.wiki.test_remember import make, notes, raws

DOWN = ModelError("HTTP 400: refused by the content filter", status=400)


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(F, "RETRY_LAST", 0.2)
    monkeypatch.setattr(F, "IDLE_POLL", 0.01)


def refusing(bundle: Path, *words: str) -> tuple[Wiki, ContentLLM]:
    """A wiki whose model refuses the texts with one of `words` ("topic: ": all), until `fail_on` is cleared."""
    return make(bundle, ContentLLM(UsageTracker(), fail_on=dict.fromkeys(words, DOWN)))


@pytest.mark.parametrize("many", [1, 4])
def test_the_texts_the_model_refuses_do_not_hold_those_of_ten_agents(bundle: Path, monkeypatch: pytest.MonkeyPatch, many: int) -> None:
    w, llm = refusing(bundle, "poison")
    refused = [w.remember(f"topic: bad-{n}\npoison.", key=f"k:bad-{n}") for n in range(many)]
    bad, hub = refused[0], w._journal()
    wait_for(lambda: len(hub.errors) == many and all(count > 2 for count, _ in hub.errors.values()))  # alone for a while
    assert hub.strikes == many  # tried again and again, they do not make the others wait longer
    monkeypatch.setattr(F, "RETRY_LAST", 2.0)  # not all the time of a slow machine for the texts refused
    good: list[Any] = []

    def agent(n: int) -> None:
        for i in range(10):
            good.append(w.remember(f"topic: agent{n}-{i}\nfact {n}-{i}.", key=f"k:{n}-{i}", timeout=30))

    agents = [threading.Thread(target=agent, args=(n,)) for n in range(10)]
    for a in agents:
        a.start()
    for a in agents:
        a.join(60)
    wait_for(lambda: len(good) == 100 and all(r.state == "filed" for r in good), 120)
    assert all(r.state in ("queued", "filing") for r in refused) and len(raws(bundle)) == 100
    wait_for(bad.held)
    said = bad.held()
    assert said in w.status()["warnings"] and f"pending:{bad.id}" in said and "the others are filed" in said and "400" in said
    assert all(r.held() is None for r in good)
    llm.fail_on.clear()
    drained(w)
    assert len(raws(bundle)) == 100 + many and w.check() == []
    w.close()


def test_a_model_that_is_down_is_asked_as_rarely_as_before(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_LAST", 30.0)
    monkeypatch.setattr(F.Filer, "_pass", lambda *a: None)  # the second it takes would hide too short a delay
    w, llm = refusing(bundle, "topic: ")
    w._stop_filer()
    receipts = [w.remember(f"topic: agent-{i}\nfact {i}.", key=f"k:{i}") for i in range(30)]
    w._filer_stopped = False
    w._start_filer()
    time.sleep(1.4)
    assert w._journal().error_seq <= 7  # the first two at once, then after 0.05, 0.1, 0.2, 0.4 s: one more than one text tried alone
    assert len(llm.calls) <= 7 + F.AHEAD * w.cfg.concurrency  # what was asked ahead before the first failure
    wait_for(receipts[-1].held)
    assert receipts[-1].held().startswith("the queue is held: ") and "29 more" in receipts[-1].held()
    llm.fail_on.clear()
    drained(w)
    assert len(raws(bundle)) == 30 and w.check() == []
    w.close()


def test_a_disk_that_is_full_when_a_text_is_passed_does_not_end_the_filer(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w, _ = refusing(bundle, "poison")
    real, full = w._journal().journal.append, [OSError(28, "No space left on device")] * 3

    def append(kind: Any, meta: dict[str, Any], *text: Any, **how: Any) -> Any:
        if "aside" in meta and full:
            raise full.pop()
        return real(kind, meta, *text, **how)

    monkeypatch.setattr(w._journal().journal, "append", append)
    bad, good = w.remember("topic: bad-1\npoison."), w.remember("topic: rope-1\nThe rope is new.")
    wait_for(lambda: good.state == "filed")
    assert not full and w._journal().entries[bad.id].aside and bad.state != "filed"
    w.close()


@pytest.mark.parametrize("reopened", [False, True])
def test_the_later_text_of_a_key_waits_for_the_one_refused(bundle: Path, reopened: bool) -> None:
    w, _ = refusing(bundle, "old value")
    old, new = w.remember("topic: port-1\nold value 8080.", key="k:port"), w.remember("topic: port-1\nnew value 9090.", key="k:port")
    other = w.remember("topic: rope-1\nthe rope is new.")
    wait_for(lambda: other.state == "filed" and w._journal().errors[old.id][0] > 1)
    assert new.state == "queued" and (hub := w._journal()).entries[old.id].aside and hub.entries[new.id].aside
    if reopened:
        w.close()
        w, _ = make(bundle)
    else:
        w.llm.fail_on.clear()
    drained(w)
    record = w.origin(Origin("remember", "", "k:port").key)
    assert "new value 9090" in w.store.read_raw(record.raw)[1] and w.check() == []
    w.close()


class Credulous(FakeClassifier):
    """Routes a text to the folder of its topic and, asked whether a document changes a note on the same port, always says that it does:
    which of the two is the later one is not its to know. `same`: a title it says any text belongs under."""

    same = ""

    def ask(self, state: str, questions: dict[str, dict[str, Any]], *, op: str = "") -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for key, q in questions.items():
            if q["type"] == "choice":
                options = list(q["criteria"])
                pick = next((o for o in options if o.strip("/") in ("port", "Here", "replace")), options[0])
                out[key] = {"type": "choice", "choice": pick, "probabilities": {pick: 0.95}, "confidence": 0.95}
            else:
                yes = key.startswith("u") or (self.same and self.same in q["instructions"])
                out[key] = {"type": "noul", "noul": 0.95 if yes else 0.0}
        self.calls.append((op, state, questions))
        self.usage.record("classifier", self.model, 1, 1, op=op, cost=None)
        return out


def crow(bundle: Path, *words: str) -> Wiki:
    usage = UsageTracker()
    llm = ContentLLM(usage, fail_on=dict.fromkeys(words, DOWN))
    w = Wiki(WikiConfig(bundle=bundle, mode="crow"), llm=llm, classifier=Credulous(usage))
    w.init()
    if w.store.load().find("port") is None:
        w.store.create_folder(w.store.load(), "port", "The ports of the services.")
    return w


def drained(w: Wiki) -> None:
    """Drain after the model began to answer: an attempt that was going on then may still report its error."""
    with contextlib.suppress(FilerError):
        w.drain(30)
    w.drain(30)


def arcs(bundle: Path) -> list[tuple[str, str]]:
    """(the later text, the earlier one) of each arc, by the words "old" and "new" in their notes."""
    word = {p.relative_to(bundle).as_posix(): re.findall(r"\b(old|new) port|$", p.read_text("utf-8"))[0] for p in notes(bundle)}
    changed_by = {rel: OKFDocument.read(bundle / rel).frontmatter.get("changed_by", []) for rel in word}
    return sorted((word[arc["note"]], word[rel]) for rel, given in changed_by.items() for arc in given)


OLD = "topic: port-1\nThe old port of service ZK-4471 is 8080."
NEW = "topic: port-2\nThe new port of service ZK-4471 is 9090."


@pytest.mark.parametrize("refused", [False, True])
def test_a_value_filed_late_does_not_come_back_as_the_current_one(bundle: Path, refused: bool) -> None:
    w = crow(bundle, *(["old port"] if refused else []))
    for n in range(3):  # a value is rare when few of the notes hold it
        w.remember(f"topic: rope-{n}\nThe rope number {n} is blue.")
    w.drain(30)
    old = w.remember(OLD, key="agent-a")
    if refused:
        wait_for(lambda: w._journal().errors)
    else:
        w.drain(30)
    new = w.remember(NEW, key="agent-b")
    new.wait(30)
    if refused:
        assert old.state != "filed"
        w.llm.fail_on.clear()
    drained(w)
    assert arcs(bundle) == [("new", "old")]  # as when they are filed in their order
    ports = [t for p in raws(bundle) if "ZK-4471" in (t := p.read_text("utf-8"))]
    assert ["8080" in t for t in ports] == [True, False]  # a rebuild files them in the order of the names of the copies
    w.rebuild(w.raw_items())
    assert arcs(bundle) == [("new", "old")] and w.check() == []
    w.close()


def test_a_value_filed_late_is_marked_also_with_no_rare_value_in_common(bundle: Path) -> None:
    w = crow(bundle, "old port")
    old = w.remember("topic: port-1\nThe old port is the one on the left.", key="agent-a")
    wait_for(lambda: w._journal().errors)
    w.remember("topic: port-2\nThe new port is the one on the right.", key="agent-b").wait(30)
    w.classifier.same = "About port-2"  # the two are on one subject
    w.llm.fail_on.clear()
    drained(w)
    assert old.state == "filed" and arcs(bundle) == [("new", "old")] and w.check() == []
    w.close()


@pytest.mark.parametrize(("new", "marks"), [("is external", []), ("has lost its copy", [("new", "old")])])
def test_a_later_text_that_is_external_or_has_lost_its_copy_does_not_stop_the_one_filed_late(bundle: Path, new: str, marks: Any) -> None:
    w = crow(bundle, "old port")
    for n in range(3):
        w.remember(f"topic: rope-{n}\nThe rope number {n} is blue.")
    w.drain(30)
    old = w.remember(OLD, key="agent-a")
    wait_for(lambda: w._journal().errors)
    w.remember(NEW, key="agent-b", external=new == "is external").wait(30)
    if new == "has lost its copy":
        next(p for p in raws(bundle) if "new port" in p.read_text("utf-8")).unlink()
    w.llm.fail_on.clear()
    drained(w)
    assert old.state == "filed" and arcs(bundle) == marks
    w.close()


def test_a_text_filed_again_by_the_purge_of_another_keeps_the_mark_of_what_changed_it(bundle: Path) -> None:
    w = crow(bundle)
    for n in range(3):
        w.remember(f"topic: rope-{n}\nThe rope number {n} is blue.")
    w.remember(OLD, key="agent-a")
    w.drain(30)
    w.classifier.same = "About port-1"
    w.remember("topic: port-1\nThe door of the room is red.", key="door")
    w.drain(30)
    w.classifier.same = ""
    time.sleep(1.1)  # which arrived later is told by the second
    w.remember(NEW, key="agent-b")
    w.drain(30)
    assert len(notes(bundle)) == 5 and arcs(bundle) == [("new", "old")]
    w.purge(Origin("remember", "", "door").key)
    assert arcs(bundle) == [("new", "old")] and "door" not in "".join(p.read_text("utf-8") for p in notes(bundle))
    w.close()


def test_the_place_of_a_text_passed_by_others_is_carried_and_read_by_a_release_that_does_not_know_it(tmp_path: Path) -> None:
    j = J.Journal(tmp_path)
    j.prepare()
    j.append_entry(OLD, key="k", hash="h", at="2026-12-25T12:00:00.000000+00:00", id="old")
    j.append(J.T_ATTEMPT, {"id": "old", "error": "e", "n": 1})
    j.append(J.T_ATTEMPT, {"id": "old", "aside": "20261225-120001", "error": "e", "n": 1})
    hub = F.Hub(tmp_path)
    hub.refresh()
    j.seal()
    hub.journal.sync(F.carry(hub, hub.entries["old"]))
    assert j.recycle(1)
    fresh = F.Hub(tmp_path)
    fresh.refresh()
    assert (fresh.entries["old"].aside, fresh.entries["old"].attempts) == ("20261225-120001", 1)


def test_a_later_version_of_a_key_does_not_overtake_when_two_keys_fail(bundle: Path) -> None:
    w, llm = refusing(bundle, "poison", "old value")
    w._stop_filer()
    w.remember("topic: bad-1\npoison.", key="k:bad")
    w.remember("topic: port-1\nold value 8080.", key="k:port")
    new = w.remember("topic: port-1\nnew value 9090.", key="k:port")
    w._filer_stopped = False
    w._start_filer()
    wait_for(lambda: len(w._journal().errors) == 2 and all(c >= 2 for c, _ in w._journal().errors.values()))
    stayed = new.state == "queued"
    llm.fail_on.clear()
    drained(w)
    record = w.origin(Origin("remember", "", "k:port").key)
    assert stayed and "new value 9090" in w.store.read_raw(record.raw)[1] and w.check() == []
    w.close()


def test_a_later_user_note_marks_an_earlier_external_text_filed_late(bundle: Path) -> None:
    w = crow(bundle, "old port")
    for n in range(3):
        w.remember(f"topic: rope-{n}\nThe rope number {n} is blue.")
    w.drain(30)
    old = w.remember(OLD, key="agent-a", external=True)
    wait_for(lambda: w._journal().errors)
    w.remember(NEW, key="agent-b", external=False).wait(30)
    assert old.state != "filed"
    w.llm.fail_on.clear()
    wait_for(lambda: old.state == "filed")  # not `drain`: an attempt that had begun may still fail
    assert arcs(bundle) == [("new", "old")] and w.check() == []
    w.close()


def test_a_late_revision_of_an_existing_key_is_marked_by_a_later_note(bundle: Path) -> None:
    w = crow(bundle, "old port")
    for n in range(3):
        w.remember(f"topic: rope-{n}\nThe rope number {n} is blue.")
    w.remember("topic: port-1\nService alpha is healthy.", key="agent-a")
    w.drain(30)
    old = w.remember(OLD, key="agent-a")
    wait_for(lambda: w._journal().errors)
    w.remember(NEW, key="agent-b").wait(30)
    assert old.state != "filed"
    w.llm.fail_on.clear()
    wait_for(lambda: old.state == "filed")  # not `drain`: an attempt that had begun may still fail
    assert arcs(bundle) == [("new", "old")] and w.check() == []
    w.close()


def test_failed_entries_do_not_hammer_a_down_model_after_one_success(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_LAST", 0.05)
    monkeypatch.setattr(F.Filer, "_pass", lambda *a: None)
    w, llm = refusing(bundle, "poison")
    w._stop_filer()
    for i in range(12):
        w.remember(f"topic: bad-{i}\npoison {i}.", key=f"k:bad-{i}")
    w._filer_stopped = False
    w._start_filer()
    wait_for(lambda: len(w._journal().errors) == 12)
    monkeypatch.setattr(F, "RETRY_LAST", 30.0)
    before = w._journal().error_seq
    w.remember("topic: good-1\nok.", key="k:good").wait(30)  # resets `strikes` to 0
    time.sleep(1.4)
    assert w._journal().error_seq - before <= 8
    llm.fail_on.clear()
    drained(w)
    assert len(raws(bundle)) == 13 and w.check() == []
    w.close()


def test_a_rebuild_keeps_the_later_version_of_a_key_passed_with_its_earlier(bundle: Path) -> None:
    w, llm = refusing(bundle, "old value")
    old = w.remember("topic: port-2\nold value 8080.", key="k:port")
    wait_for(lambda: old.id in w._journal().errors)
    time.sleep(1.1)  # arrived in a later second than `old`
    w.remember("topic: port-1\nnew value 9090.", key="k:port")
    w.remember("topic: rope-1\nthe rope is new.").wait(30)
    llm.fail_on.clear()
    drained(w)
    w.rebuild(w.raw_items())
    record = w.origin(Origin("remember", "", "k:port").key)
    assert "new value 9090" in w.store.read_raw(record.raw)[1] and w.check() == []
    w.close()


@pytest.mark.parametrize(("cut_by", "many"), [("a drain", 1), ("a drain", 2), ("a filing", 2)])
def test_the_delays_end_with_a_drain_and_that_of_many_failures_with_a_filing(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, cut_by: str, many: int
) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 60.0 if cut_by == "a drain" else 0.05)
    monkeypatch.setattr(F, "RETRY_LAST", 60.0)
    w, llm = refusing(bundle, "poison")
    bad = [w.remember(f"topic: bad-{n}\npoison.") for n in range(many)]
    wait_for(lambda: len(w._journal().errors) == many)
    if cut_by == "a filing":
        w._journal().rest = time.monotonic() + 60  # as after many failures
    llm.fail_on.clear()
    if cut_by == "a drain":
        w.drain(30)
    else:
        w.remember("topic: rope-1\nThe rope is new.")
    wait_for(lambda: all(r.state == "filed" for r in bad))
    w.close()


def test_a_model_down_for_days_does_not_end_the_filer(bundle: Path) -> None:
    w, llm = refusing(bundle, "poison")
    bad = w.remember("topic: bad-1\npoison.")
    wait_for(lambda: w._journal().errors)
    w._journal().errors[bad.id] = (2000, "HTTP 503")  # two to that power is no number of seconds
    wait_for(lambda: w._journal().errors[bad.id][0] > 2001)
    llm.fail_on.clear()
    drained(w)
    assert bad.state == "filed"
    w.close()


def test_what_passes_a_text_is_filed_in_a_later_second_also_by_another_process(bundle: Path) -> None:
    w, _ = make(bundle)
    w._stop_filer()
    ident = w.remember("topic: rope-1\nThe rope is new.").id
    w._journal().refresh()
    entry = w._journal().entries[ident]
    entry.aside = f"{datetime.now(UTC):%Y%m%d-%H%M%S}"  # said by one that ended within this second
    F.Filer._pass(SimpleNamespace(hub=w._journal()), [entry])
    assert f"{datetime.now(UTC):%Y%m%d-%H%M%S}" > entry.aside
    w.close()


@pytest.mark.parametrize("topic", ["port-1", "port-9"])
def test_two_texts_that_waited_for_two_purges_keep_their_order(bundle: Path, monkeypatch: pytest.MonkeyPatch, topic: str) -> None:
    w = crow(bundle)
    for n in range(3):
        w.remember(f"topic: rope-{n}\nThe rope number {n} is blue.")
    w.drain(30)
    w._stop_filer()
    held, real, keys = ["agent-a", "agent-b"], w._purge_files, w._purge_keys

    def held_file(key: str, *a: Any, **k: Any) -> Any:
        if any(key.endswith(h) for h in held):
            raise PermissionError(13, "another program holds it", "/port/one.md")
        return real(key, *a, **k)

    monkeypatch.setattr(w, "_purge_files", held_file)
    monkeypatch.setattr(w, "_purge_keys", lambda: keys() | {Origin("remember", "", k).key for k in ("agent-a", "agent-b")})
    for key in held:
        w._journal().journal.append_entry("", state={"forget": {"kh": F.key_hash(key)}})
    old, new = w.remember(OLD.replace("port-1", topic), key="agent-a"), w.remember(NEW, key="agent-b")
    other = w.remember("topic: rope-7\nThe rope number 7 is red.")
    w._filer_stopped = False
    w._start_filer()
    wait_for(lambda: other.state == "filed")
    passed = w._journal().entries
    [name] = [p.name for p in raws(bundle) if "number 7" in p.read_text("utf-8")]
    assert passed[old.id].aside < passed[new.id].aside < name[:15]
    held.remove("agent-b")  # the file of the later one is let go first
    wait_for(lambda: new.state == "filed")
    assert old.state != "filed"
    held.clear()
    w.drain(30)
    assert arcs(bundle) == [("new", "old")]
    w.rebuild(w.raw_items())
    assert arcs(bundle) == [("new", "old")] and w.check() == []
    w.close()


def test_a_process_that_dies_as_it_passes_several_keys_leaves_their_order(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = crow(bundle)
    for n in range(3):
        w.remember(f"topic: rope-{n}\nThe rope number {n} is blue.")
    w.drain(30)
    w._stop_filer()
    held, real, keys = ["agent-a", "agent-b", "agent-c"], w._purge_files, w._purge_keys
    theirs = {Origin("remember", "", k).key for k in held}

    def held_file(key: str, *a: Any, **k: Any) -> Any:
        if any(key.endswith(h) for h in held):
            raise PermissionError(13, "another program holds it", "/port/one.md")
        return real(key, *a, **k)

    monkeypatch.setattr(w, "_purge_files", held_file)
    monkeypatch.setattr(w, "_purge_keys", lambda: keys() | theirs)
    for key in held:
        w._journal().journal.append_entry("", state={"forget": {"kh": F.key_hash(key)}})
    for n, text in enumerate(["topic: rope-8\nThe rope number 8 is red.", "topic: rope-9\nThe rope number 9 is red.", OLD]):
        w.remember(text, key=held[n])
    new, hub = w.remember(NEW, key="agent-d"), w._journal()
    with monkeypatch.context() as patch:  # it dies before it waits; another one opens the wiki in the same second
        patch.setattr(F, "time", SimpleNamespace(**{**vars(time), "sleep": lambda s: None}))
        F.Filer._pass(SimpleNamespace(hub=hub), [e for e in hub.open_entries() if e.id != new.id])
    w._filer_stopped = False
    w._start_filer()
    wait_for(lambda: new.state == "filed")
    held.clear()
    w.drain(30)
    assert arcs(bundle) == [("new", "old")] and w.check() == []
    w.close()


def test_a_text_filed_late_does_not_go_over_a_later_one_that_was_merged_into_the_note_of_its_key(bundle: Path) -> None:
    w = crow(bundle, "old port")
    for n in range(3):
        w.remember(f"topic: rope-{n}\nThe rope number {n} is blue.")
    w.remember("topic: port-1\nService alpha is healthy.", key="agent-a")
    w.drain(30)
    w.remember(OLD, key="agent-a")
    wait_for(lambda: w._journal().errors)
    w.classifier.same = "About port-1"
    w.remember(NEW, key="agent-b").wait(30)
    w.classifier.same = ""
    [merged] = [p for p in notes(bundle) if "new port" in p.read_text("utf-8")]
    assert "alpha" in merged.read_text("utf-8")
    w.llm.fail_on.clear()
    drained(w)
    assert "9090" in OKFDocument.read(merged).body and "8080" not in OKFDocument.read(merged).body
    assert arcs(bundle) == [("new", "old")] and w.check() == []
    w.close()


def test_a_note_marks_a_text_filed_late_by_any_of_its_later_documents_and_by_no_earlier_one(bundle: Path) -> None:
    w = crow(bundle, "old port")
    for n in range(3):
        w.remember(f"topic: rope-{n}\nThe rope number {n} is blue.")
    w.remember("topic: port-2\nThe first port of service ZK-4471 was 7070.")
    w.drain(30)
    w.remember(OLD, key="agent-a")
    wait_for(lambda: w._journal().errors)
    w.classifier.same = "About port-2"
    w.remember(NEW, key="agent-b").wait(30)
    w.remember("topic: port-2\nIts keeper is Ada.").wait(30)
    w.classifier.same = ""
    asked = len(w.classifier.calls)
    w.llm.fail_on.clear()
    drained(w)
    assert arcs(bundle) == [("new", "new"), ("new", "old")] and w.check() == []  # the first is of the two values in one note
    [state] = [s for _, s, questions in w.classifier.calls[asked:] if any(key.startswith("u") for key in questions)]
    assert "9090" in state and "Ada" in state and "7070" not in state
    w.close()


@pytest.mark.parametrize("seed", range(8))
def test_texts_refused_at_random_end_as_if_none_was(tmp_path: Path, seed: int) -> None:
    rnd = random.Random(seed)
    story = [(f"k:{rnd.randrange(6)}" if rnd.random() < 0.7 else "", f"topic: t{rnd.randrange(3)}-{n}\nfact {n:02}.") for n in range(18)]
    refused = rnd.sample(story, 5)
    forgotten = {n: f"k:{rnd.randrange(6)}" for n in rnd.sample(range(6, 18), 3)}  # the key forgotten after each of these texts
    ends = []
    for case in ("refused", "none"):
        bundle = tmp_path / case
        w, llm = refusing(bundle, *([t.split("\n")[1] for _, t in refused] if case == "refused" else []))
        rnd = random.Random(seed)
        for n, (key, text) in enumerate(story):
            w.remember(text, key=key or None)
            if n in forgotten:
                w.purge(Origin("remember", "", forgotten[n]).key)
            if rnd.random() < 0.3:
                time.sleep(rnd.random() / 10)
            if case == "refused" and llm.fail_on and rnd.random() < 0.15:
                del llm.fail_on[rnd.choice(list(llm.fail_on))]
            if rnd.random() < 0.08:
                left = dict(llm.fail_on)
                w.close()
                w, llm = refusing(bundle, *left)
        llm.fail_on.clear()
        for _ in range(20):
            with contextlib.suppress(FilerError):  # an attempt that was on its way
                w.drain(30)
                break
        assert not w._journal().open_entries() and w.check() == []
        keys = w.store.origin_keys("")
        in_force = {k: w.store.read_raw(w.origin(k).raw)[1] for k in keys}
        ends.append((in_force, sorted(OKFDocument.read(p).body for p in raws(bundle))))
        w.close()
    assert ends[0] == ends[1]
