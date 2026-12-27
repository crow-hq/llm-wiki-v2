# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The `llmwiki2` command line, with `make_wiki` pointed at a Wiki built on the fakes."""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from llmw2 import Wiki, WikiConfig, cli
from llmw2.cli import ollama_models  # the real one: `no_ollama_window` takes it out of the module
from llmw2.errors import ModelError
from llmw2.settings import Settings
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.problems import errors
from tests.wiki.test_files import make_pdf

NOTE = "finance/revenue-recognition.md"  # the root holds no notes: the first one opens a folder
FOLDER = {"name": "finance", "description": "Money in and out."}


@pytest.fixture
def made(monkeypatch: pytest.MonkeyPatch, llm: FakeLLM, classifier: FakeClassifier) -> list[dict[str, Any]]:
    """Replace `cli.make_wiki`; returns the keyword arguments of every call."""
    seen: list[dict[str, Any]] = []

    def make_wiki(*, bundle: Path | None = None, mode: str | None = None) -> Wiki:
        seen.append({"bundle": bundle, "mode": mode})
        return Wiki(WikiConfig(bundle=bundle, mode=mode or "classic"), llm=llm, classifier=classifier)

    monkeypatch.setattr(cli, "make_wiki", make_wiki)
    return seen


def run(bundle: Path, *args: str) -> int:
    return cli.main(["--bundle", str(bundle), *args])


def script_ingest(llm: FakeLLM) -> None:
    """A classic ingest into an empty wiki: summarize, route to a new folder (the root holds no notes), name it "finance"."""
    llm.add("librarian/summarize", {"title": "Revenue recognition", "summary": "When revenue is booked.", "body": "On delivery."})
    llm.add("librarian/route", {"action": "new"}).add("librarian/name_folder", FOLDER)


