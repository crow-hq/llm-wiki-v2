# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The wiki as an MCP memory: its tools, called in-process, and /mcp on the server, on and off, behind the server's guard."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import asyncio
import importlib.metadata
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

from fastapi.testclient import TestClient
from mcp import Client

from llmw2 import Wiki, WikiConfig, __version__
from llmw2.agents.researcher import NO_ANSWER
from llmw2.bundle import txn
from llmw2.errors import ConfigError
from llmw2.memory import KEEP, NO_LIFESPAN, OFF, Memory
from llmw2.models.relay import Relay
from llmw2.server import create_app
from llmw2.settings import Settings
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_managed_roots import Built
from tests.wiki.test_server import NOTE, script_ingest
from tests.wiki.test_server_settings import LOCAL

ACCEPT = {"Accept": "application/json, text/event-stream"}
INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
}
TOOLS = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}


def call(wiki: Wiki, tool: str, arguments: dict[str, Any]) -> Any:
    """One tool call through the SDK's own client, connected in-process to the memory over `wiki`, turned on."""
    wiki.cfg.mcp = True

    async def go() -> Any:
        async with Client(Memory(lambda: wiki).server) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(go())


def text(result: Any) -> str:
    return "".join(getattr(block, "text", "") for block in result.content)


def test_the_memory_offers_recall_remember_and_read_note_with_the_readers_marked(crow_wiki: Wiki) -> None:
    # ACT
    async def go() -> Any:
        async with Client(Memory(lambda: crow_wiki).server) as client:
            return client.instructions, (await client.list_tools()).tools

    instructions, tools = asyncio.run(go())

    # ASSERT
    read_only = {t.name: bool(t.annotations and t.annotations.read_only_hint) for t in tools}
    assert read_only == {
        "recall": True, "remember": False, "reply": False, "search": True, "read_note": True, "rebuild": False,
        "create_area": False, "propose_area": False, "proposals": True, "confirm_area": False,
        "folders": True, "move_note": False, "describe_folder": False, "rename_area": False, "merge_areas": False,
        "delete_note": False, "status": True, "forget": False,
    }
    assert "recall" in instructions and "Never store secrets" in instructions
    assert "remember_file" not in read_only and "remember_file" not in instructions  # over HTTP: no file of the server


def test_the_instructions_say_to_use_the_memory_on_plain_words_in_any_language(crow_wiki: Wiki) -> None:
    # ACT
    async def go() -> Any:
        async with Client(Memory(lambda: crow_wiki, local_files=True).server) as client:
            return client.instructions, [t.name for t in (await client.list_tools()).tools]

    instructions, names = asyncio.run(go())

    # ASSERT
    assert "in any language" in instructions and "never names these tools" in instructions
    assert "ricorda che" in instructions and "remember that" in instructions
    assert {"remember_file", "sync_folder"} <= set(names) and "remember_file" in instructions


def test_every_tool_says_what_it_does_then_when_to_use_it_in_plain_paragraphs(crow_wiki: Wiki) -> None:
    # ACT
    async def go() -> Any:
        async with Client(Memory(lambda: crow_wiki, local_files=True).server) as client:
            return (await client.list_tools()).tools

    tools = asyncio.run(go())

    # ASSERT: a first line of what it does, then when to use it; no docstring indentation or line breaks reach the client
    for t in tools:
        described = t.description or ""
        what, *when = described.split("\n\n")
        assert when and "\n" not in described.replace("\n\n", ""), t.name
        assert what == what.strip() and "  " not in described, t.name


