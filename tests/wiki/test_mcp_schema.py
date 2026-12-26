# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The schemas of the results the MCP memory shows carry no generated `title`; those of the arguments are the registered ones."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from pathlib import Path
from typing import Any

import anyio
import pytest

pytest.importorskip("mcp")

from mcp.server import MCPServer

from llmw2 import Wiki, WikiConfig
from llmw2.memory import Memory, untitled


def titles(schema: Any) -> list[str]:
    """Every `title` of a JSON schema that is a text: the generated ones, as a field named `title` has a schema for value."""
    if isinstance(schema, list):
        return [t for item in schema for t in titles(item)]
    if not isinstance(schema, dict):
        return []
    own = [schema["title"]] if isinstance(schema.get("title"), str) else []
    return own + [t for value in schema.values() for t in titles(value)]


def without_titles(schema: Any) -> Any:
    if isinstance(schema, list):
        return [without_titles(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {k: without_titles(v) for k, v in schema.items() if not (k == "title" and isinstance(v, str))}


@pytest.mark.parametrize("local_files", [True, False])
@pytest.mark.parametrize("chosen", ["", "search,read_note,remember,recall", "forget"])
def test_the_list_is_the_registered_one_but_for_the_titles_of_the_results(bundle: Path, local_files: bool, chosen: str) -> None:
    server = Memory(lambda: Wiki(WikiConfig(bundle=bundle)), local_files=local_files, tools=chosen).server
    registered = {t.name: t for t in anyio.run(MCPServer.list_tools, server)}
    shown = {t.name: t for t in anyio.run(server.list_tools)}
    assert set(shown) == set(registered) and shown
    for name, t in shown.items():
        before = registered[name]
        assert titles(t.output_schema) == [], name
        assert t.description == before.description
        expected = dict(before.input_schema)
        if name in ("search", "recall"):  # a wiki in one language is not shown `translation`
            expected["properties"] = {k: v for k, v in expected["properties"].items() if k != "translation"}
        assert t.input_schema == expected, name  # titles included
        assert t.output_schema == without_titles(before.output_schema), name
    assert titles([t.output_schema for t in anyio.run(MCPServer.list_tools, server)]) or chosen == "forget"  # not touched


def test_what_is_named_title_stays() -> None:
    schema = {
        "title": "Arguments",
        "type": "object",
        "properties": {"title": {"title": "Title", "type": "string", "default": "title"}},
        "required": ["title"],
        "$defs": {"title": {"title": "Named", "type": "object", "default": {"title": "a value"}}},
    }
    assert untitled(schema) == {
        "type": "object",
        "properties": {"title": {"type": "string", "default": "title"}},
        "required": ["title"],
        "$defs": {"title": {"type": "object", "default": {"title": "a value"}}},
    }
    assert schema["title"] == "Arguments"  # a copy
