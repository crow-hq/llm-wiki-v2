# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The tools of the memory say what went wrong in words a client can act on: a note that is not there, a folder that is not there, a
file that is not text, a caller that says who it is or does not."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import asyncio
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

from mcp import Client

from llmw2 import Wiki
from llmw2.memory import Memory, author_of, local_path
from tests.wiki.test_memory import text


def call_local(wiki: Wiki, tool: str, arguments: dict[str, Any]) -> Any:
    """One tool call to a memory that reads the files of this computer, as `llmwiki2 mcp` is."""
    wiki.cfg.mcp = True

    async def go() -> Any:
        async with Client(Memory(lambda: wiki, local_files=True).server) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(go())


def test_deleting_a_note_that_is_not_there_says_so(classic_wiki: Wiki) -> None:
    result = call_local(classic_wiki, "delete_note", {"path": "finance/nothing.md", "confirm": True})

    assert result.is_error and "no note at finance/nothing.md" in text(result)


def test_moving_a_note_that_is_not_there_says_so(classic_wiki: Wiki) -> None:
    result = call_local(classic_wiki, "move_note", {"path": "finance/nothing.md", "folder": "/"})

    assert result.is_error and "nothing.md" in text(result)


def test_a_folder_that_is_not_there_is_named_in_the_error(classic_wiki: Wiki, tmp_path: Path) -> None:
    result = call_local(classic_wiki, "sync_folder", {"folder": str(tmp_path / "no-such-folder")})

    assert result.is_error and "no folder at" in text(result) and "no-such-folder" in text(result)


def test_a_file_filed_under_a_title_of_the_clients_is_read_as_text_first(classic_wiki: Wiki, tmp_path: Path, llm: Any) -> None:
    llm.add("librarian/summarize", {"title": "Given", "summary": "A memo.", "body": "On delivery."})
    llm.add("librarian/route", {"action": "new"}).add("librarian/name_folder", {"name": "finance", "description": "Money."})
    memo = tmp_path / "memo.txt"
    memo.write_text("Revenue is booked on delivery.", encoding="utf-8")

    result = call_local(classic_wiki, "remember_file", {"path": str(memo), "title": "Given"})

    assert not result.is_error and "finance/given.md" in text(result)


def test_a_caller_without_a_request_in_flight_has_no_author() -> None:
    assert author_of(None) is None


def test_a_context_that_has_no_request_behind_it_has_no_author() -> None:
    class NoRequest:
        @property
        def request_context(self) -> Any:
            raise LookupError("no request in flight")

    assert author_of(NoRequest()) is None  # type: ignore[arg-type]


def test_a_path_that_is_not_a_folder_is_refused_where_a_folder_is_asked_for(tmp_path: Path) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    (tmp_path / "file.txt").write_text("x", encoding="utf-8")

    with pytest.raises(ToolError, match="no folder at"):
        local_path(str(tmp_path / "file.txt"), folder=True)
    assert local_path(str(tmp_path / "file.txt"), folder=False) == (tmp_path / "file.txt").resolve()