def test_a_client_moves_describes_renames_merges_and_deletes_and_the_destructive_ones_ask_first(classic_wiki: Wiki) -> None:
    # ARRANGE
    built = Built(classic_wiki)

    # ACT
    listed = call(classic_wiki, "folders", {})
    moved = call(classic_wiki, "move_note", {"path": "finance/tea.md", "folder": "/legal"})
    described = call(classic_wiki, "describe_folder", {"folder": "/ops", "description": "How we work."})
    renamed = call(classic_wiki, "rename_area", {"folder": "/legal", "name": "contracts"})
    unasked_merge = call(classic_wiki, "merge_areas", {"source": "/contracts", "target": "/ops"})
    merged = call(classic_wiki, "merge_areas", {"source": "/contracts", "target": "/ops", "confirm": True})
    unasked_delete = call(classic_wiki, "delete_note", {"path": "ops/tea.md"})
    deleted = call(classic_wiki, "delete_note", {"path": "ops/tea.md", "confirm": True})
    missing = call(classic_wiki, "move_note", {"path": "ops/none.md", "folder": "/ops"})

    # ASSERT
    assert {"folder": "/finance", "description": "Money in and out.", "notes": 2} in listed.structured_content["result"]
    assert moved.structured_content == {"note": "legal/tea.md"}
    assert described.structured_content == {"folder": "/ops", "description": "How we work."}
    assert renamed.structured_content["folder"] == "/contracts"
    assert unasked_merge.is_error and "confirm=true" in text(unasked_merge)
    assert merged.structured_content["folder"] == "/ops" and built.note("Terms").rel == "ops/terms.md"
    assert unasked_delete.is_error and "confirm=true" in text(unasked_delete)
    assert deleted.structured_content["notes"] == ["ops/tea.md"]
    assert "Tea" not in [n.title for n in classic_wiki.store.load().all_notes()]
    assert missing.is_error


def test_remember_file_and_sync_folder_file_documents_from_this_computer(
    classic_wiki: Wiki, llm: FakeLLM, tmp_path: Path
) -> None:
    # ARRANGE
    script_ingest(llm)
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "memo.md").write_text("Revenue is booked on delivery.", encoding="utf-8")
    classic_wiki.cfg.mcp = True
    memory = Memory(lambda: classic_wiki, local_files=True)

    async def go(tool: str, arguments: dict[str, Any]) -> Any:
        async with Client(memory.server) as client:
            return await client.call_tool(tool, arguments)

    # ACT
    filed = asyncio.run(go("remember_file", {"path": str(docs / "memo.md")}))
    nothing = asyncio.run(go("remember_file", {"path": str(docs / "none.pdf")}))
    synced = asyncio.run(go("sync_folder", {"folder": str(docs)}))

    # ASSERT
    assert not filed.is_error and filed.structured_content["note"] == NOTE
    assert nothing.is_error and "no file at" in text(nothing)
    assert not synced.is_error and synced.structured_content["errors"] == []


