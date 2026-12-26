# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`mcp_tools`: the only tools the MCP memory serves; by default all of them, as before."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import json
import re
from pathlib import Path
from typing import Any

import anyio
import pytest

pytest.importorskip("mcp")

from llmw2 import Wiki, WikiConfig, cli
from llmw2.bundle.files import READABLE
from llmw2.errors import ConfigError
from llmw2.memory import CAREFUL, FILES, INSTRUCTIONS, TOOLS, Memory


def served(memory: Memory) -> dict[str, Any]:
    tools = anyio.run(memory.server.list_tools)
    return {t.name: t.model_dump(mode="json", exclude_none=True) for t in tools}


def chars(tools: dict[str, Any]) -> int:
    return sum(len(json.dumps(t)) for t in tools.values())


def make(bundle: Path, tools: str = "", local_files: bool = True) -> Memory:
    return Memory(lambda: Wiki(WikiConfig(bundle=bundle)), local_files=local_files, tools=tools)


def test_by_default_every_tool_and_the_same_instructions(bundle: Path) -> None:
    assert set(served(make(bundle))) == set(TOOLS)  # `TOOLS` names what is registered, no more and no less
    assert set(served(make(bundle, local_files=False))) == set(TOOLS) - {"remember_file", "sync_folder"}
    assert "Only these tools" not in (make(bundle).server.instructions or "")


def test_remember_file_names_every_kind_of_file_that_is_read(bundle: Path) -> None:
    told = served(make(bundle))["remember_file"]["description"]
    assert [kind for kind in re.findall(r"[A-Z]\w+", READABLE) if kind not in told] == []


def test_four_tools_get_reply_and_cut_the_schemas(bundle: Path) -> None:
    every = served(make(bundle))
    four = make(bundle, "search, read_note,remember,recall")
    assert set(served(four)) == {"search", "read_note", "remember", "recall", "reply"}
    assert chars(served(four)) <= 0.4 * chars(every)
    assert all(served(four)[name] == every[name] for name in served(four))
    assert "Only these tools are served here: recall, remember, reply, search, read_note." in (four.server.instructions or "")
    assert set(served(make(bundle, "search,read_note", local_files=False))) == {"search", "read_note"}
    assert set(served(make(bundle, "search,sync_folder", local_files=False))) == {"search"}  # no tool left that needs `reply`
    with pytest.raises(ConfigError, match="stdio only"):
        make(bundle, "sync_folder", local_files=False)
    for purging in ("forget", "delete_note"):  # with the client's models their purge may answer with a job
        assert set(served(make(bundle, purging))) == {purging, "reply"}


def test_a_wrong_name_says_which_and_lists_the_right_ones(bundle: Path) -> None:
    with pytest.raises(ConfigError, match=r"no tool is named serch\. The tools are: recall, "):
        make(bundle, "serch,recall")


@pytest.mark.parametrize("given", ["flag", "env"])
def test_the_command_line_and_the_environment_choose(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], given: str
) -> None:
    monkeypatch.setenv("OKF_MCP_TOOLS", "nope" if given == "env" else "search")
    argv = ["--bundle", str(bundle), "mcp", *(["--tools", "nope"] if given == "flag" else [])]
    assert cli.main(argv) == 2
    err = capsys.readouterr().err
    assert "no tool is named nope" in err and "Traceback" not in err


@pytest.mark.parametrize("tools", [*TOOLS, "search,read_note", "search,read_note,remember,recall", "move_note,folders", "forget,recall"])
def test_the_instructions_name_no_tool_that_is_not_served(bundle: Path, tools: str) -> None:
    memory = make(bundle, tools)
    said, names = memory.server.instructions or "", served(memory)
    assert [t for t in TOOLS if f"`{t}`" in said and t not in names] == []
    assert said.startswith(INSTRUCTIONS.split("\n- ")[0]) and "Never store secrets" in said
    assert said.count(CAREFUL) == bool({"rebuild", "merge_areas", "delete_note", "forget"} & set(names))


def test_with_every_tool_the_instructions_are_whole(bundle: Path) -> None:
    assert make(bundle).server.instructions == INSTRUCTIONS.format(files=FILES)
    assert make(bundle, local_files=False).server.instructions == INSTRUCTIONS.format(files="")


def test_the_instructions_fit_what_a_client_reads(bundle: Path) -> None:
    whole = make(bundle).server.instructions or ""
    assert len(whole) <= 2048  # an older client cuts them there
    assert "leave to act without asking" in whole
    assert "`remember`" not in (make(bundle, "search,read_note").server.instructions or "")
