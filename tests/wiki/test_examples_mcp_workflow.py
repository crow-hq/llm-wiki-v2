# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for examples/mcp_agent_workflow.py: honest MCP context accounting (Scenario A) and shared memory across runs (Scenario B)."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import importlib.util
import re
import runpy
import shutil
import sys
import textwrap
from pathlib import Path
from types import ModuleType

import pytest

pytest.importorskip("mcp")

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
MEMORY_DOC = ROOT / "docs" / "wiki" / "memory.md"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"example_{name}", EXAMPLES / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_mcp_agent_workflow_honest_accounting_and_shared_memory(tmp_path: Path) -> None:
    root = tmp_path / "run"
    report = load("mcp_agent_workflow").main(root)

    # Scenario A: 48 imported docs, unfiltered search spans multiple domains, `where` genuinely narrows to billing/.
    assert report.docs_count == 48
    assert set(report.folders_seen) == {"/architecture", "/billing", "/operations", "/security"}
    assert len(report.unfiltered_domains) >= 2
    assert any(not p.startswith("billing/") for p in report.unfiltered_hits)
    assert report.filtered_hits and all(p.startswith("billing/") for p in report.filtered_hits)
    assert report.filtered_hits != report.unfiltered_hits
    assert report.filtered_hits[0] == "billing/billing-webhook-delivery-and-retry-policy.md"
    assert report.search_passages_count >= 1  # source passages from raw copies are genuinely present
    assert report.notes_read == ["billing/billing-webhook-delivery-and-retry-policy.md"]

    # Honest fixed + variable accounting: even with all 18 tool schemas preloaded, 48 docs beat pasting the folder.
    assert report.tool_count_all >= 18
    assert report.read_only_schema_chars < report.all_tools_schema_chars * 0.3
    assert report.total_restricted_chars < report.total_all_tools_chars < report.full_docs_chars
    assert report.saved_all_tools_pct > 25.0
    assert report.saved_restricted_pct > 60.0
    assert report.saved_marginal_step_pct > 75.0
    assert 1 <= report.breakeven_restricted_docs < report.breakeven_all_tools_docs < report.docs_count

    # Scenario B: Run 2 finds and reads Run 1's decision from a fresh Wiki/MCP session; parallel runs lose nothing.
    assert report.run2_found_run1_decision is True
    assert report.run2_read_run1_text is True
    assert len(report.parallel_keys_found) == 4
    assert report.check_problems == []
    assert report.model_calls == 0

    # Every Wiki and Memory handle is closed on return: removing the whole folder on Windows succeeds immediately.
    shutil.rmtree(root)
    assert not root.exists()


def test_agent_instructions_match_docs_memory_md_byte_for_byte() -> None:
    """Single source of truth: the CLAUDE.md / AGENTS.md block in the example must match docs/wiki/memory.md verbatim."""
    expected = load("mcp_agent_workflow").AGENT_INSTRUCTIONS.strip()
    doc_text = MEMORY_DOC.read_text(encoding="utf-8")
    match = re.search(r"```markdown\n([ \t]*## Project knowledge \(MCP `llm-wiki`\).*?)\n[ \t]*```", doc_text, re.S)
    assert match is not None, "could not find the workflow instructions block in docs/wiki/memory.md"
    assert textwrap.dedent(match.group(1)).strip() == expected
    # Operator environment variables belong in setup docs, not in instructions addressed to the agent.
    assert "OKF_MCP_MODELS" not in expected


def test_mcp_agent_workflow_runs_as_a_script(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "script"
    monkeypatch.setattr(sys, "argv", ["mcp_agent_workflow.py", str(root)])
    runpy.run_path(str(EXAMPLES / "mcp_agent_workflow.py"), run_name="__main__")
    out = capsys.readouterr().out
    assert "== Scenario A:" in out and "== Scenario B:" in out
    assert "break-even" in out and "4/4 decisions verified" in out and "wiki.check() = []" in out
    shutil.rmtree(root)