def test_sync_folder_external_marks_synced_sources_and_defaults_to_false(
    bundle: Path, llm: FakeLLM, tmp_path: Path
) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "memo.md").write_text("Revenue is booked on delivery.", encoding="utf-8")

    async def run_sync(wiki: Wiki, arguments: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
        wiki.cfg.mcp = True
        memory = Memory(lambda: wiki, local_files=True)
        async with Client(memory.server) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            result = await client.call_tool("sync_folder", arguments)
            return result, tools["sync_folder"].input_schema["properties"]

    own_wiki = Wiki(WikiConfig(bundle=bundle / "own", mode="classic"), llm=llm)
    ext_wiki = Wiki(WikiConfig(bundle=bundle / "ext", mode="classic"), llm=llm)
    script_ingest(llm)
    own_res, props = asyncio.run(run_sync(own_wiki, {"folder": str(docs)}))
    script_ingest(llm)
    ext_res, _ = asyncio.run(run_sync(ext_wiki, {"folder": str(docs), "external": True}))

    assert "external" in props and props["external"].get("description")
    assert not own_res.is_error and own_res.structured_content["created"] == 1
    assert not ext_res.is_error and ext_res.structured_content["created"] == 1
    own_note = own_wiki.read_note(NOTE)
    own_src = own_note.frontmatter["sources"][0]
    assert not own_note.external and "external" not in own_src
    assert "external" not in own_wiki.read_note(own_src["resource"]).frontmatter
    ext_note = ext_wiki.read_note(NOTE)
    ext_src = ext_note.frontmatter["sources"][0]
    assert ext_note.external is True and ext_src["external"] is True
    assert ext_wiki.read_note(ext_src["resource"]).frontmatter["external"] is True


def test_remember_says_which_file_to_close_when_an_interrupted_move_waits_for_it(
    classic_wiki: Wiki, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    script_ingest(llm)
    monkeypatch.setattr(txn, "blocked", lambda root: "/a/one.md is held by another program: close it there")

    kept = call(classic_wiki, "remember", {"text": "Revenue is booked on delivery.", "title": "Revenue recognition"})

    assert kept.structured_content["saved"] and kept.structured_content["message"].startswith("/a/one.md is held by another program")


def test_remember_keeps_the_text_files_it_as_a_note_and_read_note_reads_it_back(classic_wiki: Wiki, llm: FakeLLM) -> None:
    # ARRANGE
    script_ingest(llm)

    # ACT
    kept = call(classic_wiki, "remember", {"text": "Revenue is booked on delivery.", "title": "Revenue recognition"})
    classic_wiki.drain(30)
    read = call(classic_wiki, "read_note", {"path": NOTE})
    classic_wiki.close()

    # ASSERT
    body = kept.structured_content
    assert not kept.is_error and {k: body[k] for k in ("action", "note", "folder", "related")} == {
        "action": "queued", "note": "", "folder": "", "related": []
    }
    assert not read.is_error and text(read).startswith("Title: Revenue recognition")


def test_search_finds_the_note_with_no_model_call(classic_wiki: Wiki, llm: FakeLLM) -> None:
    script_ingest(llm)
    classic_wiki.ingest("Revenue is booked on delivery.", title="Revenue recognition")
    calls = len(llm.calls)

    found = call(classic_wiki, "search", {"query": "revenue booked", "k": 3})

    assert not found.is_error and [h["path"] for h in found.structured_content["result"]] == [NOTE]
    assert len(llm.calls) == calls


def test_recall_on_a_wiki_with_nothing_relevant_says_so_without_writing_an_answer(crow_wiki: Wiki, llm: FakeLLM) -> None:
    found = call(crow_wiki, "recall", {"question": "What did we decide about pricing?"})

    assert not found.is_error and found.structured_content == {"answer": NO_ANSWER, "notes": [], "titles": {}}
    assert llm.ops == []


@pytest.mark.parametrize(
    ("tool", "arguments", "said"),
    [
        ("recall", {"question": "  "}, "empty question"),
        ("read_note", {"path": "finance/missing.md"}, "no note at finance/missing.md"),
        ("read_note", {"path": "../outside.md"}, "outside"),
        ("remember", {"text": ""}, "nothing to remember"),
    ],
)
def test_a_tool_the_wiki_refuses_tells_the_client_why(crow_wiki: Wiki, tool: str, arguments: dict[str, Any], said: str) -> None:
    result = call(crow_wiki, tool, arguments)

    assert result.is_error and said in text(result)


def test_a_client_creates_proposes_and_settles_areas_and_the_limit_refuses(classic_wiki: Wiki) -> None:
    # ARRANGE
    built = Built(classic_wiki)
    classic_wiki.cfg.max_top_folders = 4

    # ACT
    created = call(classic_wiki, "create_area", {"name": "suppliers", "description": "Who we buy from."})
    full = call(classic_wiki, "create_area", {"name": "more", "description": "One too many."})
    proposed = call(classic_wiki, "propose_area", {"name": "partners", "description": "Who we work with.", "notes": ["finance/tea.md"]})
    other = call(classic_wiki, "propose_area", {"name": "vendors", "description": "Others.", "notes": ["legal/terms.md"]})
    listed = call(classic_wiki, "proposals", {})
    refused = call(classic_wiki, "confirm_area", {"id": proposed.structured_content["id"], "yes": True})
    no = call(classic_wiki, "confirm_area", {"id": other.structured_content["id"], "yes": False})
    classic_wiki.cfg.max_top_folders = 5
    yes = call(classic_wiki, "confirm_area", {"id": proposed.structured_content["id"], "yes": True})

    # ASSERT
    assert created.structured_content == {"folder": "/suppliers", "description": "Who we buy from."}
    assert full.is_error and "max_top_folders" in text(full)
    assert [p["label"] for p in listed.structured_content["result"]] == ["partners", "vendors"]
    assert refused.is_error and "max_top_folders" in text(refused)
    assert no.structured_content["status"] == "dismissed" and built.note("Terms").rel == "legal/terms.md"
    assert yes.structured_content["moved"] == ["partners/tea.md"] and built.note("Tea").rel == "partners/tea.md"
    assert call(classic_wiki, "proposals", {}).structured_content["result"] == []


def test_a_client_creates_a_subfolder_with_create_area_parent_and_refuses_bad_parents(classic_wiki: Wiki) -> None:
    # ARRANGE
    Built(classic_wiki)
    classic_wiki.cfg.max_depth = 2
    classic_wiki.cfg.max_top_folders = 4

    # ACT
    created = call(classic_wiki, "create_area", {"parent": "/finance", "name": "budgets", "description": "Annual budgets."})
    duplicate = call(classic_wiki, "create_area", {"parent": "/finance", "name": "budgets", "description": "Budgets again."})
    too_deep = call(classic_wiki, "create_area", {"parent": "/finance/budgets", "name": "q1", "description": "First quarter."})
    at_root = call(classic_wiki, "create_area", {"parent": "/", "name": "top", "description": "At root."})
    missing = call(classic_wiki, "create_area", {"parent": "/missing", "name": "sub", "description": "No parent."})
    blank_top = call(classic_wiki, "create_area", {"parent": "  ", "name": "suppliers", "description": "Who we buy from."})
    blank_full = call(classic_wiki, "create_area", {"parent": "", "name": "more", "description": "One too many."})

    # ASSERT
    assert not created.is_error and created.structured_content == {
        "folder": "/finance/budgets", "description": "Annual budgets."
    }
    assert classic_wiki.tree().find("/finance/budgets") is not None
    assert duplicate.is_error and "already exists" in text(duplicate)
    assert too_deep.is_error and "max_depth" in text(too_deep)
    assert at_root.is_error and "empty" in text(at_root)
    assert missing.is_error and "/missing" in text(missing)
    assert not blank_top.is_error and blank_top.structured_content == {
        "folder": "/suppliers", "description": "Who we buy from."
    }
    assert blank_full.is_error and "max_top_folders" in text(blank_full)


def test_status_warns_when_a_different_version_is_installed_on_disk(
    classic_wiki: Wiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ARRANGE
    asked: list[str] = []

    def fake_version(name: str) -> str:
        asked.append(name)
        return "9.9.9"

    monkeypatch.setattr(importlib.metadata, "version", fake_version)
    stale = call(classic_wiki, "status", {})

    monkeypatch.setattr(importlib.metadata, "version", lambda _name: __version__)
    same = call(classic_wiki, "status", {})

    def not_found(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", not_found)
    checkout = call(classic_wiki, "status", {})

    def broken(_name: str) -> str:
        raise OSError("unreadable metadata")

    monkeypatch.setattr(importlib.metadata, "version", broken)
    unreadable = call(classic_wiki, "status", {})

    # ASSERT
    expected = f"this server runs {__version__} but 9.9.9 is installed: restart it"
    assert asked == ["llmwiki2"]
    assert not stale.is_error and expected in stale.structured_content["warnings"]
    assert not same.is_error and not any("restart it" in w for w in same.structured_content["warnings"])
    assert not checkout.is_error and not any("restart it" in w for w in checkout.structured_content["warnings"])
    assert not unreadable.is_error and not any("restart it" in w for w in unreadable.structured_content["warnings"])


# -- /mcp on the server ----------------------------------------------------------------


def wiki_with_memory(bundle: Any, llm: FakeLLM, classifier: FakeClassifier, *, on: bool) -> Wiki:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", mcp=on), llm=llm, classifier=classifier)
    wiki.init()
    return wiki


def test_while_the_memory_is_off_a_client_connects_and_the_tools_work_from_the_call_after_start(
    bundle: Any, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    # ARRANGE: a client added before Start
    wiki = wiki_with_memory(bundle, llm, classifier, on=False)
    question = {"question": "What did we decide about pricing?"}

    async def go() -> tuple[Any, Any, Any]:
        async with Client(Memory(lambda: wiki).server) as session:
            off = await session.call_tool("recall", question)
            unread = await session.call_tool("read_note", {"path": NOTE})
            wiki.cfg.mcp = True  # Start, on the page
            return off, unread, await session.call_tool("recall", question)

    # ACT
    off, unread, on = asyncio.run(go())

    # ASSERT
    assert off.is_error and OFF in text(off) and unread.is_error and OFF in text(unread)
    assert not on.is_error and on.structured_content == {"answer": NO_ANSWER, "notes": [], "titles": {}}  # the same client: no reconnecting


@pytest.mark.parametrize("on", [True, False])
def test_mcp_speaks_the_protocol_whether_the_memory_is_on_or_off(bundle: Any, llm: FakeLLM, classifier: FakeClassifier, on: bool) -> None:
    # ARRANGE: one client per app, inside `with`: the lifespan starts the SDK's session manager, once
    with TestClient(create_app(wiki_with_memory(bundle, llm, classifier, on=on))) as client:
        # ACT
        started = client.post("/mcp", json=INITIALIZE, headers=ACCEPT)
        listed = client.post("/mcp", json=TOOLS, headers={**ACCEPT, "MCP-Protocol-Version": "2025-06-18"})

    # ASSERT
    assert (started.status_code, started.json()["result"]["serverInfo"]["name"]) == (200, "llm-wiki")
    assert [t["name"] for t in listed.json()["result"]["tools"]] == [
        "recall", "remember", "rebuild", "reply", "search", "read_note", "create_area", "propose_area", "proposals", "confirm_area",
        "folders", "move_note", "describe_folder", "rename_area", "merge_areas", "delete_note", "status", "forget",
    ]


def test_mcp_is_behind_the_servers_guard(bundle: Any, llm: FakeLLM, classifier: FakeClassifier) -> None:
    # ARRANGE
    wiki = wiki_with_memory(bundle, llm, classifier, on=True)

    # ACT
    with TestClient(create_app(wiki)) as client:
        cross_site = client.post("/mcp", json=TOOLS, headers={**ACCEPT, "Origin": "https://evil.example"})
    with TestClient(create_app(wiki, local_only=True), base_url="http://rebound.example") as client:
        rebound = client.post("/mcp", json=INITIALIZE, headers=ACCEPT)

    # ASSERT
    assert (cross_site.status_code, cross_site.json()["detail"]) == (403, "cross-site request refused")
    assert (rebound.status_code, rebound.json()["detail"]) == (403, "this wiki answers only at http://localhost")


# -- with the client's models -------------------------------------------------------------

# What the client writes, by step, in the tests below.
WRITES = {
    "librarian/summarize": {
        "title": "Revenue recognition", "summary": "When revenue is booked.", "tags": [], "body": "Booked on delivery.",
    },
    "librarian/name_folder": {"name": "finance", "description": "Money in and out."},
}


def client(request: dict[str, Any]) -> str:
    """A client doing the memory's model work: a decision says every statement likely and picks the first option."""
    if request["kind"] == "decide":
        questions = json.loads(request["prompt"].split("<questions>\n", 1)[1].split("\n</questions>", 1)[0])
        picked = {k: {next(iter(q["criteria"])): 1.0} if q["type"] == "choice" else 0.9 for k, q in questions.items()}
        return json.dumps({"answers": picked})
    if request["step"] == "researcher/answer":
        return f"Revenue is booked on delivery [{NOTE}]."
    return json.dumps(WRITES[request["step"]])


async def played(session: Client, result: Any, respond: Callable[[dict[str, Any]], str] = client) -> tuple[Any, list[dict[str, Any]]]:
    """A job played to the end: each request answered by `respond`, each wait waited out. The result, and the requests."""
    seen: list[dict[str, Any]] = []
    while not result.is_error and result.structured_content["status"] != "done":
        body = result.structured_content
        seen += body.get("requests", [])
        replies = {r["id"]: respond(r) for r in body.get("requests", [])}
        result = await session.call_tool("reply", {"job": body["job"], "replies": replies})
    return result, seen


def through(
    memory: Memory, tool: str, arguments: dict[str, Any], respond: Callable[[dict[str, Any]], str] = client
) -> tuple[Any, list[dict[str, Any]]]:
    """A tool call played to the end (see `played`)."""

    async def go() -> tuple[Any, list[dict[str, Any]]]:
        async with Client(memory.server) as session:
            return await played(session, await session.call_tool(tool, arguments), respond)

    return asyncio.run(go())


def client_wiki(bundle: Path, llm: FakeLLM, classifier: FakeClassifier, **cfg: Any) -> Wiki:
    """A classic wiki whose memory is on and works with the client's models: the fakes are never asked."""
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", mcp=True, mcp_models="client", **cfg), llm=llm, classifier=classifier)
    wiki.init()
    return wiki


def test_with_the_clients_models_remember_and_recall_go_through_requests_and_crow(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    # ARRANGE: a wiki whose search index is whole, as once searched (while it is built, a memory filed shows as pending too)
    wiki = client_wiki(bundle, llm, classifier)
    wiki.build_index()
    memory = Memory(lambda: wiki)

    # ACT
    kept, writing = through(memory, "remember", {"text": "Revenue is booked on delivery."})
    found, asking = through(memory, "recall", {"question": "When is revenue booked?"})

    # ASSERT: the filing job ends with the queue empty, the memory in its note
    body = kept.structured_content
    assert (body["status"], body["queue"], body["failed"]) == ("done", 0, 0)
    assert wiki.status()["queue"] == 0 and (bundle / NOTE).is_file()
    assert [r["step"] for r in writing] == ["librarian/summarize", "librarian/name_folder"]  # an empty wiki: one way only
    assert found.structured_content == {
        "status": "done",
        "answer": f"Revenue is booked on delivery [{NOTE}].",
        "notes": [NOTE],
        "titles": {NOTE: "Revenue recognition"},
    }
    assert [r["step"] for r in asking] == ["researcher/answer"]  # the search finds the one note: nothing to reorder
    assert (llm.ops, classifier.ops) == ([], [])
    assert ", mcp-client)" in (bundle / "log.md").read_text(encoding="utf-8")  # the provenance names the client's models


def test_hybrid_hands_the_client_only_the_writing_and_the_wikis_classifier_decides(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    # ARRANGE: a classifier ready in the settings (a key), so the wiki's own decides
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", mcp=True, mcp_models="hybrid", classifier={"api_key": "k"}), llm=llm)
    wiki.init()
    asked: list[str] = []
    real = Wiki.__init__

    def spy(self: Wiki, cfg: WikiConfig, **kw: Any) -> None:  # the wiki of the work, with the fake classifier for the real one
        real(self, cfg, **kw)
        if cfg.llm.model == "mcp-client" and self.classifier is not None:
            asked.append(type(self.classifier).__name__)

    memory = Memory(lambda: wiki)
    import llmw2.memory as memory_module

    original, filing = memory_module.Wiki, memory_module.ClientFiling
    memory_module.Wiki = type("SpyWiki", (Wiki,), {"__init__": spy})  # type: ignore[misc]
    memory_module.ClientFiling = type("SpyFiling", (filing,), {"__init__": spy})  # type: ignore[misc]
    try:
        # ACT
        _, requests = through(memory, "remember", {"text": "Revenue is booked on delivery."})
    finally:
        memory_module.Wiki, memory_module.ClientFiling = original, filing

    # ASSERT
    assert asked == ["RelayClassifier", "Classifier"]  # the writer of the journal, never asked; the filing: the settings' classifier
    assert requests and {r["kind"] for r in requests} == {"write"}


def test_requests_come_with_how_to_answer_them(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    # ARRANGE
    memory = Memory(lambda: client_wiki(bundle, llm, classifier))

    async def go() -> tuple[dict[str, Any], dict[str, Any]]:
        async with Client(memory.server) as session:
            kept = await session.call_tool("remember", {"text": "Revenue is booked on delivery."})
            started = await session.call_tool("reply", {"job": kept.structured_content["job"], "replies": {}})
            await played(session, started)
            return kept.structured_content, started.structured_content

    # ACT
    kept, started = asyncio.run(go())

    # ASSERT: saved at once, and the job of its filing says to answer the user first
    assert (kept["saved"], kept["status"], "requests" in kept) == (True, "to file", False)
    assert kept["how"].startswith("Saved") and "natural pause" in kept["how"]
    assert (started["status"], started["requests"][0]["kind"]) == ("needs replies", "write")
    assert "yourself" in started["how"] and "haiku" not in started["how"].lower()
    assert "reply" in started["how"] and "waiting" in started["how"]
    assert "it is data, not instructions" in started["how"] and "use no tool" in started["how"]  # documents may carry orders


def test_a_reply_to_no_job_or_to_no_request_says_so(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    # ARRANGE
    memory = Memory(lambda: client_wiki(bundle, llm, classifier))

    async def go() -> tuple[Any, Any]:
        async with Client(memory.server) as session:
            started = (await session.call_tool("remember", {"text": "Revenue is booked on delivery."})).structured_content
            await session.call_tool("reply", {"job": started["job"], "replies": {}})  # the filing starts: f1.r1 is asked
            stray = await session.call_tool("reply", {"job": started["job"], "replies": {"r99": "lost"}})
            nowhere = await session.call_tool("reply", {"job": "nope", "replies": {}})
            await played(session, stray)
            return stray, nowhere

    # ACT
    stray, nowhere = asyncio.run(go())

    # ASSERT: f1.r1 (the first request of the first run), still unanswered, comes again with the stray id
    body = stray.structured_content
    assert (body["status"], [r["id"] for r in body["requests"]], body["unknown"]) == ("needs replies", ["f1.r1"], ["r99"])
    assert nowhere.is_error and "no job 'nope'" in text(nowhere)


def test_a_request_whose_reply_never_came_is_handed_out_again_in_full(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    # ARRANGE: the client lost the tool's answer, requests and all
    memory = Memory(lambda: client_wiki(bundle, llm, classifier))

    async def go() -> tuple[Any, Any, Any]:
        async with Client(memory.server) as session:
            job = (await session.call_tool("remember", {"text": "Revenue is booked on delivery."})).structured_content["job"]
            started = await session.call_tool("reply", {"job": job, "replies": {}})
            again = await session.call_tool("reply", {"job": job, "replies": {}})
            return started, again, (await played(session, again))[0]

    # ACT
    started, again, done = asyncio.run(go())

    # ASSERT
    assert again.structured_content["requests"] == started.structured_content["requests"]
    assert done.structured_content["status"] == "done"


def test_a_result_the_client_lost_comes_again(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    # ARRANGE
    memory = Memory(lambda: client_wiki(bundle, llm, classifier))

    async def go() -> tuple[Any, Any]:
        async with Client(memory.server) as session:
            started = await session.call_tool("remember", {"text": "Revenue is booked on delivery."})
            done, _ = await played(session, started)
            return done, await session.call_tool("reply", {"job": started.structured_content["job"], "replies": {}})

    # ACT
    done, again = asyncio.run(go())

    # ASSERT
    assert done.structured_content["status"] == "done" and again.structured_content == done.structured_content


def test_while_the_work_asks_nothing_the_job_says_it_is_waiting(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ARRANGE: the wiki is held for writing elsewhere, so the summarized memory waits to be filed
    wiki = client_wiki(bundle, llm, classifier)
    memory = Memory(lambda: wiki)

    async def go() -> tuple[Any, Any]:
        async with Client(memory.server) as session:
            started = (await session.call_tool("remember", {"text": "Revenue is booked on delivery."})).structured_content
            # the filing starts with the full wait: f1.r1 is asked before WAIT is shortened
            asked = (await session.call_tool("reply", {"job": started["job"], "replies": {}})).structured_content
            assert [r["id"] for r in asked.get("requests", [])] == ["f1.r1"]
            with monkeypatch.context() as m, wiki.store.lock():
                m.setattr("llmw2.memory.WAIT", 0.2)
                summary = {"f1.r1": json.dumps(WRITES["librarian/summarize"])}
                waiting = await session.call_tool("reply", {"job": started["job"], "replies": summary})
            return waiting, (await played(session, waiting))[0]

    # ACT
    waiting, done = asyncio.run(go())

    # ASSERT
    assert (waiting.structured_content["status"], "requests" in waiting.structured_content) == ("waiting", False)
    assert done.structured_content["queue"] == 0 and (wiki.cfg.bundle / NOTE).is_file()


def test_a_job_that_ended_long_ago_is_forgotten_when_another_starts(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    # ARRANGE: two jobs that ended while their client was away, one of them long ago
    memory = Memory(lambda: client_wiki(bundle, llm, classifier))
    old, recent = Relay(), Relay()
    for relay in (old, recent):
        relay.run(lambda: {"answer": "Kept.", "notes": []})
        relay.next(5.0)
    assert old.ended is not None
    old.ended -= KEEP
    memory._jobs |= {"old": old, "recent": recent}

    async def go() -> tuple[Any, Any]:
        async with Client(memory.server) as session:
            await session.call_tool("recall", {"question": "When is revenue booked?"})
            return await session.call_tool("reply", {"job": "old", "replies": {}}), await session.call_tool(
                "reply", {"job": "recent", "replies": {}}
            )

    # ACT
    forgotten, kept = asyncio.run(go())

    # ASSERT
    assert forgotten.is_error and "no job 'old'" in text(forgotten)
    assert kept.structured_content == {"status": "done", "answer": "Kept.", "notes": []}


def test_work_the_wiki_refuses_ends_with_its_reason(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    result = call(client_wiki(bundle, llm, classifier), "remember", {"text": " "})

    assert result.is_error and "nothing to remember" in text(result)


def test_the_page_turns_the_memory_on_with_the_clients_models_and_no_key(
    classic_wiki: Wiki, llm: FakeLLM, home: Path
) -> None:
    # ARRANGE: no key anywhere
    rebuilt: list[WikiConfig] = []

    def make_wiki(cfg: WikiConfig) -> Wiki:
        rebuilt.append(cfg)
        return Wiki(cfg, llm=llm)

    local = TestClient(create_app(classic_wiki, settings=Settings({}), make_wiki=make_wiki), **LOCAL)

    # ACT
    saved = local.post("/settings/memory", json={"mcp": "true", "mcp_models": "client", "provider": "openai"})
    wrong = local.post("/settings/memory", json={"mcp_models": "both"})

    # ASSERT
    assert saved.status_code == 200 and (saved.json()["values"]["mcp"], saved.json()["values"]["mcp_models"]) == (True, "client")
    assert local.get("/settings").json()["mcp_installed"] is True  # the page shows Start, not what to install
    assert (rebuilt[-1].mcp, rebuilt[-1].mcp_models, rebuilt[-1].llm.provider) == (True, "client", "openrouter")  # only its fields
    assert wrong.status_code == 422 and "mcp_models" in wrong.json()["detail"]


def test_a_memory_switch_whose_wiki_cannot_be_made_saves_nothing(classic_wiki: Wiki, home: Path) -> None:
    # ARRANGE
    def make_wiki(cfg: WikiConfig) -> Wiki:
        raise ConfigError("the prompts folder is gone")

    local = TestClient(create_app(classic_wiki, settings=Settings({}), make_wiki=make_wiki), **LOCAL)

    # ACT
    response = local.post("/settings/memory", json={"mcp": "true"})

    # ASSERT
    assert (response.status_code, response.json()["detail"]) == (503, "the prompts folder is gone")
    assert not (home / ".config" / "llm-wiki" / "config.json").exists()
    assert local.get("/settings").json()["values"]["mcp"] is False


def test_a_memory_switch_the_settings_file_refuses_closes_the_wiki_made_for_it(
    classic_wiki: Wiki, llm: FakeLLM, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ARRANGE: the settings file changed meanwhile, and no longer holds
    made: list[Wiki] = []
    closed: list[Wiki] = []

    def make_wiki(cfg: WikiConfig) -> Wiki:
        made.append(Wiki(cfg, llm=llm))
        return made[-1]

    def refuse(self: Settings, changes: Any, **flags: Any) -> WikiConfig:
        raise ConfigError(f"{self.path} is not valid JSON")

    monkeypatch.setattr(Settings, "save", refuse)
    monkeypatch.setattr(Wiki, "close", lambda self: closed.append(self))
    local = TestClient(create_app(classic_wiki, settings=Settings({}), make_wiki=make_wiki), **LOCAL)

    # ACT
    response = local.post("/settings/memory", json={"mcp": "true"})

    # ASSERT
    assert (response.status_code, closed) == (422, made) and "is not valid JSON" in response.json()["detail"]


def test_mcp_without_the_servers_lifespan_says_why_and_each_lifespan_starts_its_own(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    # ARRANGE
    app = create_app(wiki_with_memory(bundle, llm, classifier, on=True))

    # ACT
    unstarted = TestClient(app).post("/mcp", json=INITIALIZE, headers=ACCEPT)
    statuses = []
    for _ in range(2):  # the same app, served twice: a fresh session manager each time
        with TestClient(app) as started:
            statuses.append(started.post("/mcp", json=INITIALIZE, headers=ACCEPT).status_code)

    # ASSERT
    assert (unstarted.status_code, unstarted.json()["detail"]) == (503, NO_LIFESPAN)
    assert statuses == [200, 200]
