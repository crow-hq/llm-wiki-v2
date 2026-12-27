# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""An argument that an MCP tool or an HTTP route does not have is ignored, as it was, and the answer says so."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from typing import Any

import pytest

pytest.importorskip("mcp")

from fastapi.testclient import TestClient

from llmw2 import Wiki
from tests.wiki.fakes import FakeLLM
from tests.wiki.test_memory import call, text
from tests.wiki.test_researcher_crow import add_note


@pytest.fixture
def wiki(classic_wiki: Wiki) -> Wiki:
    add_note(classic_wiki, classic_wiki.store.load(), "Pump", "The pump of the plant.", team="ops")
    return classic_wiki


@pytest.mark.parametrize(
    ("tool", "arguments", "wrong"),
    [
        ("search", {"query": "pump"}, "filter"),
        ("read_note", {"path": "pump.md"}, "format"),
        ("remember", {"text": "The pump is red."}, "tags"),
        ("folders", {}, "depth"),
    ],
)
def test_a_tool_says_which_argument_it_ignored(wiki: Wiki, tool: str, arguments: dict[str, Any], wrong: str) -> None:
    result = call(wiki, tool, {**arguments, wrong: "x"})

    said = f"{wrong} is not an argument of {tool}: ignored"
    assert result.content[-1].text == said
    assert result.structured_content["ignored"] == said
    assert not result.is_error


def test_a_tool_given_only_its_arguments_answers_as_before(wiki: Wiki) -> None:
    result = call(wiki, "search", {"query": "pump", "where": {"team": "ops"}, "translation": ""})

    assert list(result.structured_content) == ["result"]
    assert len(result.content) == 1 and "ignored" not in text(result)


@pytest.mark.parametrize(
    ("method", "path", "body", "said"),
    [
        ("GET", "/search?q=pump&filter=ops", None, "?filter is not an argument of GET /search: ignored"),
        ("GET", "/note?path=pump.md&format=x", None, "?format is not an argument of GET /note: ignored"),
        ("POST", "/ask", {"question": "The pump?", "filter": {"team": "x"}}, "filter is not an argument of POST /ask: ignored"),
        ("POST", "/ask?where=ops", {"question": "The pump?"}, "?where is not an argument of POST /ask: ignored"),
        ("POST", "/folder", {"name": "a", "description": "A.", "tags": 1, "è\n": 2},
         "tags is not an argument of POST /folder: ignored; è\n is not an argument of POST /folder: ignored"),
    ],
)
def test_a_route_says_what_it_ignored(wiki: Wiki, client: TestClient, llm: FakeLLM, method: str, path: str, body: Any, said: str) -> None:
    llm.add("researcher/navigate", {"select": ["pump.md"], "done": True})
    llm.add("researcher/answer", "Yes [pump.md].")
    right = client.request("GET", "/note?path=pump.md").json()

    response = client.request(method, path, json=body)

    assert response.status_code == 200
    assert response.json()["ignored"] == said
    assert "ignored" not in right


def test_a_route_with_an_optional_body_or_a_list_as_its_answer_serves_as_before(wiki: Wiki, client: TestClient) -> None:
    proposal = client.post("/proposals", json={"label": "Pumps", "description": "Pumps.", "notes": ["pump.md"]}).json()

    assert client.get("/check?deep=1").json() == client.get("/check").json()
    assert "ignored" not in proposal
    assert "ignored" not in client.post(f"/proposals/{proposal['id']}/confirm").json()
