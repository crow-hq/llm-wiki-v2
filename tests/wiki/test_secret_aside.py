# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""With `secret_check`, a memory that seems to hold a secret, filed with the client's models: the question goes with the folder's, in
the same request. A yes sets the memory aside: no note, no search, and nothing that says so repeats its text, its title or its key;
`forget` takes it off the disk; one reply files a false alarm. In "hybrid", or by default, nothing is asked."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import asyncio
import dataclasses
import json
import logging
import random
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

from mcp import Client

from llmw2 import Wiki, WikiConfig
from llmw2 import filer as F
from llmw2.errors import SecretFound, StepError, WikiError
from llmw2.memory import ClientFiling, Memory, with_client
from llmw2.models.relay import Relay, RelayClassifier
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_memory import client_wiki
from tests.wiki.test_memory_client_journal import FIRST, SECOND, file, respond, session, untitled
from tests.wiki.test_remember import notes

SECRET = "plover-93-quartz"  # invented
TEXT = f"The guest network of the depot opens with {SECRET}."
SAID = {"text": TEXT, "key": f"net {SECRET}", "title": f"Depot network {SECRET}"}


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(F, "IDLE_POLL", 0.01)


def opened(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> Wiki:
    return client_wiki(bundle, llm, classifier, secret_check=True)


@pytest.fixture
def memory(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> Iterator[Memory]:
    """A memory with one note in a folder: a wiki with none asks for no folder."""
    w = opened(bundle, llm, classifier)
    m = Memory(lambda: w)
    session(m, ("remember", {"text": FIRST}))
    file(m)
    yield m
    m.close()
    w.close()


def questions(request: dict[str, Any]) -> dict[str, Any]:
    if request["kind"] != "decide":
        return {}
    return json.loads(request["prompt"].split("<questions>\n", 1)[1].split("\n</questions>", 1)[0])


def careful(request: dict[str, Any]) -> str:
    """A client that sees the secret, and repeats it in whatever it writes."""
    asked = questions(request)
    if "s" in asked:
        folder = next(iter(asked["q"]["criteria"]))
        return json.dumps({"answers": {"q": {folder: 1.0}, "s": 0.95 if SECRET in request["prompt"] else 0.0}})
    if SECRET in request["prompt"] and request["step"] == "librarian/summarize":
        return json.dumps({"title": f"Depot {SECRET}", "summary": f"It opens with {SECRET}.", "tags": [], "body": TEXT})
    return respond(request)


def about_secrets(asked: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in asked if "s" in questions(r)]


def holding(root: Path, secret: str = SECRET) -> set[str]:
    """The files under `root`, by their suffix or their path, that hold the secret or have it in their name."""
    out = set()
    for p in root.rglob("*"):
        if secret in p.name or (p.is_file() and secret.encode() in p.read_bytes()):
            out.add("journal" if p.suffix == ".wal" else str(p.relative_to(root)))
    return out


def aside(memory: Memory) -> tuple[str, Any]:
    """The memory with the secret, searched, then filed by a client that sees it: its id, and what the filing job ended with."""
    kept, found = session(memory, ("remember", SAID), ("search", {"query": "guest network depot"}))
    assert "pending:" in str(found.structured_content)
    done, _ = file(memory, careful)
    assert not done.is_error, done.content
    return kept.structured_content["id"], done


def test_a_memory_with_a_secret_is_set_aside_and_nothing_that_says_so_repeats_it(memory: Memory, bundle: Path) -> None:
    before = notes(bundle)
    ident, done = aside(memory)

    st, note, found, by_key = session(
        memory, ("status", {}), ("read_note", {"path": f"pending:{ident}"}), ("search", {"query": "guest network depot"}),
        ("search", {"query": f"net {SECRET}"}),
    )
    assert (done.structured_content["status"], done.structured_content["queue"], done.structured_content["failed"]) == ("done", 0, 1)
    assert notes(bundle) == before
    for said in (done, st, note):
        assert f"pending:{ident}" in str(said.content) and "seems to hold a secret" in str(said.content)
        assert SECRET not in str(said) and "guest network" not in str(said) and "3 failed attempts" not in str(said)
    assert SECRET not in str(by_key) and "pending:" not in str(found.structured_content) and "1 memories set aside" in str(found.content)


def test_the_text_stays_in_the_journal_alone_and_forget_takes_it_off_the_disk(memory: Memory, bundle: Path) -> None:
    ident, _ = aside(memory)
    assert holding(bundle) == {"journal"}

    (gone,) = session(memory, ("forget", {"id": ident, "confirm": True}))

    assert not gone.is_error and SECRET not in str(gone)
    end = time.monotonic() + 15
    while holding(bundle) and time.monotonic() < end:  # the journal may be emptied just after the answer, which says so in `pending`
        time.sleep(0.05)
    assert holding(bundle) == set()
    assert session(memory, ("status", {}))[0].structured_content["failed"] == 0


@pytest.mark.parametrize("restarted", [False, True])
def test_a_false_alarm_is_filed_with_one_reply_and_not_asked_about_again(
    memory: Memory, bundle: Path, llm: FakeLLM, classifier: FakeClassifier, restarted: bool
) -> None:
    ident, _ = aside(memory)
    if restarted:
        memory.wiki().close()
        w = opened(bundle, llm, classifier)
        memory.wiki = lambda: w
    before = len(notes(bundle))
    (unsure,) = session(memory, ("reply", {"job": memory.job, "replies": {f"pending:{ident}": "no"}}))
    assert unsure.structured_content["failed"] == 1  # nothing but the word files it

    (first,) = session(memory, ("reply", {"job": memory.job, "replies": {f"pending:{ident}": "file"}}))
    done, asked = file(memory, careful)

    assert first.structured_content["status"] == "needs replies" and about_secrets(first.structured_content["requests"] + asked) == []
    assert (done.structured_content["queue"], done.structured_content["failed"]) == (0, 0)
    assert len(notes(bundle)) >= before and any(SECRET in p.read_text(encoding="utf-8") for p in notes(bundle))
    (twice,) = session(memory, ("reply", {"job": memory.job, "replies": {f"pending:{ident}": "file"}}))
    assert twice.is_error and SECRET not in str(twice)


def test_a_false_alarm_with_a_later_version_of_its_key_is_not_filed_over_it(memory: Memory, bundle: Path) -> None:
    ident, _ = aside(memory)
    session(memory, ("remember", {"text": "The guest network of the depot is off.", "key": SAID["key"]}))
    (late,) = session(memory, ("reply", {"job": memory.job, "replies": {f"pending:{ident}": "file"}}))
    assert late.is_error and "a later memory" in str(late.content) and SECRET not in str(late.content)
    assert memory.wiki().status()["failed"] == 1

    file(memory, careful)  # the later one, filed, leaves the journal when its segment is reused; the one set aside is copied
    hub = memory.wiki()._journal()
    number = hub.pos[0]
    hub.journal.seal()
    assert F.reuse(hub, number)
    after = F.Hub(bundle)  # a process started since
    after.refresh()
    assert list(after.entries) == [ident] and after.entries[ident].secret and after.entries[ident].late
    (late,) = session(memory, ("reply", {"job": memory.job, "replies": {f"pending:{ident}": "file"}}))
    assert late.is_error and "a later memory" in str(late.content)


def test_the_same_text_said_again_is_set_aside_again_also_when_its_key_has_a_note(memory: Memory, bundle: Path) -> None:
    said = {"text": TEXT, "key": "net"}
    session(memory, ("remember", said))
    file(memory, careful)
    session(memory, ("remember", {"text": "The guest network of the depot is off.", "key": "net"}))
    file(memory, careful)
    (again,) = session(memory, ("remember", said))  # a retry: as a version of that note, no folder would be asked for
    done, asked = file(memory, careful)
    assert (done.structured_content["queue"], done.structured_content["failed"]) == (0, 2) and asked == []
    assert holding(bundle) == {"journal"}

    session(memory, ("reply", {"job": memory.job, "replies": {f"pending:{again.structured_content['id']}": "file"}}))
    done, _ = file(memory, careful)
    assert done.structured_content["failed"] == 1 and any(SECRET in p.read_text(encoding="utf-8") for p in notes(bundle))


@pytest.mark.parametrize("seed", range(8))
def test_no_text_is_filed_without_a_no_to_its_own_question(memory: Memory, bundle: Path, seed: int) -> None:
    """Two to six memories in the queue: good, with a secret, one set aside said again, one the user said to file. The client replies in any
    order, now and then with something else."""
    rng = random.Random(seed)
    kinds = rng.choices(["good", "secret", "again", "allowed"], k=rng.randint(2, 6))
    good, held = "The courier kilo{} calls on Tuesdays.", f"The safe kilo{{0}} opens with {SECRET}-{{0}}."
    texts = [(good if k == "good" else held).format(i) for i, k in enumerate(kinds)]
    judged: set[str] = set()  # the texts whose own question had a no
    asked: list[dict[str, Any]] = []

    def judge(r: dict[str, Any]) -> str:
        if rng.random() < 0.1:
            return "not json"
        if "s" in questions(r) and SECRET not in r["prompt"]:
            judged.update(t for t in texts if t in r["prompt"])
        return careful(r)

    before = [t for t, k in zip(texts, kinds, strict=True) if k in ("again", "allowed")]
    receipts = session(memory, *(("remember", {"text": t}) for t in before))
    ids = {t: r.structured_content["id"] for t, r in zip(before, receipts, strict=True)}
    if before:
        file(memory, careful)
    queue = [t for t, k in zip(texts, kinds, strict=True) if k != "allowed"]
    session(memory, *(("remember", {"text": t, "key": f"queued {texts.index(t)}"}) for t in rng.sample(queue, len(queue))))
    replies = {f"pending:{ids[t]}": "file" for t, k in zip(texts, kinds, strict=True) if k == "allowed"}

    async def go() -> None:
        waiting: dict[str, dict[str, Any]] = {}
        said = dict(replies)
        async with Client(memory.server) as s:
            for _ in range(400):
                out = await s.call_tool("reply", {"job": memory.job, "replies": said})
                if out.is_error:  # the run ended, and its requests with it
                    waiting, said = {}, {}
                    continue
                if out.structured_content["status"] == "done":
                    return
                asked.extend(new := out.structured_content.get("requests", []))
                waiting |= {r["id"]: r for r in new}
                now = rng.sample(sorted(waiting), rng.randint(min(1, len(waiting)), len(waiting)))
                said = {rid: judge(waiting.pop(rid)) for rid in now}

    asyncio.run(go())

    assert memory.wiki().status()["queue"] == 0
    for text, kind in zip(texts, kinds, strict=True):
        filed = any(text in p.read_text(encoding="utf-8") for p in (bundle / "raw").rglob("*.md"))
        assert not filed or kind == "allowed" or text in judged, (kinds, text)
        assert kind != "again" or not any(text in r["prompt"] for r in asked), (kinds, text)


def test_one_filed_at_the_users_word_has_all_its_attempts_again(memory: Memory) -> None:
    (kept,) = session(memory, ("remember", SAID))
    while file(memory, untitled)[0].is_error:
        pass
    session(memory, ("reply", {"job": memory.job, "replies": {f"pending:{kept.structured_content['id']}": "file"}}))
    assert all(file(memory, untitled)[0].is_error for _ in range(3)) and memory.wiki().status()["failed"] == 0


def test_one_word_refused_does_not_hide_the_one_taken(memory: Memory) -> None:
    ident, _ = aside(memory)
    (out,) = session(memory, ("reply", {"job": memory.job, "replies": {f"pending:{ident}": "file", "pending:0000": "file"}}))
    assert out.is_error and "0000" in out.content[0].text and "call reply again" in out.content[0].text
    done, _ = file(memory, careful)
    assert (done.structured_content["queue"], done.structured_content["failed"]) == (0, 0)


def test_the_text_before_said_again_stands_over_the_one_set_aside(memory: Memory) -> None:
    before = {"text": "The guest network of the depot is off.", "key": SAID["key"]}
    session(memory, ("remember", before))
    file(memory, careful)
    (kept,) = session(memory, ("remember", SAID))  # its key has a note: no folder is asked for, and only a third failure sets it aside
    while file(memory, untitled)[0].is_error:
        pass
    (again,) = session(memory, ("remember", before))
    assert again.structured_content["state"] == "queued" and memory.wiki().status()["failed"] == 1
    file(memory, careful)
    (late,) = session(memory, ("reply", {"job": memory.job, "replies": {f"pending:{kept.structured_content['id']}": "file"}}))
    assert late.is_error and "a later memory" in str(late.content)


def test_what_came_from_outside_is_not_filed_by_a_reply(memory: Memory, bundle: Path) -> None:
    (kept,) = session(memory, ("remember", {**SAID, "external": True}))
    file(memory, careful)
    (said,) = session(memory, ("reply", {"job": memory.job, "replies": {f"pending:{kept.structured_content['id']}": "file"}}))
    assert said.is_error and "external" in str(said.content) and SECRET not in str(said)
    assert memory.wiki().status()["failed"] == 1 and holding(bundle) == {"journal"}


def test_a_file_that_fails_says_why(memory: Memory, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_: object) -> None:
        raise WikiError("the disk is full")

    ident, _ = aside(memory)
    monkeypatch.setattr(Wiki, "_file_anyway", full)
    (said,) = session(memory, ("reply", {"job": memory.job, "replies": {f"pending:{ident}": "file"}}))
    assert said.is_error and "the disk is full" in str(said.content)


def test_a_refused_file_does_not_lose_the_other_replies_of_its_call(memory: Memory) -> None:
    ident, _ = aside(memory)
    session(memory, ("forget", {"id": ident, "confirm": True}), ("remember", {"text": SECOND}))
    (asked,) = session(memory, ("reply", {"job": memory.job, "replies": {}}))
    (first,) = asked.structured_content["requests"]
    (late,) = session(memory, ("reply", {"job": memory.job, "replies": {f"pending:{ident}": "file", first["id"]: careful(first)}}))
    assert late.is_error and "nothing was changed" in str(late.content)
    done, more = file(memory, careful)
    assert first["id"] not in [r["id"] for r in more] and done.structured_content["queue"] == 0


def test_the_yes_of_the_user_is_kept_when_the_journal_is_compacted(memory: Memory, bundle: Path) -> None:
    ident, _ = aside(memory)
    other = F.Hub(bundle)  # another process, that read it set aside and not yet the yes
    other.refresh()
    assert other.entries[ident].secret
    wiki = memory.wiki()
    wiki._file_anyway(ident)
    hub = wiki._journal()
    copy = F.carry(hub, hub.entries[ident])
    record = next(r for r in hub.journal.read().records if (r.seg, r.seq) == (copy.seg, copy.seq))
    other._fold(dataclasses.replace(record, seg=record.seg + 1))  # the copy, once the segment with the yes was reused
    assert other.entries[ident].allowed and other.entries[ident].failed is None


def test_asked_once_with_the_folder_and_what_holds_none_is_filed(memory: Memory, bundle: Path) -> None:
    session(memory, ("remember", {"text": "The password of the depot is kept by Ada in the safe."}))
    done, asked = file(memory, careful)

    (one,) = about_secrets(asked)
    assert one["step"] == "route" and list(questions(one)) == ["q", "s"]
    assert (done.structured_content["queue"], done.structured_content["failed"]) == (0, 0)


def test_by_default_nothing_is_asked(bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch) -> None:
    w = client_wiki(bundle, llm, classifier)
    m = Memory(lambda: w)
    session(m, ("remember", {"text": FIRST}))
    file(m)
    session(m, ("remember", SAID))
    done, asked = file(m, careful)
    m.close()
    w.close()

    assert about_secrets(asked) == [] and (done.structured_content["queue"], done.structured_content["failed"]) == (0, 0)
    assert any(SECRET in p.read_text(encoding="utf-8") for p in notes(bundle))
    monkeypatch.setenv("OKF_SECRET_CHECK", "true")
    assert WikiConfig.from_env(bundle=bundle).secret_check is True


def test_the_wikis_own_classifier_in_hybrid_is_not_asked(bundle: Path, llm: FakeLLM) -> None:
    w = Wiki(WikiConfig(bundle=bundle, mode="classic", mcp=True, mcp_models="hybrid", classifier={"api_key": "k"}), llm=llm)
    filing = with_client(w, Relay(), ClientFiling)
    assert not isinstance(filing.classifier, RelayClassifier)  # the only one with the question
    filing.close()
    w.close()


def test_a_queue_written_by_2_1_1_is_asked_about_too(bundle_2_1_1: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    """Its one entry never filed ("The lamp is green.") is taken for a secret here, by a client that says yes."""
    lamp = "The lamp is green."
    w = opened(bundle_2_1_1, llm, classifier)
    m = Memory(lambda: w)

    def yes(request: dict[str, Any]) -> str:
        reply = json.loads(careful(request))
        if "s" in reply.get("answers", {}):
            reply["answers"]["s"] = 1.0
        return json.dumps(reply)

    before = notes(bundle_2_1_1)
    done, asked = file(m, yes)
    (e,) = w._journal().failed()

    assert len(about_secrets(asked)) == 1 and (done.structured_content["queue"], done.structured_content["failed"]) == (0, 1)
    assert e.secret and lamp in e.text and lamp not in str(done)
    assert notes(bundle_2_1_1) == before and holding(bundle_2_1_1, lamp) == {"journal"}
    session(m, ("forget", {"id": e.id, "confirm": True}))
    end = time.monotonic() + 15
    while holding(bundle_2_1_1, lamp) and time.monotonic() < end:
        time.sleep(0.05)
    assert holding(bundle_2_1_1, lamp) == set()
    m.close()
    w.close()


def test_an_answer_without_the_one_on_secrets_files_nothing_and_is_asked_again(memory: Memory, bundle: Path) -> None:
    def silent(request: dict[str, Any]) -> str:
        """A client that gives the folder, also when the writer is asked for it, and leaves the question on secrets out."""
        if request["step"] == "librarian/route":
            return json.dumps({"action": "descend", "subfolder": "finance"})
        reply = json.loads(careful(request))
        if "s" in reply.get("answers", {}):
            del reply["answers"]["s"]
            reply["why"] = TEXT
        return json.dumps(reply)

    session(memory, ("remember", SAID))
    failed, _ = file(memory, silent)
    (st,) = session(memory, ("status", {}))
    assert failed.is_error and SECRET not in str(failed) and SECRET not in str(st.structured_content["last_error"])
    assert (st.structured_content["queue"], st.structured_content["failed"]) == (1, 0) and holding(bundle) == {"journal"}

    done, _ = file(memory, careful)
    assert (done.structured_content["queue"], done.structured_content["failed"]) == (0, 1) and holding(bundle) == {"journal"}


@pytest.mark.parametrize("reply", [f"Sure: it opens with {SECRET}", json.dumps({"title": f"Depot {SECRET}"})])
def test_a_reply_that_cannot_be_read_is_not_quoted(memory: Memory, bundle: Path, caplog: pytest.LogCaptureFixture, reply: str) -> None:
    caplog.set_level(logging.DEBUG)
    session(memory, ("remember", SAID))
    failed, _ = file(memory, lambda r: reply if r["step"] == "librarian/summarize" else careful(r))
    st = memory.wiki().status()
    assert failed.is_error and st["queue"] == 1 and "could not be read" in st["last_error"]
    done, _ = file(memory, careful)
    assert done.structured_content["failed"] == 1 and holding(bundle) == {"journal"}
    assert SECRET not in str(failed) + str(st) + str(done) + str(memory.wiki().status())
    assert not [r for r in caplog.records if SECRET in r.getMessage()]


def quoting(request: dict[str, Any]) -> str:
    """A client that never answers the question with a number."""
    if request["step"] == "librarian/route":
        return json.dumps({"action": "descend", "subfolder": "finance"})
    reply = json.loads(careful(request))
    if "s" in reply.get("answers", {}):
        reply["answers"]["s"] = f"yes, it is {SECRET}"
    return json.dumps(reply)


@pytest.mark.parametrize("client", [quoting, untitled])
def test_one_given_up_with_the_question_unanswered_is_treated_as_a_secret(
    memory: Memory, bundle: Path, client: Callable[[dict[str, Any]], str]
) -> None:
    (kept,) = session(memory, ("remember", SAID))
    for _ in range(12):
        done, _ = file(memory, client)
        assert SECRET not in str(done) + str(session(memory, ("status", {})))  # from the third failure on, a warning names what waits
        if not done.is_error:
            break
    pending = f"pending:{kept.structured_content['id']}"
    st, note = session(memory, ("status", {}), ("read_note", {"path": pending}))
    assert (st.structured_content["queue"], st.structured_content["failed"]) == (0, 1) and holding(bundle) == {"journal"}
    for said in (done, st, note):
        assert pending in str(said.content) and SECRET not in str(said) and "guest network" not in str(said)
    session(memory, ("reply", {"job": memory.job, "replies": {pending: "file"}}))
    done, _ = file(memory, careful)
    assert (done.structured_content["queue"], done.structured_content["failed"]) == (0, 0)


def test_one_given_up_for_a_setting_before_the_question_says_which(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    w = client_wiki(bundle, llm, classifier, secret_check=True, max_top_folders=1)
    w.create_folder("/", "red", "Red things.", routable=False)
    m = Memory(lambda: w)
    (kept,) = session(m, ("remember", SAID))
    for _ in range(12):
        if not file(m, careful)[0].is_error:
            break
    pending = f"pending:{kept.structured_content['id']}"
    for said in session(m, ("status", {}), ("read_note", {"path": pending})):
        assert pending in str(said.content) and "set overflow_folder" in str(said.content)
        assert SECRET not in str(said) and "guest network" not in str(said)
    m.close()
    w.close()


def test_status_gives_the_job_only_for_one_set_aside_for_a_secret(
    memory: Memory, bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    aside(memory)
    assert session(memory, ("status", {}))[0].structured_content["job"] == memory.job
    w = client_wiki(bundle.with_name("plain"), llm, classifier)
    m = Memory(lambda: w)
    session(m, ("remember", {"text": SECOND}))
    for _ in range(12):
        if not file(m, untitled)[0].is_error:
            break
    (st,) = session(m, ("status", {}))
    assert st.structured_content["failed"] == 1 and "job" not in st.structured_content
    m.close()
    w.close()


@pytest.mark.parametrize(("s", "error"), [(0, StepError), (1, SecretFound)])
def test_a_reply_with_every_folder_at_zero_chooses_none(s: float, error: type[Exception], monkeypatch: pytest.MonkeyPatch) -> None:
    relay = Relay()
    monkeypatch.setattr(relay, "call", lambda *_: json.dumps({"answers": {"q": {"/a": 0, "/b": 0}, "s": s}}))
    asked = RelayClassifier(relay, UsageTracker())
    asked.looks = True
    with pytest.raises(error):
        asked.ask("x", {"q": {"type": "choice", "instructions": "", "criteria": {"/a": "", "/b": ""}}}, op="route")
