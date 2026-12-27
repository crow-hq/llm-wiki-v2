# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Optional event day/time (`at`) on MCP `remember` and `remember_file`, HTTP `POST /ingest` and `/upload`, and CLI `ingest --at`."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import asyncio
import io
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from llmw2 import Wiki, WikiConfig, cli
from llmw2.bundle.document import read_frontmatter
from llmw2.bundle.origin import format_at, format_day, parse_at
from llmw2.errors import InputError
from llmw2.models.usage import UsageTracker
from llmw2.server import create_app
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_server import script_ingest

mcp = pytest.importorskip("mcp")
from mcp import Client  # noqa: E402

from llmw2.memory import Memory  # noqa: E402
from tests.wiki.test_memory import client_wiki  # noqa: E402
from tests.wiki.test_memory_client_journal import file as file_client_queue  # noqa: E402
from tests.wiki.test_memory_client_journal import session as mcp_session  # noqa: E402
from tests.wiki.test_remember import make as make_remember_wiki  # noqa: E402

PLAIN = "2025-03-14"
PLAIN_AT = "2025-03-14T12:00:00.000000+00:00"
OFFSET = "2025-03-14T00:30:00+02:00"
OFFSET_AT = "2025-03-13T22:30:00.000000+00:00"
BAD_VALUES = ("2025-03-14T10:30:00", "2025-03-14 10:30:00", "20250314", "2025-02-30", "", "  ", "yesterday", "9999-12-31T23:00:00-05:00")


def raw_fm(bundle: Path) -> dict[str, Any]:
    [raw] = sorted((bundle / "raw").glob("*.md"))
    return read_frontmatter(raw)


def note_sources(wiki: Wiki, rel: str) -> list[dict[str, Any]]:
    sources = wiki.read_note(rel).frontmatter.get("sources")
    assert isinstance(sources, list) and sources
    return sources


def text_of(result: Any) -> str:
    return "".join(getattr(block, "text", "") for block in result.content)


def call_mcp(memory: Memory, tool: str, arguments: dict[str, Any]) -> Any:
    async def go() -> Any:
        async with Client(memory.server) as session:
            return await session.call_tool(tool, arguments)

    return asyncio.run(go())


# -- shared parser ---------------------------------------------------------------------------------------------------------


def test_parse_at_handles_none_plain_date_offset_datetime_and_rejects_bad_values() -> None:
    assert parse_at(None) is None

    plain = parse_at(PLAIN)
    assert plain == datetime(2025, 3, 14, 12, 0, tzinfo=UTC)
    assert (format_at(plain), format_day(plain)) == (PLAIN_AT, PLAIN)

    with_offset = parse_at(OFFSET)
    assert with_offset == datetime(2025, 3, 14, 0, 30, tzinfo=timezone(timedelta(hours=2)))
    assert (format_at(with_offset), format_day(with_offset)) == (OFFSET_AT, PLAIN)

    zulu = parse_at("2025-03-14T15:00:00Z")
    assert zulu == datetime(2025, 3, 14, 15, 0, tzinfo=UTC)

    for bad in BAD_VALUES:
        with pytest.raises(InputError):
            parse_at(bad)


# -- MCP remember & remember_file ------------------------------------------------------------------------------------------


def test_mcp_remember_passes_at_for_wiki_models_and_omits_when_not_given(tmp_path: Path) -> None:
    for name, given, expected_at, expected_day in (
        ("plain", PLAIN, PLAIN_AT, PLAIN),
        ("offset", OFFSET, OFFSET_AT, PLAIN),
        ("none", None, None, None),
    ):
        root = tmp_path / name
        wiki, _ = make_remember_wiki(root)
        wiki.cfg.mcp = True
        memory = Memory(lambda w=wiki: w)
        try:
            args: dict[str, Any] = {"text": f"topic: rates-{name}\nThe rate is 4%.", "title": "Rates"}
            if given is not None:
                args["at"] = given
            kept = call_mcp(memory, "remember", args)
            assert not kept.is_error
            wiki.drain(30)
            fm = raw_fm(root)
            assert fm.get("event_at") == expected_at
            assert fm.get("event_day") == expected_day
            hits = wiki.search("rate")
            assert len(hits) == 1
            assert hits[0].day == (expected_day or "")
            src = note_sources(wiki, hits[0].path)[-1]
            assert src.get("event_at") == expected_at
            assert src.get("event_day") == expected_day
        finally:
            memory.close()
            wiki.close()


