# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`search_passages`: on by default, each hit of `Wiki.search` carries the words of its note's sources that match the query best, so a
caller that reads the hits gets the facts the note's rewriting left out; the hits keep their order, and no model is called. Off
(`OKF_SEARCH_PASSAGES=false`, or `passages=0`), the hits are those of before. Wherever the wiki is opened: the library, the command
line, the HTTP API and the MCP memory. Fake models only."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from llmw2 import Wiki, WikiConfig, cli
from llmw2.agents import reading
from llmw2.bundle.store import raw_sources
from llmw2.search import Hit
from llmw2.server import create_app
from llmw2.settings import Settings
from llmw2.wiki import SEARCH_PASSAGES
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_answer_sources import FILLER, PLACE, raw_note

QUERY = "Where did the zebra team meet?"


def make_wiki(bundle: Path, llm: FakeLLM, classifier: FakeClassifier, **cfg: object) -> tuple[Wiki, str]:
    wiki = Wiki(WikiConfig(bundle=bundle, **{"mode": "crow", **cfg}), llm=llm, classifier=classifier)
    wiki.init()
    team = raw_note(wiki, "Zebra team", "The zebra team runs the widget launch.", f"{FILLER} {PLACE} {FILLER}")
    raw_note(wiki, "Other team", "The other team plans the budget.", "The budget was planned. " * 20)
    return wiki, team


def test_on_by_default_a_hit_carries_the_passage_of_its_source_that_says_it(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki, team = make_wiki(bundle, llm, classifier)

    hits = wiki.search(QUERY)

    first = hits[0]
    assert first.path == team and PLACE not in wiki.read_note(team).main_body()
    assert any(PLACE in p for p in first.passages)  # the fact the note left out, word for word
    assert sum(len(p) for p in first.passages) <= SEARCH_PASSAGES
    assert first.to_dict()["passages"] == list(first.passages)
    assert not llm.calls and not classifier.calls
    wiki.close()


@pytest.mark.parametrize("off", [{"search_passages": False}, {}])
def test_off_the_hits_are_those_of_before_in_the_same_order(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, off: dict[str, object]
) -> None:
    # ARRANGE: off in the settings, or for one search (`passages=0`)
    wiki, team = make_wiki(bundle, llm, classifier, **off)
    on = wiki.search(QUERY, k=5, passages=SEARCH_PASSAGES)

    # ACT
    hits = wiki.search(QUERY, k=5) if off else wiki.search(QUERY, k=5, passages=0)

    # ASSERT: no passages, no key for them, and the hits of the search with them, in their order
    assert all(h.passages == () for h in hits)
    assert hits[0].to_dict() == {"path": team, "title": "Zebra team", "summary": "About zebra team.", "rank": 1}
    assert [(h.path, h.title, h.summary, h.rank) for h in hits] == [(h.path, h.title, h.summary, h.rank) for h in on]
    wiki.close()


def test_a_hit_has_the_passages_of_its_own_sources_only(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki, team = make_wiki(bundle, llm, classifier)
    other = next(h for h in wiki.search(QUERY, k=2, passages=5_000) if h.path != team)
    assert not any(PLACE in p for p in other.passages)
    wiki.close()


def test_the_passages_are_those_of_an_index_of_the_note_s_sources_alone(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki, _ = make_wiki(bundle, llm, classifier)
    for hit in wiki.search(QUERY, k=5):
        note = wiki.store.read(hit.path)
        copies = [reading.Copy(raw, wiki.store.read(raw).body, note) for raw in raw_sources(note.frontmatter)]
        fresh = reading.best_passages(QUERY, copies, SEARCH_PASSAGES)

        assert hit.passages == tuple(t for _, _, t in fresh)  # the index on disk gives what a fresh one gives
    wiki.close()


def test_the_passages_go_through_the_wiki_s_redact_wherever_they_go(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    pytest.importorskip("mcp")
    from tests.wiki.test_memory import call

    wiki, _ = make_wiki(bundle, llm, classifier)
    wiki.redact = lambda text: text.replace("harbour office", "[redacted]")

    hits = [wiki.search(QUERY)[0].to_dict(), TestClient(create_app(wiki)).get("/search", params={"q": QUERY}).json()["hits"][0]]
    hits.append(call(wiki, "search", {"query": QUERY}).structured_content["result"][0])

    for hit in hits:
        assert "harbour office" not in str(hit) and any("[redacted] in Lisbon" in p for p in hit["passages"])
    wiki.close()


def test_a_hit_without_passages_is_the_hit_of_before() -> None:
    assert Hit("a.md", "A", "About a.", 1) == Hit("a.md", "A", "About a.", 1, ())
    assert Hit("a.md", "A", "About a.", 1).to_dict() == {"path": "a.md", "title": "A", "summary": "About a.", "rank": 1}


def test_the_settings_turn_it_on_by_default_and_off_from_the_file_or_the_environment(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({}), encoding="utf-8")
    env = {"OKF_CONFIG": str(path), "OKF_BUNDLE": str(tmp_path / "wiki")}
    assert Settings(env=env).config().search_passages is True
    assert Settings(env={**env, "OKF_SEARCH_PASSAGES": "false"}).config().search_passages is False
    path.write_text(json.dumps({"search_passages": False}), encoding="utf-8")
    assert Settings(env=env).config().search_passages is False


def test_the_command_line_shows_them(
    tmp_path: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wiki, team = make_wiki(tmp_path / "wiki", llm, classifier, mode="classic")
    wiki.close()
    monkeypatch.setenv("OKF_BUNDLE", str(tmp_path / "wiki"))
    monkeypatch.setenv("OKF_CONFIG", str(tmp_path / "none.json"))

    cli.main(["search", QUERY])

    out = capsys.readouterr().out
    assert f"1. {team}" in out and PLACE in out


def test_the_http_api_and_the_mcp_memory_give_them(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    pytest.importorskip("mcp")
    from tests.wiki.test_memory import call

    wiki, team = make_wiki(bundle, llm, classifier)

    by_http = TestClient(create_app(wiki)).get("/search", params={"q": QUERY}).json()["hits"]
    by_mcp = call(wiki, "search", {"query": QUERY})

    assert by_http[0]["path"] == team and any(PLACE in p for p in by_http[0]["passages"])
    assert by_mcp.structured_content["result"] == by_http
    assert not llm.calls
    wiki.close()