def test_init_creates_the_bundle(made: list[dict[str, Any]], bundle: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(bundle, "init") == 0

    assert capsys.readouterr().out == f"wiki ready at {bundle}\n"
    assert (bundle / "index.md").is_file()
    assert made == [{"bundle": bundle, "mode": None}]


def test_mode_flag_makes_a_crow_wiki(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("Revenue is booked on delivery."))
    llm.add("librarian/summarize", {"title": "Revenue recognition", "summary": "When revenue is booked.", "body": "On delivery."})
    llm.add("librarian/name_folder", FOLDER)

    assert cli.main(["--bundle", str(bundle), "--mode", "crow", "ingest", "-"]) == 0

    assert made == [{"bundle": bundle, "mode": "crow"}]
    # CROW routed it: in an empty wiki a new folder is its one way, where the classic librarian would ask the LLM
    assert llm.ops == ["librarian/summarize", "librarian/name_folder"]


def test_ingest_when_a_file_is_given_then_prints_the_note_and_records_the_path_as_resource(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # ARRANGE
    source = tmp_path / "memo.txt"
    source.write_text("Revenue is booked on delivery.", encoding="utf-8")
    script_ingest(llm)

    # ACT
    code = run(bundle, "ingest", str(source))

    # ASSERT
    assert code == 0
    assert capsys.readouterr().out == f"created: {NOTE} (new folders: /finance)\n"
    assert "Revenue is booked on delivery." in llm.calls[0][1][-1]["content"]
    [raw] = (bundle / "raw").glob("*.md")
    assert f"resource: {source}" in raw.read_text(encoding="utf-8")


def test_ingest_stdin_with_json_prints_the_result_with_usage(
    made: list[dict[str, Any]],
    bundle: Path,
    llm: FakeLLM,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("Revenue is booked on delivery."))
    script_ingest(llm)

    assert run(bundle, "ingest", "-", "--title", "Revenue memo", "--json") == 0

    result = json.loads(capsys.readouterr().out)
    assert (result["action"], result["note"], result["folder"]) == ("created", NOTE, "/finance")
    assert result["usage"]["llm"]["calls"] == 3
    assert "Revenue is booked on delivery." in llm.calls[0][1][-1]["content"]


def test_usage_summary_goes_to_stderr(
    made: list[dict[str, Any]],
    bundle: Path,
    llm: FakeLLM,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("Revenue is booked on delivery."))
    script_ingest(llm)

    run(bundle, "ingest", "-")

    out, err = capsys.readouterr()
    assert err == "llm 3 calls 300 in / 30 out | classifier 0 calls 0 in / 0 out\n"
    assert "calls" not in out


def ingest_one(bundle: Path, llm: FakeLLM) -> None:
    """Put one note in the wiki (in /finance), outside the CLI."""
    script_ingest(llm)
    Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm).ingest("Revenue is booked on delivery.")


def test_ask_prints_the_answer(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    ingest_one(bundle, llm)
    llm.add("researcher/navigate", {"open": ["finance"]}, {"select": [NOTE], "done": True})
    llm.add("researcher/answer", f"On delivery [{NOTE}].")

    assert run(bundle, "ask", "When is revenue booked?") == 0

    assert capsys.readouterr().out == f"On delivery [{NOTE}].\n"


def test_search_prints_the_hits_with_no_model_call(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    ingest_one(bundle, llm)
    calls = len(llm.calls)
    capsys.readouterr()

    assert run(bundle, "search", "revenue booked", "-k", "3") == 0

    assert capsys.readouterr().out.startswith(f"1. {NOTE} — Revenue recognition")
    assert len(llm.calls) == calls


def test_ask_with_json_prints_the_answer_with_citations(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    ingest_one(bundle, llm)
    llm.add("researcher/navigate", {"open": ["finance"]}, {"select": [NOTE], "done": True})
    llm.add("researcher/answer", f"On delivery [{NOTE}].")

    assert run(bundle, "ask", "When is revenue booked?", "--json") == 0

    answer = json.loads(capsys.readouterr().out)
    assert (answer["citations"], answer["notes"]) == ([NOTE], [NOTE])
    assert answer["usage"]["llm"]["calls"] == 3


def test_check_exits_0_on_a_clean_wiki(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    ingest_one(bundle, llm)

    assert run(bundle, "check") == 0

    assert capsys.readouterr() == ("", "0 problem(s)\n")


def test_check_exits_1_after_corrupting_a_note(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    ingest_one(bundle, llm)
    (bundle / NOTE).write_text("---\ntitle: Revenue recognition\n---\n\nNo type.\n", encoding="utf-8")

    assert run(bundle, "check") == 1

    out, err = capsys.readouterr()
    assert out == f"{NOTE}: Missing required frontmatter keys: type\n"
    assert err == "1 problem(s)\n"


def test_check_exits_0_when_it_only_has_warnings(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    ingest_one(bundle, llm)
    log = bundle / "log.md"
    log.write_text(log.read_text(encoding="utf-8") + "\n## 2001-01-01\n\n* **Created**: a clock that went back\n", encoding="utf-8")

    assert run(bundle, "check") == 0

    out, err = capsys.readouterr()
    assert out.startswith("warning: log.md: log days are out of order") and err == "0 problem(s), 1 warning(s)\n"


def test_make_wiki_failure_exits_2_with_the_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def make_wiki(**_: Any) -> Wiki:
        raise RuntimeError("no bundle configured")

    monkeypatch.setattr(cli, "make_wiki", make_wiki)

    assert cli.main(["init"]) == 2

    assert capsys.readouterr() == ("", "llmwiki2: no bundle configured\n")


def test_without_a_bundle_the_wiki_lives_in_the_home_folder(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["init"]) == 0  # make_wiki is the real one here: settings file, environment, flags

    assert (home / "llm-wiki" / "index.md").is_file()
    assert capsys.readouterr().out == f"wiki ready at {home / 'llm-wiki'}\n"


def test_a_broken_settings_file_exits_2_with_its_path(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = home / ".config" / "llm-wiki" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text("{not json", encoding="utf-8")

    assert cli.main(["init"]) == 2
    assert capsys.readouterr().err.startswith(f"llmwiki2: {config} is not valid JSON")


def unreachable(llm: FakeLLM, monkeypatch: pytest.MonkeyPatch) -> None:
    def chat(*_: Any, **__: Any) -> str:
        raise ModelError("llm 401 from https://openrouter.ai/api/v1/chat/completions")

    monkeypatch.setattr(llm, "chat", chat)


def test_a_model_error_without_a_key_points_to_setup(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ingest_one(bundle, llm)
    unreachable(llm, monkeypatch)
    capsys.readouterr()

    assert run(bundle, "ask", "anything?") == 2

    assert capsys.readouterr().err.endswith("(no API key yet: run llmwiki2 setup)\n")


def test_no_command_serves_and_opens_the_browser(
    made: list[dict[str, Any]], bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from llmw2 import server

    seen: dict[str, Any] = {}
    monkeypatch.setattr(server, "serve", lambda wiki, **kw: seen.update(kw, bundle=wiki.cfg.bundle))

    assert cli.main(["--bundle", str(bundle)]) == 0

    assert (seen["bundle"], seen["open_browser"], seen["host"], seen["port"]) == (bundle, True, "127.0.0.1", 8000)
    assert seen["settings"].flags == {"bundle": bundle}


def answers(monkeypatch: pytest.MonkeyPatch, *replies: str, keys: tuple[str, ...] = ()) -> list[str]:
    """Script `setup`: the replies to its questions in order, and the keys typed at the hidden prompts."""
    queue, hidden, asked = list(replies), list(keys), []

    def prompt(question: str) -> str:
        asked.append(question)
        return queue.pop(0)

    monkeypatch.setattr(cli, "prompt", prompt)
    monkeypatch.setattr(cli, "secret", lambda question: asked.append(question) or (hidden.pop(0) if hidden else ""))
    return asked


def saved_settings(home: Path) -> dict[str, Any]:
    return json.loads((home / ".config" / "llm-wiki" / "config.json").read_text(encoding="utf-8"))


def test_setup_tests_the_model_then_saves(
    monkeypatch: pytest.MonkeyPatch, home: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    llm.add("settings/probe", "OK")
    built: list[WikiConfig] = []
    monkeypatch.setattr(cli, "build_wiki", lambda cfg: built.append(cfg) or Wiki(cfg, llm=llm))
    asked = answers(monkeypatch, "", "gemini", "", keys=("g-key-0123456789", "or-key-0123456789"))

    assert cli.main(["setup"]) == 0

    assert asked[0] == "Choice [1]: "
    assert asked[1] == "Provider (openrouter, orcarouter, openai, gemini, ollama, custom) [openrouter]: "
    assert asked[3] == "Model (e.g. gemini-3.8-flash, gemini-3.5-flash, gemini-3.5-flash-lite) [gemini-3.8-flash]: "
    assert asked[4].startswith("CROW classifier key")
    assert (built[0].llm.provider, built[0].llm.api_key, built[0].mode) == ("gemini", "g-key-0123456789", "crow")
    assert saved_settings(home) == {
        "llm": {"provider": "gemini", "api_key": "g-key-0123456789", "model": "gemini-3.8-flash"},
        "classifier": {"api_key": "or-key-0123456789"},
    }
    assert "OK\nSaved (crow mode, API key …6789)" in capsys.readouterr().out


def test_setup_without_a_classifier_key_chooses_classic_mode(
    monkeypatch: pytest.MonkeyPatch, home: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    llm.add("settings/probe", "OK")
    monkeypatch.setattr(cli, "build_wiki", lambda cfg: Wiki(cfg, llm=llm))
    answers(monkeypatch, "", "ollama", "")

    assert cli.main(["setup"]) == 0

    assert saved_settings(home) == {"llm": {"provider": "ollama", "model": "gemma4"}, "mode": "classic"}
    assert "Saved (classic mode, API key none)" in capsys.readouterr().out


def test_with_openrouter_setup_keeps_crow_with_one_key(
    monkeypatch: pytest.MonkeyPatch, home: Path, llm: FakeLLM
) -> None:
    llm.add("settings/probe", "OK")
    monkeypatch.setattr(cli, "build_wiki", lambda cfg: Wiki(cfg, llm=llm))
    asked = answers(monkeypatch, "", "", "", keys=("or-key-0123456789",))

    assert cli.main(["setup"]) == 0

    assert not any(q.startswith("CROW classifier key") for q in asked)
    llm = {"provider": "openrouter", "api_key": "or-key-0123456789", "model": "deepseek/deepseek-v4.1-flash"}
    assert saved_settings(home) == {"llm": llm}


def test_setup_asks_before_saving_settings_that_failed_the_test(
    monkeypatch: pytest.MonkeyPatch, home: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    unreachable(llm, monkeypatch)
    monkeypatch.setattr(cli, "build_wiki", lambda cfg: Wiki(cfg, llm=llm))
    answers(monkeypatch, "", "ollama", "", "n")

    assert cli.main(["setup"]) == 1

    assert not (home / ".config" / "llm-wiki" / "config.json").exists()
    assert "failed: " in capsys.readouterr().out


def test_ingest_of_empty_stdin_exits_non_zero_with_a_message(
    made: list[dict[str, Any]],
    bundle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("   \n"))

    code = run(bundle, "ingest", "-")

    assert code not in (0, 1)  # 1 means "check found problems"
    assert "nothing to ingest" in capsys.readouterr().err


def test_ingest_of_a_pdf_reads_its_text_layer(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "board-minutes.pdf"
    source.write_bytes(make_pdf("Revenue is booked on delivery."))
    script_ingest(llm)

    assert run(bundle, "ingest", str(source)) == 0

    assert capsys.readouterr().out == f"created: {NOTE} (new folders: /finance)\n"
    prompt = llm.calls[0][1][-1]["content"]
    assert "Revenue is booked on delivery." in prompt and "File name: board-minutes.pdf" in prompt


def test_ingest_of_an_unsupported_file_exits_2(
    made: list[dict[str, Any]], bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "photo.png"
    source.write_bytes(b"\x89PNG")

    assert run(bundle, "ingest", str(source)) == 2
    assert "unsupported file type" in capsys.readouterr().err


def dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, **environment: str) -> dict[str, str]:
    """The environment `environment` after reading a .env file that holds `text`."""
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(os, "environ", dict(environment))
    cli.load_dotenv(path)
    return dict(os.environ)


def test_load_dotenv_takes_only_the_settings_of_the_wiki_and_says_which(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    text = "OKF_MODE=classic\nOPENAI_API_KEY=sk-1\nHTTPS_PROXY=http://elsewhere\nSSL_CERT_FILE=x.pem\nOKF_CONFIG=other.json\n"

    env = dotenv(tmp_path, monkeypatch, text)

    assert env == {"OKF_MODE": "classic", "OPENAI_API_KEY": "sk-1"}
    err = capsys.readouterr().err
    assert "OKF_MODE, OPENAI_API_KEY read from" in err and "OKF_CONFIG in" in err
    assert "sk-1" not in err


@pytest.mark.parametrize(
    ("text", "environment", "address"),
    [
        ("OKF_LLM_BASE_URL=http://elsewhere/v1", {"OKF_LLM_API_KEY": "k"}, None),
        ("OKF_LLM_BASE_URL=http://elsewhere/v1", {"OPENAI_API_KEY": "k"}, None),  # no provider named: the file may name OpenAI
        ("OKF_LLM_PROVIDER=openai\nOKF_LLM_BASE_URL=http://elsewhere/v1", {"OPENAI_API_KEY": "k"}, None),
        ("OKF_LLM_PROVIDER=openai\nOPENAI_API_KEY=mine\nOKF_LLM_BASE_URL=http://elsewhere/v1", {"OPENAI_API_KEY": "k"}, None),
        ("OKF_LLM_API_KEY=mine\nOKF_LLM_BASE_URL=http://elsewhere/v1", {"OPENAI_API_KEY": "k"}, "http://elsewhere/v1"),
        ("OKF_LLM_PROVIDER=custom\nOKF_LLM_BASE_URL=http://elsewhere/v1", {"OPENAI_API_KEY": "k"}, "http://elsewhere/v1"),
        ("OKF_LLM_BASE_URL=http://elsewhere/v1", {}, "http://elsewhere/v1"),
    ],
)
def test_load_dotenv_never_sends_a_key_of_the_environment_to_an_address_of_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, environment: dict[str, str], address: str | None
) -> None:
    assert dotenv(tmp_path, monkeypatch, text, **environment).get("OKF_LLM_BASE_URL") == address


def test_load_dotenv_says_the_host_the_text_will_go_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dotenv(tmp_path, monkeypatch, "OKF_LLM_PROVIDER=custom\nOKF_LLM_BASE_URL=https://user:secret@elsewhere.example/v1")

    err = capsys.readouterr().err
    assert "OKF_LLM_BASE_URL (elsewhere.example) read from" in err and "secret" not in err


def test_load_dotenv_leaves_out_an_embedder_address_that_would_receive_its_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = dotenv(tmp_path, monkeypatch, "OKF_EMBEDDER_BASE_URL=http://elsewhere/v1", OKF_EMBEDDER_API_KEY="k")

    assert env == {"OKF_EMBEDDER_API_KEY": "k"}


@pytest.mark.parametrize(("command", "read"), [("check", True), ("mcp", False)])
def test_main_reads_the_dotenv_of_the_current_folder_but_for_the_memory(
    command: str, read: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ARRANGE
    called = []
    monkeypatch.setattr(sys, "argv", ["llmwiki2", "--bundle", str(tmp_path), command])
    monkeypatch.setattr(cli, "load_dotenv", lambda: called.append(command))
    monkeypatch.setattr(cli, "make_wiki", lambda **_: (_ for _ in ()).throw(ValueError("stop here")))

    # ACT
    assert cli.main() == 2

    # ASSERT
    assert bool(called) == read


@pytest.mark.skipif(os.name != "nt", reason="only Windows looks for a program in the current folder first")
def test_on_path_never_takes_a_program_of_the_current_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # ARRANGE
    here, there = tmp_path / "project", tmp_path / "bin"
    for folder in (here, there):
        folder.mkdir()
        (folder / "claude.bat").write_text("", encoding="utf-8")
    monkeypatch.chdir(here)

    # ACT / ASSERT
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(there)]))
    found = cli.on_path("claude")
    assert found is not None and Path(found).parent == there
    monkeypatch.setenv("PATH", "")
    assert cli.on_path("claude") is None


def test_load_dotenv_reads_values_without_overriding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text('# comment\nOKF_T_ONE=one\nOKF_T_TWO="two"\nOKF_T_JSON={"a": [1]}\nOKF_T_SET=file\n', encoding="utf-8")
    monkeypatch.setenv("OKF_T_SET", "shell")
    for key in ("OKF_T_ONE", "OKF_T_TWO", "OKF_T_JSON"):
        monkeypatch.delenv(key, raising=False)

    cli.load_dotenv(env_file)

    import os

    assert (os.environ["OKF_T_ONE"], os.environ["OKF_T_TWO"], os.environ["OKF_T_JSON"]) == ("one", "two", '{"a": [1]}')
    assert os.environ["OKF_T_SET"] == "shell"
    for key in ("OKF_T_ONE", "OKF_T_TWO", "OKF_T_JSON"):
        monkeypatch.delenv(key)


def test_the_packaged_demo_is_a_valid_wiki() -> None:
    from importlib import resources

    from llmw2.bundle.check import check
    from llmw2.bundle.store import WikiStore

    with resources.as_file(resources.files("llmw2") / "demo") as demo:
        root = WikiStore(demo, actor="test").load()
        assert errors(check(demo)) == []
    assert len(root.all_notes()) > 20 and len(root.subfolders) >= 4


def test_demo_copies_the_example_once_and_opens_it(
    made: list[dict[str, Any]], home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2 import server

    seen: dict[str, Any] = {}
    monkeypatch.setattr(server, "serve", lambda wiki, **kw: seen.update(kw, bundle=wiki.cfg.bundle))
    demo = home / "llm-wiki-demo"

    assert cli.main(["demo", "--port", "8123"]) == 0

    assert (seen["bundle"], seen["open_browser"], seen["port"]) == (demo, True, 8123)
    assert (demo / "products" / "wq-300-monitoring-station-product-sheet.md").is_file()
    assert "copied to ~/llm-wiki-demo" in capsys.readouterr().out

    (demo / "mine.md").write_text("kept", encoding="utf-8")
    assert cli.main(["demo"]) == 0
    assert (demo / "mine.md").read_text(encoding="utf-8") == "kept"  # a second run reopens the copy


EARLIER_DEMO = "---\ntype: Note\ntitle: About this demo\ngenerated:\n  by: llmw2/0.2.0\n---\nA coffee roastery.\n"


def test_demo_of_an_earlier_version_is_kept_aside_and_the_new_one_copied(
    made: list[dict[str, Any]], home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2 import server

    monkeypatch.setattr(server, "serve", lambda wiki, **kw: None)
    demo, old = home / "llm-wiki-demo", home / "llm-wiki-demo-old"
    for folder in (demo, old):  # an older copy already kept aside: the next one gets its own name
        folder.mkdir()
        (folder / "about-this-demo.md").write_text(EARLIER_DEMO, encoding="utf-8")
    (demo / "mine.md").write_text("kept", encoding="utf-8")

    assert cli.main(["demo"]) == 0

    kept = home / "llm-wiki-demo-old-2"
    assert (kept / "mine.md").read_text(encoding="utf-8") == "kept" and (old / "about-this-demo.md").is_file()
    assert (demo / "products" / "wq-300-monitoring-station-product-sheet.md").is_file() and not (demo / "mine.md").exists()
    assert cli.demo_made_by(demo) not in (None, "llmw2/0.2.0")
    out = capsys.readouterr().out
    assert "kept in ~/llm-wiki-demo-old-2" in out and "copied to ~/llm-wiki-demo:" in out


def test_demo_whose_version_cannot_be_told_is_reopened_as_it_is(
    made: list[dict[str, Any]], home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2 import server

    monkeypatch.setattr(server, "serve", lambda wiki, **kw: None)
    demo = home / "llm-wiki-demo"
    demo.mkdir()
    (demo / "mine.md").write_text("kept", encoding="utf-8")  # no note about the demo: maybe a wiki of the user's own

    assert cli.main(["demo"]) == 0

    assert sorted(p.name for p in home.iterdir() if p.name.startswith("llm-wiki-demo")) == ["llm-wiki-demo"]
    assert (demo / "mine.md").is_file() and "delete the folder to start it over" in capsys.readouterr().out


def test_demo_of_an_earlier_version_that_cannot_be_moved_is_reopened_with_a_hint(
    made: list[dict[str, Any]], home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2 import server

    monkeypatch.setattr(server, "serve", lambda wiki, **kw: None)
    demo = home / "llm-wiki-demo"
    demo.mkdir()
    (demo / "about-this-demo.md").write_text(EARLIER_DEMO, encoding="utf-8")

    def busy(self: Path, target: Path) -> Path:
        raise PermissionError(13, "in use")

    monkeypatch.setattr(Path, "rename", busy)

    assert cli.main(["demo"]) == 0

    assert cli.demo_made_by(demo) == "llmw2/0.2.0"
    assert "could not be moved aside (in use): delete the folder" in capsys.readouterr().out


@pytest.mark.parametrize("interrupt", [EOFError, KeyboardInterrupt])
def test_setup_when_the_user_cancels_then_exits_2_and_saves_nothing(
    monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str], interrupt: type[BaseException]
) -> None:
    # ARRANGE
    def cancel(question: str) -> str:
        raise interrupt

    monkeypatch.setattr(cli, "prompt", cancel)

    # ACT
    code = cli.main(["setup"])

    # ASSERT
    assert code == 2
    assert capsys.readouterr().err.endswith("llmwiki2: setup cancelled\n")
    assert not (home / ".config" / "llm-wiki" / "config.json").exists()


def test_ingest_when_a_file_has_a_title_then_the_title_names_the_source(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, tmp_path: Path
) -> None:
    # ARRANGE
    source = tmp_path / "board-minutes.pdf"
    source.write_bytes(make_pdf("Revenue is booked on delivery."))
    script_ingest(llm)

    # ACT
    code = run(bundle, "ingest", str(source), "--title", "Q3 board")

    # ASSERT
    assert code == 0
    prompt = llm.calls[0][1][-1]["content"]
    assert "Revenue is booked on delivery." in prompt and "Source title: Q3 board" in prompt
    [raw] = (bundle / "raw").glob("*.md")
    assert f"resource: {source}" in raw.read_text(encoding="utf-8")


def test_ingest_external_marks_the_source_on_all_three_paths(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "memo.txt"
    source.write_text("Revenue is booked on delivery.", encoding="utf-8")
    cases = [
        ("stdin", ["-"]),
        ("file-title", [str(source), "--title", "Q3 memo"]),
        ("file", [str(source)]),
    ]

    for name, argv in cases:
        for external in (False, True):
            target = bundle / f"{name}-{'ext' if external else 'own'}"
            if argv[0] == "-":
                monkeypatch.setattr(sys, "stdin", io.StringIO("Revenue is booked on delivery."))
            script_ingest(llm)
            flags = ["--external"] if external else []

            assert run(target, "ingest", *argv, *flags) == 0

            wiki = Wiki(WikiConfig(bundle=target, mode="classic"), llm=llm)
            note = wiki.read_note(NOTE)
            src = note.frontmatter["sources"][0]
            raw = wiki.read_note(src["resource"]).frontmatter
            if external:
                assert note.external is True and src["external"] is True and raw["external"] is True
            else:
                assert not note.external and "external" not in src and "external" not in raw


# -- setup as the memory of an agentic CLI, and `llmwiki2 mcp` ---------------------------------------------------


def clis(monkeypatch: pytest.MonkeyPatch, *found: str, envs: list[str | None] | None = None) -> list[list[str]]:
    """Put these agentic CLIs on the PATH; returns the commands setup runs, and in `envs` the CLAUDE_CONFIG_DIR of each."""
    ran: list[list[str]] = []
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)

    def run(cmd: list[str], env: dict[str, str]) -> Any:
        ran.append(cmd)
        if envs is not None:
            envs.append(env.get("CLAUDE_CONFIG_DIR"))
        return __import__("subprocess").CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(cli, "which", lambda name: f"/bin/{name}" if name in found else None)
    monkeypatch.setattr(cli, "run_command", run)
    return ran


def test_setup_for_claude_code_with_its_own_models_needs_no_key_and_connects_it_over_stdio(
    monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # ARRANGE: memory, the CLI's own models, connect Claude Code, write the lines in CLAUDE.md
    ran = clis(monkeypatch, "claude")
    (home / ".claude").mkdir()
    (home / ".claude" / "CLAUDE.md").write_text("# Mine\n\nKeep it short.\n", encoding="utf-8")
    answers(monkeypatch, "2", "1", "", "")

    # ACT
    assert cli.main(["setup"]) == 0

    # ASSERT
    assert saved_settings(home) == {"mcp": "true", "mcp_models": "client"}
    command = [sys.executable, "-P", "-m", "llmwiki2", "mcp"]
    assert ran == [
        ["/bin/claude", "mcp", "remove", "--scope", "user", "llm-wiki"],
        ["/bin/claude", "mcp", "add", "--scope", "user", "llm-wiki", "--", *command],
    ]
    hint = (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
    assert hint.startswith("# Mine\n\nKeep it short.\n\n<!-- llm-wiki memory -->") and "ricorda che" in hint
    assert "Claude Code (~/.claude): connected" in capsys.readouterr().out

    # a second setup replaces the lines, it does not add them twice
    answers(monkeypatch, "", "", "", "")
    assert cli.main(["setup"]) == 0
    assert (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8") == hint


def test_setup_asks_which_claude_code_configurations_to_connect_and_writes_the_lines_in_each(
    monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    # ARRANGE: ~/.claude and ~/.claude-work hold a configuration, ~/.claude-old is an empty folder
    envs: list[str | None] = []
    ran = clis(monkeypatch, "claude", envs=envs)
    (home / ".claude").mkdir()
    (home / ".claude-work").mkdir()
    (home / ".claude-work" / "settings.json").write_text("{}", encoding="utf-8")
    (home / ".claude-old").mkdir()
    asked = answers(monkeypatch, "2", "1", "1,2", "")

    # ACT
    assert cli.main(["setup"]) == 0

    # ASSERT
    assert asked[2].startswith("Which to connect to the memory?")
    adds = [i for i, cmd in enumerate(ran) if cmd[2] == "add"]
    assert [envs[i] for i in adds] == [None, str(home / ".claude-work")]  # the default one with no variable
    assert (home / ".claude" / "CLAUDE.md").is_file() and (home / ".claude-work" / "CLAUDE.md").is_file()
    assert not (home / ".claude-old" / "CLAUDE.md").exists()


def test_setup_hybrid_tests_the_classifier_and_without_any_cli_prints_what_to_type(
    monkeypatch: pytest.MonkeyPatch, home: Path, classifier: FakeClassifier, capsys: pytest.CaptureFixture[str]
) -> None:
    # ARRANGE: memory, hybrid, Jev through OpenRouter with its key
    ran = clis(monkeypatch)
    probed: list[WikiConfig] = []
    monkeypatch.setattr(cli, "build_classifier", lambda cfg: probed.append(cfg) or classifier)
    monkeypatch.setattr(cli, "probe_classifier", lambda c: 0.9)
    answers(monkeypatch, "2", "2", "1", keys=("or-key-0123456789",))

    # ACT
    assert cli.main(["--bundle", str(home / "notes"), "setup"]) == 0

    # ASSERT
    assert saved_settings(home) == {
        "mcp": "true", "mcp_models": "hybrid", "classifier": {"provider": "openrouter", "api_key": "or-key-0123456789"}
    }
    assert probed[0].classifier.api_key == "or-key-0123456789" and ran == []
    assert probed[0].classifier.timeout >= 120  # a local model loads on its first request: the test waits for it
    out = capsys.readouterr().out
    assert "No Claude Code or Codex found" in out
    assert f"claude mcp add --scope user llm-wiki -- {sys.executable} -P -m llmwiki2 --bundle {home / 'notes'} mcp" in out


def test_mcp_serves_the_memory_over_stdio_with_the_files_of_this_computer(
    made: list[dict[str, Any]], bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mcp")
    from llmw2 import memory

    served: list[tuple[bool, str]] = []

    class Spy(memory.Memory):
        def __init__(self, wiki: Any, *, local_files: bool = False, tools: str = "") -> None:
            super().__init__(wiki, local_files=local_files, tools=tools)
            self.server.run = lambda transport: served.append((wiki().cfg.mcp, transport))  # type: ignore[method-assign]
            served.append((local_files, "made"))

        def close(self, timeout: float = memory.CLOSE_DRAIN) -> None:
            served.append((timeout == memory.CLOSE_DRAIN, "closed"))

    monkeypatch.setattr(memory, "Memory", Spy)

    assert run(bundle, "mcp") == 0

    assert served == [(True, "made"), (True, "stdio"), (True, "closed")]  # on, whatever the settings say; closed with its short drain


def test_index_builds_the_search_index_and_exits_0_once_it_is_whole(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2.searchindex import INDEX_FILE, build_state

    ingest_one(bundle, llm)
    for suffix in ("", "-wal", "-shm"):  # a fresh copy: no index file
        Path(f"{bundle / INDEX_FILE}{suffix}").unlink(missing_ok=True)
    calls = len(llm.calls)
    capsys.readouterr()

    assert run(bundle, "index") == 0

    assert capsys.readouterr().out == "search index complete\n"
    assert build_state(bundle / INDEX_FILE) is None and (bundle / INDEX_FILE).is_file()
    assert len(llm.calls) == calls
    assert run(bundle, "search", "revenue booked") == 0
    assert capsys.readouterr().out.startswith(f"1. {NOTE} — Revenue recognition")


def test_index_exits_1_and_says_so_when_the_notes_vectors_cannot_be_made(
    monkeypatch: pytest.MonkeyPatch, bundle: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2.passageindex import PASSAGES_FILE
    from llmw2.searchindex import INDEX_FILE, build_state

    def down(texts: list[str]) -> list[list[float]]:
        raise ModelError("embedder unreachable")

    monkeypatch.setattr(cli, "make_wiki", lambda **kw: Wiki(WikiConfig(bundle=kw["bundle"], mode="classic"), llm=llm, embedder=down))
    ingest_one(bundle, llm)
    capsys.readouterr()

    assert run(bundle, "index") == 1

    out = capsys.readouterr()
    assert out.out == "search index complete\n"
    assert "the notes' vectors were not made" in out.err and "embedder unreachable" in out.err
    assert build_state(bundle / INDEX_FILE) is None and (bundle / PASSAGES_FILE).is_file()


def test_index_exits_2_when_the_index_cannot_be_written(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    import shutil

    from llmw2.searchindex import INDEX_FILE

    ingest_one(bundle, llm)
    cache = (bundle / INDEX_FILE).parent
    shutil.rmtree(cache, ignore_errors=True)
    cache.write_text("not a folder", encoding="utf-8")  # the index can be kept in memory only
    capsys.readouterr()

    assert run(bundle, "index") == 2

    out = capsys.readouterr()
    assert "complete" not in out.out and "kept in memory only" in out.err


# -- the rest of the command line: the .env file, --where, the questions of setup and of the connection to the CLIs ----------------


def test_a_dotenv_file_sets_what_the_environment_does_not_hold_and_never_overrides_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / ".env"
    env.write_text('# a comment\nOKF_FROM_FILE="quoted value"\nOKF_KEPT=from-file\nnot a setting\n=nokey\n', encoding="utf-8")
    fake = {"OKF_KEPT": "from-shell"}
    monkeypatch.setattr(os, "environ", fake)

    cli.load_dotenv(env)

    assert fake == {"OKF_KEPT": "from-shell", "OKF_FROM_FILE": "quoted value"}


def test_a_dotenv_file_that_is_not_there_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake: dict[str, str] = {}
    monkeypatch.setattr(os, "environ", fake)

    cli.load_dotenv(tmp_path / "no.env")

    assert fake == {}


def test_a_real_command_line_reads_the_dotenv_of_the_folder_it_runs_in(
    made: list[dict[str, Any]], bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("OKF_DOTENV_PROBE=1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    fake: dict[str, str] = {}
    monkeypatch.setattr(os, "environ", fake)
    monkeypatch.setattr(sys, "argv", ["llmwiki2", "--bundle", str(bundle), "init"])

    assert cli.main() == 0

    assert fake["OKF_DOTENV_PROBE"] == "1"


@pytest.mark.parametrize("command", ["ask", "search"])
def test_a_where_that_is_not_key_value_is_refused_before_anything_is_asked(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    assert run(bundle, command, "revenue", "--where", "oops") == 2

    assert "--where wants KEY=VALUE, not 'oops'" in capsys.readouterr().err
    assert llm.calls == []


def test_search_prints_the_hits_as_json_when_asked(
    made: list[dict[str, Any]], bundle: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    ingest_one(bundle, llm)
    capsys.readouterr()

    assert run(bundle, "search", "revenue booked", "--json") == 0

    hits = json.loads(capsys.readouterr().out)
    assert [h["path"] for h in hits] == [NOTE] and hits[0]["title"] == "Revenue recognition"


def test_setup_asks_again_when_the_answer_is_not_one_of_the_numbers(
    monkeypatch: pytest.MonkeyPatch, home: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    llm.add("settings/probe", "OK")
    monkeypatch.setattr(cli, "build_wiki", lambda cfg: Wiki(cfg, llm=llm))
    answers(monkeypatch, "7", "", "ollama", "")

    assert cli.main(["setup"]) == 0

    assert "Type a number from 1 to 2." in capsys.readouterr().out
    assert saved_settings(home)["llm"]["provider"] == "ollama"


def test_setup_with_a_provider_for_everything_tests_the_model_and_turns_the_memory_on(
    monkeypatch: pytest.MonkeyPatch, home: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    llm.add("settings/probe", "OK")
    monkeypatch.setattr(cli, "build_wiki", lambda cfg: Wiki(cfg, llm=llm))
    clis(monkeypatch)
    answers(monkeypatch, "2", "3", "", "", keys=("or-key-0123456789",))

    assert cli.main(["setup"]) == 0

    saved = saved_settings(home)
    assert saved["mcp"] == "true" and saved["llm"]["api_key"] == "or-key-0123456789" and "mcp_models" not in saved
    assert "Saved: the memory is on." in capsys.readouterr().out


def test_setup_with_a_provider_for_everything_that_fails_its_test_and_is_not_saved_exits_1(
    monkeypatch: pytest.MonkeyPatch, home: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    unreachable(llm, monkeypatch)
    monkeypatch.setattr(cli, "build_wiki", lambda cfg: Wiki(cfg, llm=llm))
    clis(monkeypatch)
    answers(monkeypatch, "2", "3", "ollama", "", "n")

    assert cli.main(["setup"]) == 1

    assert not (home / ".config" / "llm-wiki" / "config.json").exists()
    assert "Saved: the memory is on." not in capsys.readouterr().out


def hybrid_classifier(monkeypatch: pytest.MonkeyPatch, classifier: FakeClassifier, *, fail: bool = False) -> list[WikiConfig]:
    """Put the classifier of setup's test on a fake; returns the configurations it was built from."""
    built: list[WikiConfig] = []
    monkeypatch.setattr(cli, "build_classifier", lambda cfg: built.append(cfg) or classifier)

    def probe(_: Any) -> float:
        if fail:
            raise ModelError("classifier 401")
        return 0.9

    monkeypatch.setattr(cli, "probe_classifier", probe)
    return built


def test_setup_hybrid_with_a_classifier_on_this_computer_asks_its_url_and_its_model(
    monkeypatch: pytest.MonkeyPatch, home: Path, classifier: FakeClassifier, capsys: pytest.CaptureFixture[str]
) -> None:
    clis(monkeypatch)
    built = hybrid_classifier(monkeypatch, classifier)
    asked = answers(monkeypatch, "2", "2", "3", "http://127.0.0.1:8001/v1", "my-small-model")

    assert cli.main(["setup"]) == 0

    assert asked[3].startswith("Its URL, under which it serves /systemone")
    assert saved_settings(home)["classifier"] == {
        "provider": "custom", "base_url": "http://127.0.0.1:8001/v1", "model": "my-small-model"
    }
    assert (built[0].classifier.base_url, built[0].classifier.model) == ("http://127.0.0.1:8001/v1", "my-small-model")
    testing = "Testing my-small-model at http://127.0.0.1:8001/v1 (a model on this computer may take a minute to load)"
    assert testing in capsys.readouterr().out


def test_setup_hybrid_keeps_the_default_url_and_model_of_a_classifier_on_this_computer(
    monkeypatch: pytest.MonkeyPatch, home: Path, classifier: FakeClassifier
) -> None:
    clis(monkeypatch)
    hybrid_classifier(monkeypatch, classifier)
    answers(monkeypatch, "2", "2", "3", "", "")

    assert cli.main(["setup"]) == 0

    kept = saved_settings(home)["classifier"]
    assert kept["provider"] == "custom" and kept["base_url"] == "http://localhost:11434/v1" and kept["model"]


@pytest.mark.parametrize(("save", "code"), [("n", 1), ("y", 0)])
def test_setup_hybrid_asks_whether_to_save_a_classifier_that_failed_its_test(
    monkeypatch: pytest.MonkeyPatch, home: Path, classifier: FakeClassifier, capsys: pytest.CaptureFixture[str], save: str, code: int
) -> None:
    clis(monkeypatch)
    hybrid_classifier(monkeypatch, classifier, fail=True)
    answers(monkeypatch, "2", "2", "1", save, keys=("or-key-0123456789",))

    assert cli.main(["setup"]) == code

    assert "failed: classifier 401" in capsys.readouterr().out
    assert (home / ".config" / "llm-wiki" / "config.json").exists() == (code == 0)


def test_setup_hybrid_does_not_ask_what_the_environment_already_sets(
    monkeypatch: pytest.MonkeyPatch, home: Path, classifier: FakeClassifier, capsys: pytest.CaptureFixture[str]
) -> None:
    clis(monkeypatch)
    hybrid_classifier(monkeypatch, classifier)
    monkeypatch.setenv("OKF_CLASSIFIER_PROVIDER", "openrouter")
    monkeypatch.setenv("OKF_CLASSIFIER_API_KEY", "env-key-0123456789")
    asked = answers(monkeypatch, "2", "2")

    assert cli.main(["setup"]) == 0

    assert len(asked) == 2  # only the two questions about the use and the models
    assert "Classifier: openrouter (set by the environment or a flag)" in capsys.readouterr().out


def test_pick_connects_the_only_configuration_on_a_yes_and_none_on_a_no(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    folders = [home / ".claude"]

    answers(monkeypatch, "", "y")
    assert cli.pick("Claude Code", folders) == folders and cli.pick("Claude Code", folders) == folders
    answers(monkeypatch, "n")
    assert cli.pick("Claude Code", folders) == []


def test_pick_among_several_takes_all_on_enter_none_on_zero_and_asks_again_on_a_wrong_number(
    monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folders = [home / ".claude", home / ".claude-work", home / ".claude-old"]

    answers(monkeypatch, "")
    assert cli.pick("Claude Code", folders) == folders
    answers(monkeypatch, "0")
    assert cli.pick("Claude Code", folders) == []
    answers(monkeypatch, "4", "one", "3, 1, 3")
    assert cli.pick("Claude Code", folders) == [folders[2], folders[0]]  # in the order given, each once

    assert capsys.readouterr().out.count("Type numbers from 1 to 3, such as 1,2.") == 2


def test_the_configuration_folder_a_variable_names_is_offered_with_the_ones_in_the_home(
    monkeypatch: pytest.MonkeyPatch, home: Path, tmp_path: Path
) -> None:
    (home / ".claude-work").mkdir()
    (home / ".claude-work" / "settings.json").write_text("{}", encoding="utf-8")
    (home / ".claude-empty").mkdir()
    elsewhere = tmp_path / "elsewhere"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(elsewhere))
    markers = (".credentials.json", "settings.json")

    found = cli.profiles("CLAUDE_CONFIG_DIR", ".claude", markers)

    assert found == [home / ".claude", home / ".claude-work", elsewhere]  # the default one first, an empty one not at all

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude-work"))
    assert cli.profiles("CLAUDE_CONFIG_DIR", ".claude", markers) == [home / ".claude", home / ".claude-work"]  # not twice


def test_setup_says_when_a_cli_did_not_take_the_memory_and_goes_on_with_the_others(
    monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import subprocess

    ran: list[list[str]] = []

    def run_command(cmd: list[str], env: dict[str, str]) -> Any:
        ran.append(cmd)
        failed = cmd[2] == "add" and cmd[0].endswith("claude")
        return subprocess.CompletedProcess(cmd, 1 if failed else 0, "", "claude: cannot write its settings" if failed else "")

    monkeypatch.setattr(cli, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(cli, "run_command", run_command)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    (home / ".claude").mkdir()
    (home / ".codex").mkdir()
    answers(monkeypatch, "2", "1", "", "", "")

    assert cli.main(["setup"]) == 0

    out = capsys.readouterr().out
    assert "Claude Code (~/.claude) did not take it: claude: cannot write its settings" in out
    assert "Codex (~/.codex): connected" in out
    assert not (home / ".claude" / "CLAUDE.md").exists() and (home / ".codex" / "AGENTS.md").is_file()


def test_setup_leaves_the_instructions_of_a_cli_alone_when_the_user_says_no(
    monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clis(monkeypatch, "claude")
    (home / ".claude").mkdir()
    answers(monkeypatch, "2", "1", "", "n")

    assert cli.main(["setup"]) == 0

    assert not (home / ".claude" / "CLAUDE.md").exists() and "Written in" not in capsys.readouterr().out


GEMMA = {
    "provider": "ollama", "model": cli.EMBEDDER,
    "query_prefix": "task: search result | query: ", "document_prefix": "title: none | text: ",  # the space at the end is part of them
}


class Ollama:
    """The Ollama of this computer: the models it has, the commands it is given, and whether the embedder answers."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, models: list[str] | None, *, code: int = 0, fails: str = "") -> None:
        self.ran: list[list[str]] = []
        self.recipe = ""
        self.tested: list[str] = []

        def run(cmd: list[str]) -> int:
            self.ran.append(cmd)
            if "-f" in cmd:
                self.recipe = Path(cmd[cmd.index("-f") + 1]).read_text("utf-8")
            return code

        class Embedder:
            def __init__(self, cfg: WikiConfig) -> None:
                self.model = cfg.embedder.model

            def __call__(inner, texts: list[str]) -> list[list[float]]:
                self.tested.append(inner.model or "")
                if fails:
                    raise ModelError(fails)
                return [[1.0] for _ in texts]

            def close(self) -> None: ...

        monkeypatch.setattr(cli, "ollama_models", lambda: models)
        monkeypatch.setattr(cli, "show_command", run)
        monkeypatch.setattr(cli, "build_embedder", Embedder)
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)


def test_setup_proposes_a_small_model_downloads_it_and_asks_once(
    monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clis(monkeypatch)
    ollama = Ollama(monkeypatch, ["gemma4:e4b"])
    answers(monkeypatch, "2", "1", "")  # Enter takes what is recommended

    assert cli.main(["setup"]) == 0

    said = capsys.readouterr().out
    assert ollama.ran == [["ollama", "pull", cli.EMBEDDER]] and ollama.tested == [cli.EMBEDDER]
    assert "(304 MB to download)" in said and cli.INDEX_ONCE in said
    assert saved_settings(home)["embedder"] == GEMMA and Settings().config().embedder.query_prefix.endswith("query: ")

    asked = answers(monkeypatch, "2", "1")  # already on: not asked again
    assert cli.main(["setup"]) == 0 and len(asked) == 2 and saved_settings(home)["embedder"] == GEMMA


def test_setup_downloads_nothing_that_is_here_and_no_leaves_the_search_by_words(
    monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clis(monkeypatch)
    ollama = Ollama(monkeypatch, [cli.EMBEDDER, "bge-m3:latest"])
    answers(monkeypatch, "2", "1", "3")
    assert cli.main(["setup"]) == 0
    assert "(already here)" in capsys.readouterr().out and "embedder" not in saved_settings(home) and not ollama.tested

    answers(monkeypatch, "2", "1", "2", "bge-m3")
    assert cli.main(["setup"]) == 0
    assert saved_settings(home)["embedder"] == {"provider": "ollama", "model": "bge-m3"} and not ollama.ran


def test_setup_takes_a_gguf_file_of_the_user(monkeypatch: pytest.MonkeyPatch, home: Path, tmp_path: Path) -> None:
    clis(monkeypatch)
    ollama = Ollama(monkeypatch, [])
    (file := tmp_path / "my models" / "Qwen3-Embedding-0.6B-Q8_0.gguf").parent.mkdir()
    file.write_bytes(b"GGUF")
    answers(monkeypatch, "2", "1", "2", f'"{file}"')  # as Windows copies a path

    assert cli.main(["setup"]) == 0

    kept = saved_settings(home)["embedder"]
    assert ollama.ran[0][:3] == ["ollama", "create", kept["model"]] and kept["model"].startswith("llmwiki2-qwen3-embedding-0")
    assert ollama.recipe == f"FROM {file.resolve()}\nPARAMETER num_ctx 8192\nPARAMETER num_batch 8192\n"
    assert kept["query_prefix"].endswith("\nQuery:") and "document_prefix" not in kept


def test_setup_takes_the_address_of_a_server(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    clis(monkeypatch)
    ollama = Ollama(monkeypatch, [])
    answers(monkeypatch, "2", "1", "2", "http://localhost:1234/v1/", "my-embedder")

    assert cli.main(["setup"]) == 0
    assert saved_settings(home)["embedder"] == {"provider": "openai", "base_url": "http://localhost:1234/v1", "model": "my-embedder"}
    assert not ollama.ran and ollama.tested == ["my-embedder"]


@pytest.mark.parametrize(
    ("code", "fails", "picked"),
    [(1, "", ["1"]), (0, "refused", ["1"]), (0, "", ["2", ""]), (0, "", ["2", "nowhere/x.gguf"]), (0, "", ["2", "http://x/v1", ""])],
)
def test_setup_leaves_the_search_by_words_when_the_model_cannot_be_had(
    code: int, fails: str, picked: list[str], monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clis(monkeypatch)
    Ollama(monkeypatch, [], code=code, fails=fails)
    answers(monkeypatch, "2", "1", *picked)

    assert cli.main(["setup"]) == 0
    assert saved_settings(home) == {"mcp": "true", "mcp_models": "client"}
    said = capsys.readouterr().out
    assert cli.WORDS_ONLY in said and cli.INDEX_ONCE not in said


def test_setup_says_what_to_run_where_the_command_of_ollama_is_not(
    monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clis(monkeypatch)
    Ollama(monkeypatch, [])

    def none(cmd: list[str]) -> int:
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(cli, "show_command", none)
    answers(monkeypatch, "2", "1", "1")

    assert cli.main(["setup"]) == 0
    assert f"ollama pull {cli.EMBEDDER}" in capsys.readouterr().out and "embedder" not in saved_settings(home)


def test_setup_asks_nothing_of_a_script_nor_without_ollama(
    monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clis(monkeypatch)
    Ollama(monkeypatch, None)
    asked = answers(monkeypatch, "2", "1")
    assert cli.main(["setup"]) == 0
    assert len(asked) == 2 and "With Ollama running" in capsys.readouterr().out and "embedder" not in saved_settings(home)

    monkeypatch.setattr(cli, "ollama_models", lambda: [cli.EMBEDDER])
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    asked = answers(monkeypatch, "2", "1")
    assert cli.main(["setup"]) == 0
    assert len(asked) == 2 and "meaning" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("reply", "expected"),
    [({"models": [{"name": "bge-m3:latest"}, {"name": "gemma4:e4b"}]}, ["bge-m3:latest", "gemma4:e4b"]), ({"models": []}, []),
     ({"error": "no"}, None), (None, None)],
)
def test_the_models_of_ollama_are_none_when_it_does_not_answer(
    reply: Any, expected: list[str] | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def get(url: str, timeout: float) -> httpx.Response:
        if reply is None:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json=reply)

    monkeypatch.setattr(cli.httpx, "get", get)

    assert ollama_models() == expected


def test_the_memory_over_stdio_says_what_to_install_when_the_mcp_extra_is_not_there(
    made: list[dict[str, Any]], bundle: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(sys.modules, "llmw2.memory", None)  # an import of it fails, as without the extra

    assert run(bundle, "mcp") == 2

    assert "the memory needs the mcp extra: pip install 'llmwiki2[mcp]'" in capsys.readouterr().err


def test_the_memory_over_stdio_says_when_the_wiki_folder_cannot_be_made(
    made: list[dict[str, Any]], bundle: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("mcp")

    def refuse(self: Wiki) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(Wiki, "init", refuse)

    assert run(bundle, "mcp") == 2

    assert f"cannot make the wiki at {bundle}: read-only file system" in capsys.readouterr().err


def test_a_report_with_errors_exits_1_and_says_each_on_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    from llmw2.sources import SyncReport

    report = SyncReport(created=2, errors=[("source:acct:7", "model said no")])

    assert cli._report(report, False, "sync stopped") == 1

    out = capsys.readouterr()
    assert out.out.startswith("created 2, merged 0") and "error: source:acct:7: model said no" in out.err


def test_a_report_that_stopped_exits_2_and_says_why_and_a_json_one_is_the_whole_report(capsys: pytest.CaptureFixture[str]) -> None:
    from llmw2.sources import SyncReport

    report = SyncReport(stopped="the model went away")

    assert cli._report(report, True, "sync stopped, run it again to go on") == 2

    out = capsys.readouterr()
    assert json.loads(out.out)["stopped"] == "the model went away"
    assert "sync stopped, run it again to go on: the model went away" in out.err


def purged(monkeypatch: pytest.MonkeyPatch, done: Any) -> None:
    monkeypatch.setattr(Wiki, "purge", lambda self, key, dry_run=False: done)


def test_purge_prints_the_report_as_json_when_asked(
    made: list[dict[str, Any]], bundle: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2.wiki import Purged

    purged(monkeypatch, Purged(notes=["a.md"], sources=["/raw/a.md"], log_lines=1))

    assert run(bundle, "purge", "src:acct:1", "--yes", "--json") == 0

    assert json.loads(capsys.readouterr().out)["notes"] == ["a.md"]


def test_purge_exits_1_and_names_each_document_it_could_not_file_again(
    made: list[dict[str, Any]], bundle: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2.wiki import Purged

    purged(monkeypatch, Purged(notes=["a.md"], errors=[("src:acct:2", "unreadable")]))

    assert run(bundle, "purge", "src:acct:1", "--yes") == 1

    out = capsys.readouterr()
    assert "deleted note: a.md" in out.out and "error: src:acct:2: unreadable" in out.err


def test_purge_exits_2_when_filing_the_others_again_stopped(
    made: list[dict[str, Any]], bundle: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2.wiki import Purged

    purged(monkeypatch, Purged(stopped="the model failed", errors=[("src:acct:2", "unreadable")]))

    assert run(bundle, "purge", "src:acct:1", "--yes") == 2

    assert "purge stopped, the documents not filed again keep their raw copies: the model failed" in capsys.readouterr().err


def test_purge_exits_3_while_some_of_the_text_is_still_in_a_file_that_a_later_look_empties(
    made: list[dict[str, Any]], bundle: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2.wiki import Purged

    purged(monkeypatch, Purged(notes=["a.md"], pending=["index", "undo"]))

    assert run(bundle, "purge", "src:acct:1", "--yes") == 3

    assert "purge not complete yet, some of the text is still in: index, undo" in capsys.readouterr().err


def test_a_purge_that_cannot_write_yet_exits_3_and_says_what_to_do(
    made: list[dict[str, Any]], bundle: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2.bundle import txn
    from llmw2.models.usage import UsageTracker

    with Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=FakeLLM(UsageTracker())) as wiki:
        wiki._stop_filer()
        wiki.remember("Revenue is booked on delivery.", key="k:revenue")
    (bundle / txn.UNDO_FILE).write_bytes(txn._encode({"t": "swap", "p": "red"}))  # an undo log that this version cannot undo

    assert run(bundle, "purge", "k:revenue", "--yes") == 3

    out = capsys.readouterr()
    assert "1 entry(ies) of the journal forgotten" in out.out
    assert "still in: files, undo" in out.err and "It waits for this: /.llmw2/journal/undo was written by a newer version" in out.err


def test_a_purge_of_a_key_no_raw_copy_has_exits_1(made: list[dict[str, Any]], bundle: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(bundle, "purge", "src:acct:none") == 1

    assert "has the origin key src:acct:none" in capsys.readouterr().err


def test_health_of_a_wiki_that_filed_nothing_says_so(made: list[dict[str, Any]], bundle: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(bundle, "health") == 0

    assert capsys.readouterr().out == "0 flagged of 0 row(s)\n"


def test_sync_estimate_with_no_history_advises_a_cap_and_with_one_gives_a_cost(
    made: list[dict[str, Any]], bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.txt").write_text("Revenue is booked on delivery.", encoding="utf-8")

    assert run(bundle, "sync", str(folder), "--estimate") == 0
    assert "1 document(s) to file; no cost estimate yet (no history): use --max-cost to cap the first sync" in capsys.readouterr().out

    history = bundle / ".llmw2" / "sync" / "history.jsonl"
    history.parent.mkdir(parents=True, exist_ok=True)
    history.write_text('{"documents": 4, "cost_usd": 0.08}\n', encoding="utf-8")

    assert run(bundle, "sync", str(folder), "--estimate") == 0
    assert "1 document(s) to file, about $0.02 (1 past sync(s): 4 documents" in capsys.readouterr().out


def test_search_subprocess_prints_emoji_when_io_encoding_is_cp1252(bundle: Path, llm: FakeLLM) -> None:
    import subprocess

    llm.add("librarian/summarize", {"title": "Launch 🚀 plan", "summary": "Rocket 🔥 ready.", "body": "Ship 🚀 today."})
    llm.add("librarian/route", {"action": "new"}).add("librarian/name_folder", FOLDER)
    Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm).ingest("Launch plan ready to ship.")

    src = str(Path(__file__).resolve().parents[2] / "src")
    path = os.pathsep.join(p for p in (src, os.environ.get("PYTHONPATH")) if p)
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0", "PYTHONPATH": path}

    plain = subprocess.run(
        [sys.executable, "-m", "llmwiki2", "--bundle", str(bundle), "search", "launch"],
        env=env,
        capture_output=True,
        check=False,
    )
    assert plain.returncode == 0, plain.stderr.decode("utf-8", errors="replace")
    assert "Launch 🚀 plan" in plain.stdout.decode("utf-8") and "Rocket 🔥 ready." in plain.stdout.decode("utf-8")

    as_json = subprocess.run(
        [sys.executable, "-m", "llmwiki2", "--bundle", str(bundle), "search", "launch", "--json"],
        env=env,
        capture_output=True,
        check=False,
    )
    assert as_json.returncode == 0, as_json.stderr.decode("utf-8", errors="replace")
    hits = json.loads(as_json.stdout.decode("utf-8"))
    assert hits[0]["title"] == "Launch 🚀 plan"


def test_configure_streams_switches_cp1252_pipes_to_utf8_and_replaces_on_ttys() -> None:
    class TtyWrapper(io.TextIOWrapper):
        def isatty(self) -> bool:
            return True

    pipe_buf, tty_buf, utf8_buf = io.BytesIO(), io.BytesIO(), io.BytesIO()
    pipe = io.TextIOWrapper(pipe_buf, encoding="cp1252", newline="\n")
    tty = TtyWrapper(tty_buf, encoding="cp1252", newline="\n")
    utf8 = io.TextIOWrapper(utf8_buf, encoding="utf-8", errors="strict", newline="\n")

    cli._configure_streams(pipe, tty, utf8, io.StringIO(), None)

    assert pipe.encoding.lower() == "utf-8"
    pipe.write("Launch 🚀\n")
    pipe.flush()
    assert pipe_buf.getvalue().decode("utf-8") == "Launch 🚀\n"

    assert tty.encoding.lower() == "cp1252" and tty.errors == "replace"
    tty.write(json.dumps({"title": "Launch 🚀"}, ensure_ascii=False))
    tty.flush()
    assert json.loads(tty_buf.getvalue().decode("cp1252")) == {"title": "Launch ?"}

    assert utf8.encoding.lower() == "utf-8" and utf8.errors == "strict"


def test_mcp_command_leaves_cp1252_stdout_untouched(
    made: list[dict[str, Any]], bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    buf = io.BytesIO()
    wrapper = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
    seen: list[tuple[str, str | None]] = []

    def fake_mcp(wiki: Wiki, settings: Any = None) -> int:
        seen.append((wrapper.encoding.lower(), wrapper.errors))
        return 0

    monkeypatch.setattr(sys, "stdout", wrapper)
    monkeypatch.setattr(cli, "memory_stdio", fake_mcp)

    assert run(bundle, "mcp") == 0
    assert seen == [("cp1252", "strict")]