def test_mcp_remember_queued_with_client_models_preserves_at_through_filing(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = client_wiki(bundle, llm, classifier)
    memory = Memory(lambda: wiki)
    try:
        (kept,) = mcp_session(memory, ("remember", {"text": "The supplier pays at 45 days.", "title": "Terms", "at": OFFSET}))
        body = kept.structured_content
        assert not kept.is_error
        assert body["action"] == "queued" and body["status"] == "to file" and body["job"] == memory.job

        done, _ = file_client_queue(memory)
        assert not done.is_error and done.structured_content["status"] == "done" and done.structured_content["queue"] == 0

        fm = raw_fm(bundle)
        assert (fm.get("event_at"), fm.get("event_day")) == (OFFSET_AT, PLAIN)
        hits = wiki.search("45 days")
        assert len(hits) == 1 and hits[0].day == PLAIN
        src = note_sources(wiki, hits[0].path)[-1]
        assert (src.get("event_at"), src.get("event_day")) == (OFFSET_AT, PLAIN)
    finally:
        memory.close()
        wiki.close()


def test_mcp_remember_file_passes_at_on_both_paths_and_omits_when_not_given(tmp_path: Path) -> None:
    doc = tmp_path / "memo.md"
    doc.write_text("Revenue is booked on delivery.", encoding="utf-8")

    for name, title, given, expected_at, expected_day in (
        ("file_plain", None, PLAIN, PLAIN_AT, PLAIN),
        ("title_offset", "Custom title", OFFSET, OFFSET_AT, PLAIN),
        ("file_none", None, None, None, None),
    ):
        root = tmp_path / name
        llm = FakeLLM(UsageTracker())
        script_ingest(llm)
        wiki = Wiki(WikiConfig(bundle=root, mode="classic", mcp=True), llm=llm)
        wiki.init()
        memory = Memory(lambda w=wiki: w, local_files=True)
        try:
            args: dict[str, Any] = {"path": str(doc)}
            if title is not None:
                args["title"] = title
            if given is not None:
                args["at"] = given
            res = call_mcp(memory, "remember_file", args)
            assert not res.is_error
            fm = raw_fm(root)
            assert (fm.get("event_at"), fm.get("event_day")) == (expected_at, expected_day)
            src = note_sources(wiki, res.structured_content["note"])[-1]
            assert (src.get("event_at"), src.get("event_day")) == (expected_at, expected_day)
        finally:
            memory.close()
            wiki.close()


@pytest.mark.parametrize("bad", ("2025-03-14T10:30:00", "not-a-date", ""))
def test_mcp_remember_and_remember_file_refuse_bad_at(tmp_path: Path, bad: str) -> None:
    doc = tmp_path / "memo.md"
    doc.write_text("Revenue is booked on delivery.", encoding="utf-8")
    llm = FakeLLM(UsageTracker())
    wiki = Wiki(WikiConfig(bundle=tmp_path / "wiki", mode="classic", mcp=True), llm=llm)
    wiki.init()
    memory = Memory(lambda: wiki, local_files=True)
    try:
        r1 = call_mcp(memory, "remember", {"text": "Fact.", "at": bad})
        r2 = call_mcp(memory, "remember_file", {"path": str(doc), "at": bad})
        r3 = call_mcp(memory, "remember_file", {"path": str(doc), "title": "T", "at": bad})
        for res in (r1, r2, r3):
            assert res.is_error and "at" in text_of(res)
        assert llm.calls == []
        assert wiki.status()["queue"] == 0
    finally:
        memory.close()
        wiki.close()


# -- HTTP POST /ingest -----------------------------------------------------------------------------------------------------


def test_http_ingest_accepts_at_and_keeps_omitted_identical(tmp_path: Path) -> None:
    calls_without: list[Any] = []
    for name, given, expected_at, expected_day in (
        ("none", None, None, None),
        ("plain", PLAIN, PLAIN_AT, PLAIN),
        ("offset", OFFSET, OFFSET_AT, PLAIN),
    ):
        root = tmp_path / name
        llm = FakeLLM(UsageTracker())
        script_ingest(llm)
        wiki = Wiki(WikiConfig(bundle=root, mode="classic"), llm=llm)
        wiki.init()
        try:
            payload: dict[str, Any] = {"text": "Booked on delivery.", "title": "Memo"}
            if given is not None:
                payload["at"] = given
            resp = TestClient(create_app(wiki)).post("/ingest", json=payload)
            assert resp.status_code == 200
            fm = raw_fm(root)
            assert (fm.get("event_at"), fm.get("event_day")) == (expected_at, expected_day)
            src = note_sources(wiki, resp.json()["note"])[-1]
            assert (src.get("event_at"), src.get("event_day")) == (expected_at, expected_day)
            if given is None:
                calls_without = list(llm.calls)
            else:
                assert llm.calls == calls_without
        finally:
            wiki.close()


@pytest.mark.parametrize("bad", ("2025-03-14T10:30:00", "not-a-date", ""))
def test_http_ingest_refuses_bad_at_with_422(bundle: Path, llm: FakeLLM, bad: str) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm)
    wiki.init()
    try:
        resp = TestClient(create_app(wiki)).post("/ingest", json={"text": "Booked on delivery.", "at": bad})
        assert 400 <= resp.status_code < 500
        assert "at" in resp.json()["detail"]
        assert llm.calls == []
    finally:
        wiki.close()


