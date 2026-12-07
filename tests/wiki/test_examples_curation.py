# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The examples for integrators that curate and fill a brain: areas_and_moves.py and batch_report.py, both model-free."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import importlib.util
import runpy
import sys
from pathlib import Path
from types import ModuleType

import pytest

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"example_{name}", EXAMPLES / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # a dataclass of the example (with postponed annotations) looks its module up here
    spec.loader.exec_module(module)
    return module


def raw_copies(bundle: Path) -> list[str]:
    return sorted(p.name for p in (bundle / "raw").iterdir())


def test_areas_and_moves_curates_the_tree_and_stays_consistent(tmp_path: Path) -> None:
    done = load("areas_and_moves").main(tmp_path / "wiki")
    wiki = done.wiki
    # the tree before: the areas made by hand, one of them closed, each note under the area its field named
    assert done.before == {
        "/holding": [],
        "/operations": [
            "operations/pump-assembly-checklist.md", "operations/spindle-maintenance.md", "operations/supplier-terms-for-seals.md",
        ],
        "/people": ["people/onboarding-week-plan.md"],
        "/quality": ["quality/calibration-of-the-test-bench.md", "quality/incident-review-of-the-leak-test.md"],
    }  # fmt: skip
    # the tree after: renamed, moved, merged, confirmed and deleted
    assert done.after == {
        "/assurance": ["assurance/incident-review-of-the-leak-test.md", "assurance/pump-assembly-checklist.md"],
        "/operations": ["operations/onboarding-week-plan.md", "operations/spindle-maintenance.md"],
        "/suppliers": ["suppliers/seal-reject-log.md", "suppliers/supplier-terms-for-seals.md"],
    }
    assert wiki.check() == []
    assert wiki.usage.llm.calls == 0 and wiki.usage.classifier.calls == 0


def test_areas_and_moves_limit_and_proposal_behave_as_documented(tmp_path: Path) -> None:
    done = load("areas_and_moves").main(tmp_path / "wiki")
    wiki = done.wiki
    assert "max_top_folders" in str(done.over_limit)  # the refusal names the setting
    # the proposal is confirmed, its note moved with the place it came from, and the queue has no open proposal left
    assert (done.proposal.label, done.proposal.status) == ("suppliers", "confirmed")
    assert done.moved == ["suppliers/supplier-terms-for-seals.md"]
    assert wiki.read_note(done.moved[0]).frontmatter["moved_from"] == "/operations"
    assert wiki.proposals() == [] and [p.id for p in wiki.proposals("confirmed")] == [done.proposal.id]
    # the closed folder was left out of the routing: the note that asked for /suppliers while it was closed went elsewhere first
    assert any("Moved" in line and "seal-reject-log" in line for line in wiki.log(200))
    # a delete takes the links to the note with it
    assert done.unlinked == ["assurance/incident-review-of-the-leak-test.md"]
    assert "calibration" not in wiki.read_note(done.unlinked[0]).body
    # a rename is in the log, written for the author given to the Wiki
    assert any("Renamed folder" in line and "by curator" in line for line in wiki.log(200))
    assert wiki.tree().find("/quality") is None and wiki.tree().find("/holding") is None


def test_areas_and_moves_link_scope_cuts_a_link_one_end_leaves(tmp_path: Path) -> None:
    done = load("areas_and_moves").main(tmp_path / "wiki")
    # link_scope="root": the onboarding note shares a topic with the two equipment notes but is in another area, so no link
    assert "See also" not in done.wiki.read_note("operations/onboarding-week-plan.md").body
    # the pump note was moved with its link partner, then the partner came back alone: neither points at the other
    assert "See also" not in done.wiki.read_note("assurance/pump-assembly-checklist.md").body
    assert "See also" not in done.wiki.read_note("operations/spindle-maintenance.md").body


def test_batch_report_files_skips_revises_and_resumes(tmp_path: Path) -> None:
    done = load("batch_report").main(tmp_path / "wiki")
    wiki = done.wiki
    # the three forms of an Item are filed in the order of their origin's `modified`; the unreadable one is a result, not a raise
    assert done.seen == ["pump-a-service.md", "valve-inspection.txt", "compressor-log.md", "drawing.xyz"]
    assert [type(r).__name__ for _, r in done.first.results][-1] == "InputError"
    assert done.first.not_done == [] and done.first.stopped is None and done.first.conflicts == 0 and done.first.deviations == []
    assert done.fetches.calls == 3  # the fetch function runs once per document read, in every run
    # the second run did no work: nothing new on disk, every readable document "unchanged"
    assert {r.action for _, r in done.again.results if not isinstance(r, Exception)} == {"unchanged"}
    assert len(raw_copies(tmp_path / "wiki")) == 3 + 1 + 5  # three bulletins, the revised one's new copy, five lots
    # the third run revised one note: same note, new version, new text; the others stayed "unchanged"
    actions = {i.filename: r.action for i, r in done.changed.results if not isinstance(r, Exception)}
    assert actions == {"pump-a-service.md": "merged", "valve-inspection.txt": "unchanged", "compressor-log.md": "unchanged"}
    assert (done.record.version, done.record.notes, done.record.removed) == ("2", ["bulletins/pump-a-service.md"], False)
    assert "impeller" in wiki.read_note("bulletins/pump-a-service.md").body
    # the batch that stopped filed what was before the failing document, and handed the rest back untouched
    assert [i.filename for i, _ in done.stopped.results] == ["lot-1.md", "lot-2.md"]
    assert [i.filename for i in done.stopped.not_done] == ["lot-3.md", "lot-4.md", "lot-5.md"]
    assert done.stopped.stopped is not None and "lot-3.md" in done.stopped.stopped
    assert [r.action for _, r in done.resumed.results if not isinstance(r, Exception)] == ["created"] * 3
    assert len(wiki.tree().find("/bulletins").notes) == 8  # type: ignore[union-attr]
    assert wiki.check() == [] and wiki.usage.llm.calls == 0


def test_batch_report_redact_changes_derived_texts_not_the_body(tmp_path: Path) -> None:
    wiki = load("batch_report").main(tmp_path / "wiki").wiki
    note = wiki.read_note("bulletins/valve-inspection.md")
    assert "[email]" in note.summary and "qa-lead" not in note.summary
    assert "qa-lead@example.org" in note.body  # the document is kept as it is
    index = (tmp_path / "wiki" / "bulletins" / "index.md").read_text(encoding="utf-8")
    assert "qa-lead" not in index
    assert not any("qa-lead" in line for line in wiki.log(200))
    assert any("by nightly-import" in line for line in wiki.log(200))  # the author given to ingest_many


def test_curation_examples_run_as_scripts(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["batch_report.py", str(tmp_path / "batch")])
    runpy.run_path(str(EXAMPLES / "batch_report.py"), run_name="__main__")
    assert "model calls: 0" in capsys.readouterr().out
    assert (tmp_path / "batch" / "bulletins" / "lot-5.md").exists()
    monkeypatch.setattr(sys, "argv", ["areas_and_moves.py", str(tmp_path / "areas")])
    runpy.run_path(str(EXAMPLES / "areas_and_moves.py"), run_name="__main__")
    assert "model calls: 0" in capsys.readouterr().out
    assert (tmp_path / "areas" / "suppliers" / "supplier-terms-for-seals.md").exists()
