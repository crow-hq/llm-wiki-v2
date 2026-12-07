# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The examples for an agent or a robot's memory: `remember` and its receipts, and the search with no model."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import importlib.util
import logging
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
    sys.modules[spec.name] = module  # the examples hold dataclasses, which look their module up by name
    spec.loader.exec_module(module)
    return module


def test_agent_memory_saves_before_filing_and_survives_a_second_wiki(tmp_path: Path) -> None:
    level = logging.getLogger("llmw2").level
    report = load("agent_memory").main(tmp_path / "wiki")
    assert logging.getLogger("llmw2").level == level  # the example quiets the library's log and puts it back
    assert report.states["after_remember"] in ("queued", "filing")  # on the disk, not filed
    assert report.pending_path.startswith("pending:")  # found and readable before it was filed
    assert report.other_process_saw_pending
    assert report.states["filed"] == "filed" and report.note == "memory/pump-7-service.md"


def test_agent_memory_versions_retries_and_forgetting(tmp_path: Path) -> None:
    report = load("agent_memory").main(tmp_path / "wiki")
    assert report.new_version_is_new_entry and report.retry_is_same_entry
    assert report.states["version"] == "filed"
    assert report.dry_run_changed_nothing
    assert report.purged_notes == ["memory/pump-7-service.md"]
    assert report.states["purged"] == "forgotten"
    assert not (tmp_path / "wiki" / "memory" / "pump-7-service.md").exists()
    assert report.model_calls == 0


def test_agent_memory_reports_a_failed_entry_and_a_full_queue(tmp_path: Path) -> None:
    report = load("agent_memory").main(tmp_path / "wiki")
    assert "Unreadable" in report.failed_receipt_error
    assert report.states["broken"] in ("queued", "filing", "failed")  # retried, never filed
    assert report.states["broken_after_purge"] == "forgotten"
    assert report.queue_full_reason in ("full", "share")
    assert report.queue_full_retry_after_s is not None and report.queue_full_retry_after_s > 0
    assert report.queue_waiting_after_refusal >= 200  # the refused entry was not written: the queue holds what it held


def test_a_second_wiki_files_what_the_first_left_in_the_journal(tmp_path: Path) -> None:
    """The guarantee the example explains: an entry acknowledged by `remember` is filed by whoever opens the folder next."""
    from llmw2 import Wiki, WikiConfig

    module = load("agent_memory")
    gate = module.threading.Event()
    first = Wiki(WikiConfig(bundle=tmp_path / "wiki", mode="classic"), steps=module.make_steps(gate))
    receipt = first.remember("Valve V-2 sticks when cold.\nWarm it up first.", key="valve-2")
    first.close()  # the gate is shut, so nothing was filed: the entry is only in the journal
    second = Wiki(WikiConfig(bundle=tmp_path / "wiki", mode="classic"), steps=module.make_steps(gate))
    try:
        gate.set()
        second.drain(timeout=20)
        done = second.receipt(receipt.id)
        assert done is not None and done.state == "filed"
        assert [h.path for h in second.search("valve cold")] == [done.note]
    finally:
        second.close()


def test_search_no_model_reads_hits_passages_filters_and_embedder(tmp_path: Path) -> None:
    report = load("search_no_model").main(tmp_path / "wiki")
    assert report.top_path == "operations/docking-station.md"
    assert report.passage.endswith("The dock LED turns green once charging starts.")  # a line the note itself does not keep
    assert report.partial_is_none
    assert report.filtered_paths == ["maintenance/battery-pack-swap.md"]
    assert report.word_only == []  # "docked" is in no note
    assert report.with_embedder == ["operations/docking-station.md"]
    assert report.embedder_calls_while_building == [5]  # build_index embeds the five notes once; a search then embeds its query


def test_search_no_model_fresh_process_needs_no_rebuild_and_no_model(tmp_path: Path) -> None:
    report = load("search_no_model").main(tmp_path / "wiki")
    assert report.fresh_hits[0] == "faults/lidar-fault-codes.md"
    assert report.fresh_partial_is_none
    assert report.fresh_embedded == [1]  # only the query: the vectors of the notes came from the bundle
    assert report.fresh_model_calls == 0
    assert report.index_files and report.index_unchanged


def test_an_example_runs_as_a_script(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["search_no_model.py", str(tmp_path / "wiki")])
    runpy.run_path(str(EXAMPLES / "search_no_model.py"), run_name="__main__")
    out = capsys.readouterr().out
    assert "model calls: 0" in out and "partial: None" in out
