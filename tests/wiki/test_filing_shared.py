# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The shared filing job of a server (`Memory.file`): over HTTP, concurrent clients never receive the same request twice,
a silent or lost session releases its requests after `TAKEN`, and a single client sees the same requests as before; over
an in-memory client (as over stdio), lost requests return at once; when another process holds the lease, it is reported
within a second without leaving the run, relay or filing wiki alive."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

pytest.importorskip("mcp")

from mcp import Client

import llmw2.filer as F
import llmw2.models.relay as relay_mod
from llmw2 import Wiki
from llmw2.bundle import journal as J
from llmw2.bundle.filelock import FileLock
from llmw2.memory import Memory, Run
from llmw2.models.relay import Relay
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_memory import ACCEPT, INITIALIZE, client, client_wiki, played
from tests.wiki.test_memory_client_journal import FIRST, SECOND, done_ids, file, respond, session
from tests.wiki.test_remember_queue import open_entries

ENTRIES = [f"Supplier item-{i} delivers on day {i + 1} with code CODE-{i}." for i in range(6)]
HEADERS = {**ACCEPT, "MCP-Protocol-Version": "2025-06-18"}


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(F, "IDLE_POLL", 0.01)


@pytest.fixture
def wiki(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> Iterator[Wiki]:
    w = client_wiki(bundle, llm, classifier)
    yield w
    w.close()


@pytest.fixture
def memory(wiki: Wiki) -> Iterator[Memory]:
    m = Memory(lambda: wiki)
    yield m
    m.close()


async def http_call(http: httpx.AsyncClient, tool: str, arguments: dict[str, Any], ident: int = 2) -> dict[str, Any]:
    payload = {"jsonrpc": "2.0", "id": ident, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    response = await http.post("/mcp", json=payload, headers=HEADERS)
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result.get("isError"), result
    return dict(result["structuredContent"])


async def http_played(
    http: httpx.AsyncClient, body: dict[str, Any], answer: Callable[[dict[str, Any]], str] = respond
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []
    ident = 10
    while body["status"] != "done":
        reqs = body.get("requests", [])
        seen += reqs
        ident += 1
        body = await http_call(http, "reply", {"job": body["job"], "replies": {r["id"]: answer(r) for r in reqs}}, ident)
    return body, seen


def http_client(memory: Memory) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=memory), base_url="http://localhost")


@pytest.mark.parametrize("clients", [2, 4])
def test_concurrent_http_clients_never_receive_the_same_request_twice(memory: Memory, bundle: Path, clients: int) -> None:
    # ARRANGE: six queued memories
    session(memory, *(("remember", {"text": text}) for text in ENTRIES))

    async def worker() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        async with http_client(memory) as http:
            await http.post("/mcp", json=INITIALIZE, headers=ACCEPT)
            return await http_played(http, await http_call(http, "reply", {"job": memory.job, "replies": {}}))

    async def go() -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
        async with memory.lifespan(None):
            return list(await asyncio.gather(*(worker() for _ in range(clients))))

    # ACT
    results = asyncio.run(go())

    # ASSERT: every request delivered once, queue empty, one D record per entry
    delivered = [r["id"] for _, seen in results for r in seen]
    bodies = [body for body, _ in results]
    assert delivered and len(delivered) == len(set(delivered))
    # one that got no request was told that another session files; one that came between two requests took part in the work
    assert all(seen or (b.get("filer") == "other" and b.get("message")) or b["queue"] == 0 for b, seen in results)
    assert any(b["status"] == "done" and "filer" not in b and b["queue"] == 0 for b in bodies)
    assert open_entries(bundle) == []
    assert len(done_ids(bundle)) == len(ENTRIES) and set(done_ids(bundle).values()) == {1}


def test_another_http_client_finishes_the_queue_after_taken_when_the_first_goes_silent(
    memory: Memory, bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ARRANGE
    monkeypatch.setattr(relay_mod, "TAKEN", 0.2)
    session(memory, ("remember", {"text": FIRST}), ("remember", {"text": SECOND}))

    async def go() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
        async with memory.lifespan(None), http_client(memory) as first, http_client(memory) as second:
            taken = await http_call(first, "reply", {"job": memory.job, "replies": {}})
            early = await http_call(second, "reply", {"job": memory.job, "replies": {}})
            await asyncio.sleep(0.25)
            started = await http_call(second, "reply", {"job": memory.job, "replies": {}})
            done, seen = await http_played(second, started)
            return taken, early, done, seen

    # ACT
    taken, early, done, seen = asyncio.run(go())

    # ASSERT
    assert taken["requests"]
    assert early["status"] == "done" and early["filer"] == "other" and "0.2" in early["message"]
    assert seen and done["status"] == "done" and done["queue"] == 0
    assert open_entries(bundle) == [] and len(done_ids(bundle)) == 2 and set(done_ids(bundle).values()) == {1}


def test_a_single_http_client_that_lost_its_requests_gets_them_back_after_taken(
    memory: Memory, bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ARRANGE
    monkeypatch.setattr(relay_mod, "TAKEN", 0.2)
    session(memory, ("remember", {"text": FIRST}))

    async def go() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        async with memory.lifespan(None), http_client(memory) as http:
            first = await http_call(http, "reply", {"job": memory.job, "replies": {}})
            too_soon = await http_call(http, "reply", {"job": memory.job, "replies": {}})
            await asyncio.sleep(0.25)
            again = await http_call(http, "reply", {"job": memory.job, "replies": {}})
            done, _ = await http_played(http, again)
            return first, too_soon, again, done

    # ACT
    first, too_soon, again, done = asyncio.run(go())

    # ASSERT
    assert too_soon["status"] == "done" and too_soon["filer"] == "other"
    assert again["requests"] == first["requests"]
    assert done["status"] == "done" and done["queue"] == 0
    assert open_entries(bundle) == [] and len(done_ids(bundle)) == 1 and set(done_ids(bundle).values()) == {1}


def test_a_single_client_replying_sees_the_same_requests_as_before(memory: Memory, bundle: Path) -> None:
    # ARRANGE
    session(memory, ("remember", {"text": "Revenue is booked on delivery."}))

    # ACT
    done, asked = file(memory, client)

    # ASSERT
    assert (done.structured_content["status"], done.structured_content["queue"], done.structured_content["failed"]) == ("done", 0, 0)
    assert [r["step"] for r in asked] == ["librarian/summarize", "librarian/name_folder"]
    assert [r["id"] for r in asked] == ["f1.r1", "f1.r2"]
    assert open_entries(bundle) == [] and len(done_ids(bundle)) == 1 and set(done_ids(bundle).values()) == {1}


def test_an_in_memory_client_gets_lost_requests_back_at_once(memory: Memory, bundle: Path) -> None:
    # ARRANGE: without HTTP (as over stdio), the one client does not wait for TAKEN
    session(memory, ("remember", {"text": FIRST}))

    async def go() -> tuple[Any, Any, Any]:
        async with Client(memory.server) as s:
            first = await s.call_tool("reply", {"job": memory.job, "replies": {}})
            again = await s.call_tool("reply", {"job": memory.job, "replies": {}})
            done, _ = await played(s, again, respond)
            return first, again, done

    # ACT
    first, again, done = asyncio.run(go())

    # ASSERT
    assert again.structured_content["requests"] == first.structured_content["requests"]
    assert done.structured_content["status"] == "done" and done.structured_content["queue"] == 0
    assert open_entries(bundle) == [] and len(done_ids(bundle)) == 1 and set(done_ids(bundle).values()) == {1}


def test_an_http_client_that_replied_waits_for_new_requests_and_never_takes_anothers(memory: Memory) -> None:
    # ARRANGE: r1 held by session A; session B answers r2 over HTTP while r1 stays unanswered, and r3 arrives shortly after
    relay = Relay()
    r2_ready = threading.Event()

    def work() -> dict[str, Any]:
        t = threading.Thread(target=lambda: relay.call("write", "held", "", ""))
        t.start()
        r2_ready.wait(5.0)
        relay.call("write", "mine", "", "")
        time.sleep(0.15)
        relay.call("write", "next", "", "")
        t.join(5.0)
        return {"queue": 0, "failed": 0, "warnings": []}

    relay.run(work)
    memory._run = Run(relay)

    async def go() -> tuple[dict[str, Any], dict[str, Any]]:
        async with memory.lifespan(None), http_client(memory) as http:
            (r1,) = relay.next(5.0)
            r2_ready.set()
            (r2,) = relay.next(5.0, wait=True)
            after = await http_call(http, "reply", {"job": memory.job, "replies": {r2.id: "ok"}})
            idle = await http_call(http, "reply", {"job": memory.job, "replies": {}})
            relay.answer({r1.id: "ok", after["requests"][0]["id"]: "ok"})
            return after, idle

    try:
        # ACT
        after, idle = asyncio.run(go())
    finally:
        relay.stop()
        relay.join(5.0)

    # ASSERT
    assert after["status"] == "needs replies" and [r["step"] for r in after["requests"]] == ["next"]
    assert idle["status"] == "done" and idle["filer"] == "other"


def test_another_process_holding_the_lease_returns_filer_other_within_one_second(memory: Memory, bundle: Path) -> None:
    # ARRANGE: one queued entry and a real FileLock held on the journal's lease
    session(memory, ("remember", {"text": FIRST}))
    held, release = threading.Event(), threading.Event()

    def holder() -> None:
        lease = FileLock(bundle / J.JOURNAL_DIR / "filer.lock")
        lease.acquire()
        held.set()
        release.wait(30)
        lease.release()

    th = threading.Thread(target=holder)
    th.start()
    assert held.wait(10)
    before = {t for t in threading.enumerate() if t.name in ("llmw2-relay", "llmw2-filer")}
    try:
        # ACT
        start = time.monotonic()
        (result,) = session(memory, ("reply", {"job": memory.job, "replies": {}}))
        took = time.monotonic() - start

        # ASSERT: reported within 1 s, with message, and no live run, relay or filer left behind
        body = result.structured_content
        assert not result.is_error and took < 1.0
        assert body["status"] == "done" and body["filer"] == "other" and body["queue"] == 1
        assert "Another process" in body["message"]
        assert memory._run is None
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and {t for t in threading.enumerate() if t.name in ("llmw2-relay", "llmw2-filer")} - before:
            time.sleep(0.01)
        assert not {t for t in threading.enumerate() if t.name in ("llmw2-relay", "llmw2-filer")} - before
    finally:
        release.set()
        th.join(30)

    # Once the lease is free, the next reply starts a run and files the entry
    done, _ = file(memory)
    assert done.structured_content["status"] == "done" and done.structured_content["queue"] == 0
    assert open_entries(bundle) == [] and len(done_ids(bundle)) == 1 and set(done_ids(bundle).values()) == {1}


def test_at_most_files_only_that_many_without_prefetching_the_next(memory: Memory, bundle: Path) -> None:
    # ARRANGE: five queued entries, concurrency > 1 so prefetch and rehearse are active for entries within the limit
    assert memory.live().cfg.concurrency > 1
    session(memory, *(("remember", {"text": text}) for text in ENTRIES[:5]))

    async def first_two() -> tuple[Any, list[dict[str, Any]]]:
        async with Client(memory.server) as s:
            started = await s.call_tool("reply", {"job": memory.job, "replies": {}, "at_most": 2})
            return await played(s, started, respond)

    # ACT
    partial, asked = asyncio.run(first_two())

    # ASSERT: two filed, three left, no request for the third or later, lease is free
    body = partial.structured_content
    assert not partial.is_error and body["status"] == "done" and body["queue"] == 3 and body["failed"] == 0
    assert "3" in body["message"] and "reply" in body["message"]
    assert asked and all(tag not in r["prompt"] for r in asked for tag in ("CODE-2", "CODE-3", "CODE-4"))
    assert len(done_ids(bundle)) == 2 and set(done_ids(bundle).values()) == {1} and len(open_entries(bundle)) == 3
    assert memory._run is None
    lease = FileLock(bundle / J.JOURNAL_DIR / "filer.lock")
    assert lease.try_acquire()
    lease.release()

    # An unbounded reply files the remaining three
    done, rest = file(memory)
    assert done.structured_content["status"] == "done" and done.structured_content["queue"] == 0
    assert "message" not in done.structured_content and rest
    assert open_entries(bundle) == [] and len(done_ids(bundle)) == 5 and set(done_ids(bundle).values()) == {1}


def test_at_most_larger_than_queue_behaves_like_unbounded(memory: Memory, bundle: Path) -> None:
    # ARRANGE
    session(memory, ("remember", {"text": FIRST}), ("remember", {"text": SECOND}))

    async def go() -> tuple[Any, list[dict[str, Any]]]:
        async with Client(memory.server) as s:
            started = await s.call_tool("reply", {"job": memory.job, "replies": {}, "at_most": 10})
            return await played(s, started, respond)

    # ACT
    done, asked = asyncio.run(go())

    # ASSERT
    body = done.structured_content
    assert not done.is_error and body["status"] == "done" and body["queue"] == 0 and body["failed"] == 0
    assert "message" not in body and asked
    assert open_entries(bundle) == [] and len(done_ids(bundle)) == 2 and set(done_ids(bundle).values()) == {1}
