# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The examples of update arcs and of the HTTP client: they run with no key, and what they print is what the library guarantees."""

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
    sys.modules[spec.name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


# -- update_arcs.py -----------------------------------------------------------------------------------------------------


def test_update_arcs_records_amends_and_replaces_in_both_notes(tmp_path: Path) -> None:
    out = load("update_arcs").main(tmp_path / "wiki")
    agreement, amendment, old_report, new_report = out["notes"].values()
    arcs = out["arcs"]

    assert arcs[agreement]["changed_by"] == [{"note": amendment, "type": "amends", "title": "Amendment 1 to SA-2041", "on": "2026-03-01"}]
    assert arcs[amendment]["changes"] == [{"note": agreement, "type": "amends", "title": "Service agreement SA-2041", "on": "2026-03-01"}]
    assert arcs[old_report]["changed_by"][0]["type"] == "replaces" and arcs[old_report]["changed_by"][0]["note"] == new_report
    assert arcs[new_report]["changes"][0]["type"] == "replaces" and arcs[new_report]["changes"][0]["on"] == "2026-04-20"
    assert "changes" not in arcs[agreement] and "changed_by" not in arcs[amendment]  # an arc goes from the later note to the earlier


def test_update_arcs_the_answer_reads_the_later_note_and_the_status_lines(tmp_path: Path) -> None:
    out = load("update_arcs").main(tmp_path / "wiki")
    agreement, amendment, old_report, new_report = out["notes"].values()

    # the amendment is given to the answering model after the agreement it amends, and both are cited
    assert out["answer"].notes == [agreement, amendment]
    assert out["answer"].citations == [amendment, agreement]
    assert "90 days" in out["answer"].text
    assert out["status_lines"][0].startswith("Changes: amends \"Service agreement SA-2041\"")
    assert out["status_lines"][1].startswith("Status: in force, amended: amended by \"Amendment 1 to SA-2041\"")
    # a replaced note is read too, and flagged superseded; the note that replaced it is the one in force
    prompt = out["writer"].answer_prompts[-1]
    assert f"### {old_report}" in prompt and 'Status: superseded: replaced by "Water report RP-310 corrected"' in prompt
    assert "1.4 NTU" in out["answer_report"].text and f"replaced by a later note: [{old_report}]" in out["answer_report"].text
    assert new_report in out["answer_report"].citations


def test_update_arcs_the_status_is_never_stored_in_the_notes_and_search_does_not_reorder(tmp_path: Path) -> None:
    out = load("update_arcs").main(tmp_path / "wiki")
    old_report = out["notes"]["Water report RP-310"]
    new_report = out["notes"]["Water report RP-310 corrected"]
    body = (tmp_path / "wiki" / old_report).read_text(encoding="utf-8")

    assert "Status:" not in body.split("---", 2)[2]  # the status line exists in the answer's prompt only
    assert out["superseded"] == {old_report}
    assert [h.path for h in out["hits"]] == [old_report, new_report]  # search ranks by words: the arcs do not move the old note down
    assert out["old_report_after_delete"].get("changed_by") is None  # deleting the later note dropped the arc that named it


def test_update_arcs_calls_no_real_model_and_checks_the_wiki(tmp_path: Path) -> None:
    out = load("update_arcs").main(tmp_path / "wiki")

    assert out["writer"].usage is out["rules"].usage
    assert out["wiki"].usage.classifier.calls > 0 and out["wiki"].usage.llm.calls > 0
    assert out["wiki"].check() == []


# -- http_client.py -----------------------------------------------------------------------------------------------------


def test_http_client_walks_the_api_and_stops_the_server(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    seen = load("http_client").main(tmp_path / "wiki")

    assert seen["health"].body["status"] == "ok" and seen["health"].body["mode"] == "classic"
    assert seen["ingest"].body["action"] == "created" and seen["ingest"].body["note"] == "support/ex-40-pump-service-guide.md"
    assert seen["again"].body["action"] == "unchanged"  # the same origin id and version: nothing filed twice
    assert seen["upload"].body["note"].startswith("support/") and seen["upload"].status == 200
    assert seen["search"].body["hits"][0]["path"] == "support/ex-40-pump-service-guide.md"
    assert seen["note"].body["title"] == "EX-40 pump service guide" and "serviced every 12 months" in seen["note"].body["body"]
    assert [f["path"] for f in seen["tree"].body["subfolders"]] == ["/support"]
    assert seen["check"].body == []
    assert (seen["missing"].status, seen["invalid"].status) == (404, 422)
    assert seen["ask"].status == 502 and "API key" in seen["ask"].body["detail"]  # no model configured: an error body, no crash
    assert seen["delete"].body["notes"] == ["support/ex-40-pump-service-guide.md"]
    assert seen["stopped"] is True
    assert seen["model_calls"] == 0
    assert not (tmp_path / "wiki" / "support" / "ex-40-pump-service-guide.md").exists()


def test_http_client_serves_only_loopback_and_the_port_is_free_afterwards(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    module = load("http_client")
    config = module.WikiConfig(bundle=tmp_path / "wiki", mode="classic")
    with module.Wiki(config, steps=module.STEPS) as wiki, module.RunningServer(wiki) as server:
        assert server.base.startswith("http://127.0.0.1:") and server.port > 0
        assert module.Client(server.base).call("GET", "/health", quiet=True).status == 200
    assert not server.thread.is_alive()


def test_an_example_runs_as_a_script(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["update_arcs.py", str(tmp_path / "wiki")])
    runpy.run_path(str(EXAMPLES / "update_arcs.py"), run_name="__main__")
    printed = capsys.readouterr().out
    assert "Amended, the later note prevails" in printed and "After deleting the re-issue, the old report has no arc: True" in printed
    assert (tmp_path / "wiki" / "contracts" / "amendment-1-to-sa-2041.md").exists()
