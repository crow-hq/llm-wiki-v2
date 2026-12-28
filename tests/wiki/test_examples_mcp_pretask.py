# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests for examples/mcp_pretask_check.py: the pre-task check of a project wiki through the MCP tools, and its limits."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import importlib.util
import runpy
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytest.importorskip("mcp")

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
OLD, NEW = "plans/decision-dec-12-banner-images.md", "plans/decision-dec-17-banner-images.md"
PLAN, AMENDMENT = "plans/plan-plan-14-checkout-banner.md", "plans/amendment-1-to-plan-14.md"
AUDIT, TOOL = "audits/audit-aud-7-checkout-weight.md", "tools/tool-card-pixelpress.md"
BUDGETS = {"audits/performance-budget-storefront.md", "audits/release-checklist-storefront.md"}


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"example_{name}", EXAMPLES / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory) -> tuple[ModuleType, object, Path]:
    root = tmp_path_factory.mktemp("pretask") / "bundle"
    module = load("mcp_pretask_check")
    return module, module.main(root), root


def test_the_arcs_are_recorded_in_both_notes(run: tuple[ModuleType, object, Path]) -> None:
    report = run[1]
    assert report.notes["Decision DEC-12 banner images"] == OLD and report.notes["Decision DEC-17 banner images"] == NEW
    assert [(e["note"], e["type"]) for e in report.arcs[OLD]["changed_by"]] == [(NEW, "replaces")]
    assert [(e["note"], e["type"]) for e in report.arcs[NEW]["changes"]] == [(OLD, "replaces")]
    assert [(e["note"], e["type"]) for e in report.arcs[PLAN]["changed_by"]] == [(AMENDMENT, "amends")]
    assert [(e["note"], e["type"]) for e in report.arcs[AMENDMENT]["changes"]] == [(PLAN, "amends")]
    assert not report.arcs[AUDIT] and not report.arcs[TOOL]


def test_recall_cites_the_newer_decision_and_names_the_older_as_not_in_force(run: tuple[ModuleType, object, Path]) -> None:
    report = run[1]
    assert NEW in report.recall_notes and OLD in report.recall_notes
    lines = report.recall_answer.splitlines()
    assert f"In force: [{NEW}]" in lines
    assert f"Not in force, replaced by a later note: [{OLD}]" in lines
    assert f"Amended, the later note prevails: [{PLAN}]" in lines
    assert any("Not in force" in line and f"[{OLD}]" in line for line in report.briefing)


def test_search_and_read_note_mark_the_superseded_note(run: tuple[ModuleType, object, Path]) -> None:
    report = run[1]
    old_hits = [h for hits in report.search_hits.values() for h in hits if h["path"] == OLD]
    assert old_hits and all(set(h) <= {"path", "title", "summary", "rank", "day", "status", "passages"} for h in old_hits)
    assert all(h["status"].startswith("superseded:") and f"(/{NEW})" in h["status"] for h in old_hits)
    banner_paths = [h["path"] for h in report.search_hits["banner images served by"]]
    assert OLD in banner_paths and NEW in banner_paths and banner_paths.index(OLD) < banner_paths.index(NEW)
    assert report.read_marks_status  # read_note shows it too
    assert f"Status: {old_hits[0]['status']}" in report.read[OLD]


def test_a_passage_holds_figures_the_note_lacks(run: tuple[ModuleType, object, Path]) -> None:
    report = run[1]
    hit = next(h for hits in report.search_hits.values() for h in hits if h["path"] == AUDIT and h.get("passages"))
    assert any("612 KB" in p and "94 KB" in p for p in hit["passages"])
    assert "612" not in report.read[AUDIT] and "94 KB" not in hit["summary"]
    assert any("612 KB" in line and f"[{AUDIT}]" in line for line in report.briefing)


def test_the_answering_prompt_held_the_status_lines_the_hint_and_the_passages(run: tuple[ModuleType, object, Path]) -> None:
    report = run[1]
    assert report.hint_in_prompt and "do not declare one right" in report.prompt
    assert report.passages_in_prompt and "Source excerpt" in report.prompt
    assert any(line.startswith("Status: superseded") and "DEC-17" in line for line in report.status_lines)
    assert any(line.startswith("Changes: replaces") and "no longer in force" in line for line in report.status_lines)
    assert any(line.startswith("Status: in force, amended") for line in report.status_lines)
    assert report.bare_passages is True  # each note the stand-in writes is its source: it is read under the day of that source


def test_the_contradiction_the_tool_and_the_question_are_in_the_briefing(run: tuple[ModuleType, object, Path]) -> None:
    report = run[1]
    assert set(report.read) >= BUDGETS
    contradiction = next(line for line in report.briefing if line.startswith("Contradiction"))
    assert "450 KB" in contradiction and "500 KB" in contradiction and all(f"[{p}]" in contradiction for p in BUDGETS)
    assert any(line.startswith("Related tool") and f"[{TOOL}]" in line for line in report.briefing)
    assert report.briefing[-1].startswith("Question for the person")
    assert all("[" in line and ".md]" in line for line in report.briefing[:-1])


def test_sizes_are_smaller_with_passages_off(run: tuple[ModuleType, object, Path]) -> None:
    report = run[1]
    assert 0 < report.search_chars_off < report.search_chars <= report.reply_chars


def test_a_task_the_wiki_does_not_hold_says_nothing_relevant(run: tuple[ModuleType, object, Path]) -> None:
    report = run[1]
    assert report.other_relevant is False
    assert report.other_line == "Nothing relevant in the project wiki: proceeding."
    assert "0 search hits" in report.other_why
    assert report.other_recall_notes > 0  # recall alone cannot say it: with no hit it walks the tree and reads notes


def test_the_wiki_is_sound_and_the_bundle_can_be_removed(run: tuple[ModuleType, object, Path]) -> None:
    report, root = run[1], run[2]
    assert report.problems == []
    shutil.rmtree(root)
    assert not root.exists()


def test_the_example_runs_as_a_script(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "script"
    monkeypatch.setattr(sys, "argv", ["mcp_pretask_check.py", str(root)])
    runpy.run_path(str(EXAMPLES / "mcp_pretask_check.py"), run_name="__main__")
    out = capsys.readouterr().out
    assert "2. Briefing" in out and "3. Limits" in out and "stand-in" in out
    assert "Nothing relevant in the project wiki: proceeding." in out and "wiki.check(): []" in out
    shutil.rmtree(root)
    assert not root.exists()


def test_the_instructions_name_the_tools_and_the_citation_form() -> None:
    text = load("mcp_pretask_check").PRETASK_INSTRUCTIONS
    assert text.startswith("## Before any task: check the project wiki (MCP `llm-wiki`)")
    for word in ("`recall`", "`search`", "`read_note`", "passages", "[path.md]", "nothing relevant turned up"):
        assert word in text


def test_the_instructions_are_the_block_of_the_memory_guide() -> None:
    """One text in two places: the block a reader copies from docs/wiki/memory.md is the one this example exports."""
    guide = (EXAMPLES.parent / "docs" / "wiki" / "memory.md").read_text(encoding="utf-8")
    start = guide.index("```markdown\n## Before any task: check the project wiki") + len("```markdown\n")
    assert guide[start : guide.index("\n```", start)] == load("mcp_pretask_check").PRETASK_INSTRUCTIONS
