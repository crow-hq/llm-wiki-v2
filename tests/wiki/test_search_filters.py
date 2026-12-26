# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`Wiki.search(..., in_force=..., external=...)` filters applied before the top-k cut, across BM25, exact expressions,
embedder fusion, pending entries, in-build recent writes (`mine`), passages, `Hits.partial`, CLI, HTTP and MCP."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from llmw2 import Wiki, WikiConfig, cli
from llmw2.agents import lexical
from llmw2.bundle.tree import Folder, Note
from llmw2.server import create_app
from tests.wiki.fakes import FakeClassifier, FakeLLM


def _write_note(
    wiki: Wiki,
    folder: Folder,
    title: str,
    body: str,
    *,
    summary: str | None = None,
    external: bool = False,
    raw_text: str | None = None,
) -> Note:
    resource = (
        wiki.store.save_raw(raw_text, title=title, resource=None)
        if raw_text is not None
        else f"/raw/{title.lower().replace(' ', '-')}.md"
    )
    source: dict[str, Any] = {"resource": resource, "title": title}
    if external:
        source["external"] = True
    return wiki.store.write_note(
        folder, title=title, summary=summary or f"Summary of {title}.", body=body, tags=[], source=source
    )


def _mark_superseded(wiki: Wiki, note: Note, by: Note, kind: str = "replaces", *, inside: bool = False) -> None:
    entry: dict[str, Any] = {"note": by.rel, "type": kind, "title": by.title, "on": "2025-06-01"}
    if inside:
        entry |= {"note": note.rel, "of": "/raw/earlier.md", "of_title": "Earlier source"}
    wiki.store.change_frontmatter(note, lambda fm: bool(fm.setdefault("changed_by", [entry])))