def test_http_upload_accepts_at_keeps_omitted_identical_and_refuses_bad(tmp_path: Path) -> None:
    calls_without: list[Any] = []
    for name, given, expected_at, expected_day in (
        ("none", None, None, None),
        ("plain", PLAIN, PLAIN_AT, PLAIN),
        ("offset", OFFSET, OFFSET_AT, PLAIN),
    ):
        root = tmp_path / name
        llm = FakeLLM(UsageTracker())
        script_ingest(llm)
        wiki = Wiki(WikiConfig(bundle=root, mode="classic"), llm=llm)
        wiki.init()
        try:
            params: dict[str, str] = {"filename": "memo.txt"}
            if given is not None:
                params["at"] = given
            resp = TestClient(create_app(wiki)).post("/upload", params=params, content=b"Booked on delivery.")
            assert resp.status_code == 200
            fm = raw_fm(root)
            assert (fm.get("event_at"), fm.get("event_day")) == (expected_at, expected_day)
            src = note_sources(wiki, resp.json()["note"])[-1]
            assert (src.get("event_at"), src.get("event_day")) == (expected_at, expected_day)
            if given is None:
                calls_without = list(llm.calls)
            else:
                assert llm.calls == calls_without
        finally:
            wiki.close()

    llm = FakeLLM(UsageTracker())
    wiki = Wiki(WikiConfig(bundle=tmp_path / "bad", mode="classic"), llm=llm)
    wiki.init()
    try:
        client = TestClient(create_app(wiki))
        for bad in ("2025-03-14T10:30:00", "not-a-date", ""):
            resp = client.post("/upload", params={"filename": "memo.txt", "at": bad}, content=b"Booked on delivery.")
            assert 400 <= resp.status_code < 500
            assert "at" in resp.json()["detail"]
        assert llm.calls == []
    finally:
        wiki.close()


# -- CLI ingest --at -------------------------------------------------------------------------------------------------------


def test_cli_ingest_at_works_on_all_three_call_paths_and_omits_when_not_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = tmp_path / "memo.txt"
    doc.write_text("Revenue is booked on delivery.", encoding="utf-8")

    cases = (
        ("stdin_plain", ["ingest", "-", "--at", PLAIN], PLAIN_AT, PLAIN),
        ("title_offset", ["ingest", str(doc), "--title", "Custom", "--at", OFFSET], OFFSET_AT, PLAIN),
        ("file_offset", ["ingest", str(doc), "--at", OFFSET], OFFSET_AT, PLAIN),
        ("file_none", ["ingest", str(doc)], None, None),
    )
    for name, argv, expected_at, expected_day in cases:
        root = tmp_path / name
        llm = FakeLLM(UsageTracker())
        script_ingest(llm)
        monkeypatch.setattr(sys, "stdin", io.StringIO("Revenue is booked on delivery."))
        monkeypatch.setattr(
            cli, "make_wiki", lambda *, bundle=None, mode=None, _llm=llm: Wiki(WikiConfig(bundle=bundle, mode=mode or "classic"), llm=_llm)
        )
        code = cli.main(["--bundle", str(root), *argv])
        assert code == 0
        fm = raw_fm(root)
        assert (fm.get("event_at"), fm.get("event_day")) == (expected_at, expected_day)
        wiki = Wiki(WikiConfig(bundle=root, mode="classic"), llm=llm)
        try:
            hits = wiki.search("revenue")
            assert len(hits) == 1 and hits[0].day == (expected_day or "")
        finally:
            wiki.close()


@pytest.mark.parametrize("bad", ("2025-03-14T10:30:00", "bogus", ""))
def test_cli_ingest_refuses_bad_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    llm = FakeLLM(UsageTracker())
    monkeypatch.setattr(sys, "stdin", io.StringIO("Revenue is booked on delivery."))
    monkeypatch.setattr(
        cli, "make_wiki", lambda *, bundle=None, mode=None: Wiki(WikiConfig(bundle=bundle, mode=mode or "classic"), llm=llm)
    )
    code = cli.main(["--bundle", str(tmp_path / "w"), "ingest", "-", "--at", bad])
    assert code == 2
    assert "at" in capsys.readouterr().err
    assert llm.calls == []