def test_default_search_is_identical_and_makes_same_calls(
    bundle: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", search_passages=False), llm=llm)
    wiki.init()
    folder = wiki.store.load()
    newer = _write_note(wiki, folder, "Current rule", "quokka policy current")
    sup = _write_note(wiki, folder, "Old rule", "quokka quokka quokka policy old")
    ext = _write_note(wiki, folder, "Blog rule", "quokka quokka policy blog", external=True)
    _mark_superseded(wiki, sup, newer)
    wiki.build_index()

    scored_calls: list[int] = []
    real_scored = wiki._search.index.scored

    def spy_scored(query: str, n: int, where: Any, extra: Any) -> Any:
        scored_calls.append(n)
        return real_scored(query, n, where, extra)

    monkeypatch.setattr(wiki._search.index, "scored", spy_scored)
    plain = wiki.search("quokka policy", k=3)
    explicit = wiki.search("quokka policy", k=3, in_force=False, external=True)

    assert [h.to_dict() for h in plain] == [h.to_dict() for h in explicit]
    assert [h.path for h in plain] == [sup.rel, ext.rel, newer.rel]
    assert scored_calls == [16, 16]  # EXACT_POOL, unchanged when allow is None
    wiki.close()


@pytest.mark.parametrize("stale", [20, 90])  # 90: more than the first depth asked, so the ranking is asked again, deeper
def test_in_force_filters_over_16_superseded_before_cut_and_keeps_partly_and_amended(
    bundle: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch, stale: int
) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", search_passages=False), llm=llm)
    wiki.init()
    folder = wiki.store.load()

    # `stale` superseded notes packed with the query terms so they occupy all top-20 (> EXACT_POOL=16) ranks.
    keeper = _write_note(wiki, folder, "Keeper tariff", "capybara tariff current version")
    amended = _write_note(wiki, folder, "Amended tariff", "capybara tariff amended rules")
    partly = _write_note(wiki, folder, "Partly tariff", "capybara tariff partly merged")
    withdrawn = _write_note(wiki, folder, "Withdrawn tariff", "capybara " * 8 + "tariff withdrawn")
    superseded = [
        _write_note(wiki, folder, f"Superseded tariff {i:02d}", ("capybara " * (6 + i % 4)) + f"tariff old {i}")
        for i in range(stale)
    ]
    for old in superseded:
        _mark_superseded(wiki, old, keeper, "replaces")
    _mark_superseded(wiki, withdrawn, keeper, "withdraws")
    _mark_superseded(wiki, amended, keeper, "amends")
    _mark_superseded(wiki, partly, keeper, "replaces", inside=True)
    wiki.build_index()

    unfiltered = wiki.search("capybara tariff", k=3)
    assert all(h.status.startswith("superseded:") for h in unfiltered)

    # Filtered: gets all 3 allowed notes even though the superseded notes outrank them.
    reads: list[str] = []
    real_note_at = wiki.store.note_at

    def spy_note_at(rel: str) -> Note | None:
        reads.append(rel)
        return real_note_at(rel)

    monkeypatch.setattr(wiki.store, "note_at", spy_note_at)
    filtered = wiki.search("capybara tariff", k=3, in_force=True)

    assert len(filtered) == 3
    assert [h.rank for h in filtered] == [1, 2, 3]
    assert {h.path for h in filtered} == {keeper.rel, amended.rel, partly.rel}
    assert all(not h.status.startswith("superseded:") for h in filtered)
    assert any(h.status.startswith("in force, amended:") for h in filtered)
    assert any(h.status.startswith("partly superseded:") for h in filtered)
    # Lazy stopping: asking for k=1 stops as soon as the first allowed note is found.
    reads.clear()
    wiki.search("capybara tariff", k=3)
    plain_reads = len(reads)  # the enrichment of its hits
    reads.clear()
    one = wiki.search("capybara tariff", k=1, in_force=True)
    assert len(one) == 1 and one[0].path in {keeper.rel, amended.rel, partly.rel}
    if stale == 20:  # 21 superseded, then the first allowed, read once for the judge and the hit: the other 2 are never read
        assert len(reads) == 22 and plain_reads == 3
    wiki.close()


def test_external_false_filters_notes_and_pending_while_in_force_keeps_pending(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", search_passages=False), llm=llm, classifier=classifier)
    wiki.init()
    wiki._stop_filer()
    folder = wiki.store.load()

    mine = _write_note(wiki, folder, "Internal axolotl", "axolotl tank spec")
    ext_notes = [
        _write_note(wiki, folder, f"External axolotl {i}", "axolotl " * 6 + f"rumour {i}", external=True)
        for i in range(5)
    ]
    p_ext = wiki.remember("axolotl " * 10 + "external pending", title="Ext pending", external=True)
    p_mine = wiki.remember("axolotl internal pending", title="Mine pending", external=False)
    wiki.build_index()

    all_hits = wiki.search("axolotl", k=3)
    assert all(h.external for h in all_hits)

    internal = wiki.search("axolotl", k=3, external=False)
    assert {h.path for h in internal} == {mine.rel, f"pending:{p_mine.id}"}
    assert all(not h.external for h in internal)
    assert f"pending:{p_ext.id}" not in {h.path for h in internal}
    assert not ({h.path for h in internal} & {n.rel for n in ext_notes})

    # Pending entries have no status, so in_force=True keeps them.
    in_force_hits = wiki.search("axolotl", k=10, in_force=True)
    assert f"pending:{p_mine.id}" in {h.path for h in in_force_hits}
    assert f"pending:{p_ext.id}" in {h.path for h in in_force_hits}

    both = wiki.search("axolotl", k=10, in_force=True, external=False)
    assert {h.path for h in both} == {mine.rel, f"pending:{p_mine.id}"}
    wiki.close()


def test_exact_code_query_filters_before_exact_pool_and_common_threshold(bundle: Path, llm: FakeLLM) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", search_passages=False), llm=llm)
    wiki.init()
    folder = wiki.store.load()

    # 18 superseded notes outrank the allowed notes AND 5 of them contain ZX-404 (which exceeds EXACT_COMMON=3 if unfiltered).
    good_exact = _write_note(wiki, folder, "Good exact", "wombat schedule mentions ZX-404 once")
    good_other = [_write_note(wiki, folder, f"Good other {i}", "wombat " * 3 + f"schedule {i}") for i in range(4)]
    for i in range(18):
        extra = " ZX-404" if i < 5 else ""
        old = _write_note(wiki, folder, f"Old wombat {i:02d}", "wombat " * 7 + f"schedule old {i}{extra}")
        _mark_superseded(wiki, old, good_exact)
    wiki.build_index()

    hits = wiki.search("wombat ZX-404", k=3, in_force=True)

    assert len(hits) == 3
    assert hits[0].path == good_exact.rel
    assert set(h.path for h in hits) <= {good_exact.rel, *(n.rel for n in good_other)}
    wiki.close()


def test_embedder_rrf_filters_both_lists_before_fusion(bundle: Path, llm: FakeLLM) -> None:
    def embed(texts: list[str]) -> list[list[float]]:
        vecs: list[list[float]] = []
        for t in texts:
            low = t.lower()
            if "vec-high" in low or "meaning query" in low:
                vecs.append([1.0, 0.0, 0.0])
            elif "vec-mid" in low:
                vecs.append([0.7, 0.7, 0.0])
            else:
                vecs.append([0.1, 0.9, 0.0])
        return vecs

    wiki = Wiki(
        WikiConfig(bundle=bundle, mode="classic", search_passages=False, embedder={"fusion": "rrf"}),
        llm=llm,
        embedder=embed,
    )
    wiki.init()
    folder = wiki.store.load()

    good_meaning = _write_note(wiki, folder, "Good meaning", "vec-mid semantic note only")
    good_words = _write_note(wiki, folder, "Good words", "vec-low meaning query words")
    good_third = _write_note(wiki, folder, "Good third", "vec-low other content")
    for i in range(6):
        sup = _write_note(wiki, folder, f"Superseded vec {i}", "vec-high meaning query " * 3 + f"old {i}")
        _mark_superseded(wiki, sup, good_words)
    ext = _write_note(wiki, folder, "External vec", "vec-high meaning query external", external=True)
    wiki.build_index()

    unfiltered = wiki.search("meaning query", k=3)
    assert all(h.status.startswith("superseded:") or h.external for h in unfiltered)

    filtered = wiki.search("meaning query", k=3, in_force=True, external=False)
    assert len(filtered) == 3
    assert [h.rank for h in filtered] == [1, 2, 3]
    assert {h.path for h in filtered} == {good_meaning.rel, good_words.rel, good_third.rel}
    assert ext.rel not in {h.path for h in filtered}
    wiki.close()


def test_in_build_mine_notes_passages_and_partial_stay_correct(
    bundle: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", search_passages=True), llm=llm)
    wiki.init()
    folder = wiki.store.load()

    kept = _write_note(
        wiki,
        folder,
        "Current pelican",
        "Pelican summary rule.",
        raw_text="Pelican original source says the pelican harbour fee is 42 EUR.",
    )
    sup_indexed = _write_note(
        wiki,
        folder,
        "Old pelican",
        "Pelican pelican pelican harbour fee old.",
        raw_text="Pelican old harbour fee was 10 EUR.",
    )
    _mark_superseded(wiki, sup_indexed, kept)
    wiki.build_index()

    # Simulate an in-progress background build with two notes written since (`mine`): one external, one allowed.
    mine_ext = _write_note(wiki, folder, "Mine external pelican", "pelican " * 8 + "harbour fee ext", external=True)
    mine_ok = _write_note(
        wiki,
        folder,
        "Mine good pelican",
        "pelican " * 5 + "harbour fee new",
        raw_text="Pelican harbour fee new detail is 99 EUR.",
    )

    monkeypatch.setattr(wiki._search, "_building", lambda store, until=None: True)
    wiki._search._recent = {
        mine_ext.rel: (
            (mine_ext.rel, mine_ext.title, mine_ext.summary, Counter(lexical.words(mine_ext.body))),
            "hash-ext",
            None,
        ),
        mine_ok.rel: (
            (mine_ok.rel, mine_ok.title, mine_ok.summary, Counter(lexical.words(mine_ok.body))),
            "hash-ok",
            None,
        ),
    }

    hits = wiki.search("pelican harbour fee", k=2, in_force=True, external=False)

    assert [h.path for h in hits] == [mine_ok.rel, kept.rel]
    assert hits.partial is not None
    assert any("99 EUR" in p for p in hits[0].passages)
    assert any("42 EUR" in p for p in hits[1].passages)
    wiki.close()


def test_cli_http_and_mcp_pass_in_force_and_external(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("mcp")
    from tests.wiki.test_memory import call

    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", search_passages=False), llm=llm, classifier=classifier)
    wiki.init()
    wiki._stop_filer()
    folder = wiki.store.load()

    good = _write_note(wiki, folder, "Good narwhal", "narwhal policy current")
    sup = _write_note(wiki, folder, "Superseded narwhal", "narwhal " * 5 + "policy old")
    ext = _write_note(wiki, folder, "External narwhal", "narwhal " * 4 + "policy external", external=True)
    _mark_superseded(wiki, sup, good)
    p_ext = wiki.remember("narwhal " * 6 + "external pending", title="Narwhal ext pending", external=True)
    wiki.build_index()

    # HTTP GET /search
    client = TestClient(create_app(wiki))
    http_all = [h["path"] for h in client.get("/search", params={"q": "narwhal", "k": 10}).json()["hits"]]
    http_in_force = [h["path"] for h in client.get("/search", params={"q": "narwhal", "k": 10, "in_force": "true"}).json()["hits"]]
    http_no_ext = [h["path"] for h in client.get("/search", params={"q": "narwhal", "k": 10, "external": "false"}).json()["hits"]]
    http_both = [
        h["path"] for h in client.get("/search", params={"q": "narwhal", "k": 10, "in_force": "true", "external": "false"}).json()["hits"]
    ]
    assert set(http_all) == {good.rel, sup.rel, ext.rel, f"pending:{p_ext.id}"}
    assert set(http_in_force) == {good.rel, ext.rel, f"pending:{p_ext.id}"}
    assert set(http_no_ext) == {good.rel, sup.rel}
    assert http_both == [good.rel]

    # MCP search
    mcp_in_force = [
        h["path"] for h in call(wiki, "search", {"query": "narwhal", "k": 10, "in_force": True}).structured_content["result"]
    ]
    mcp_no_ext = [
        h["path"] for h in call(wiki, "search", {"query": "narwhal", "k": 10, "external": False}).structured_content["result"]
    ]
    mcp_both = [
        h["path"]
        for h in call(wiki, "search", {"query": "narwhal", "k": 10, "in_force": True, "external": False}).structured_content["result"]
    ]
    assert set(mcp_in_force) == {good.rel, ext.rel, f"pending:{p_ext.id}"}
    assert set(mcp_no_ext) == {good.rel, sup.rel}
    assert mcp_both == [good.rel]

    # CLI llmwiki2 search --in-force --no-external
    capsys.readouterr()
    assert cli.main(["--bundle", str(bundle), "search", "narwhal", "-k", "10", "--in-force", "--json"]) == 0
    cli_in_force = [h["path"] for h in json.loads(capsys.readouterr().out)]
    assert cli.main(["--bundle", str(bundle), "search", "narwhal", "-k", "10", "--no-external", "--json"]) == 0
    cli_no_ext = [h["path"] for h in json.loads(capsys.readouterr().out)]
    assert cli.main(["--bundle", str(bundle), "search", "narwhal", "-k", "10", "--in-force", "--no-external", "--json"]) == 0
    cli_both = [h["path"] for h in json.loads(capsys.readouterr().out)]
    assert set(cli_in_force) == {good.rel, ext.rel, f"pending:{p_ext.id}"}
    assert set(cli_no_ext) == {good.rel, sup.rel}
    assert cli_both == [good.rel]

    assert not llm.calls and not classifier.calls
    wiki.close()
