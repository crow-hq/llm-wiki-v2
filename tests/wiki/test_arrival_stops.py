# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A rebuild from the raw copies that stops loses no text and, run again, files them in the same order as one never stopped; what
is filed again, by it or by a purge, keeps the time it had arrived."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import json
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from llmw2 import ModelError, Origin, Wiki, cli
from llmw2.bundle.store import WikiStore
from llmw2.bundle.tree import Folder, slugify
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import ContentLLM
from tests.wiki.test_ask_outside_lock import Client, client_wiki
from tests.wiki.test_memory import call
from tests.wiki.test_remember import make

TITLES = ["zulu", "yankee", "xray", "whisky", "victor"]  # arrival order, the reverse of the order of the titles


def said(tmp_path: Path, titles: list[str] = TITLES) -> tuple[Wiki, ContentLLM]:
    """One note made of a text per title."""
    llm = ContentLLM(UsageTracker())
    wiki, _ = make(tmp_path / "w", llm)
    for i, title in enumerate(titles):
        wiki.remember(f"topic: red-1\ntext {i}", title=title).wait(30)
    return wiki, llm


def sources(wiki: Wiki) -> list[str]:
    return [s["title"] for n in wiki.store.load().all_notes() for s in n.frontmatter["sources"]]


def names(wiki: Wiki) -> list[str]:
    return [item.filename.removesuffix(".md") for item in wiki.raw_items()]


def arrivals(wiki: Wiki) -> dict[str, bytes]:
    """The raw copies of the wiki, by name."""
    return {p.name: p.read_bytes() for p in (wiki.store.root / "raw").glob("*.md")}


@pytest.mark.parametrize("at", range(5))
def test_a_rebuild_stopped_twice_and_run_again_loses_no_text_nor_the_order(tmp_path: Path, at: int) -> None:
    wiki, llm = said(tmp_path)
    before = arrivals(wiki)
    for stop in (at, (at + 2) % 5):
        llm.fail_on = {f"text {stop}": ModelError("down")}
        assert wiki.rebuild(wiki.raw_items()).stopped
        assert names(wiki) == TITLES
        assert wiki.check()  # the mark of the rebuild to be run again

    llm.fail_on = {}
    wiki.rebuild(wiki.raw_items())

    assert sources(wiki) == TITLES
    assert arrivals(wiki) == before and not wiki.check()

@pytest.mark.parametrize("at", range(5))
def test_the_rebuild_of_the_command_line_stopped_and_run_again(
    tmp_path: Path, at: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wiki, llm = said(tmp_path)
    wiki.close()
    monkeypatch.setattr(cli, "make_wiki", lambda **_: make(tmp_path / "w", llm)[0])
    llm.fail_on = {f"text {at}": ModelError("down")}
    assert cli.main(["--bundle", str(tmp_path / "w"), "rebuild", "--yes"]) != 0
    llm.fail_on = {}

    assert cli.main(["--bundle", str(tmp_path / "w"), "rebuild", "--yes"]) == 0
    assert sources(make(tmp_path / "w", llm)[0]) == TITLES


@pytest.mark.parametrize("at", range(5))
def test_the_rebuild_of_the_mcp_tool_stopped_and_run_again(tmp_path: Path, at: int) -> None:
    wiki, llm = said(tmp_path)
    llm.fail_on = {f"text {at}": ModelError("down")}
    assert call(wiki, "rebuild", {"confirm": True}).structured_content["stopped"]
    llm.fail_on = {}

    assert not call(wiki, "rebuild", {"confirm": True}).structured_content["stopped"]
    assert sources(wiki) == TITLES


@pytest.mark.parametrize("key", ["text", "origin"])
def test_a_purge_after_a_stopped_rebuild_leaves_no_copy_of_the_text(tmp_path: Path, key: str) -> None:
    wiki, llm = said(tmp_path)
    wiki.remember("topic: red-1\nsecret 42", title="secret", key="s" if key == "origin" else None).wait(30)
    llm.fail_on = {"text 1": ModelError("down")}
    wiki.rebuild(wiki.raw_items())
    llm.fail_on = {}
    secret = next(fm for fm, text in wiki.store.raw_copies() if "secret 42" in text)

    assert wiki.purge("s" if key == "origin" else f"text:{secret['hash'].removeprefix('sha256:')}") is not None

    assert not [p for p in wiki.store.root.rglob("*.md") if "secret 42" in p.read_text(encoding="utf-8")]


def test_a_text_that_arrived_after_raw_items_read_is_filed_and_one_taken_out_goes(tmp_path: Path) -> None:
    wiki, _ = said(tmp_path)
    items = wiki.raw_items()[:-1]
    wiki.remember("topic: red-1\nsaid late", title="late").wait(30)

    wiki.rebuild(items)

    assert sources(wiki) == [*TITLES[:-1], "late"]
    assert sorted(fm["title"] for fm, _ in wiki.store.raw_copies()) == sorted([*TITLES[:-1], "late"])


def test_a_purge_stopped_at_the_last_text_and_a_rebuild_keep_the_order(tmp_path: Path) -> None:
    wiki, llm = said(tmp_path)
    before = arrivals(wiki)
    wiki.remember("topic: blue-1\nnewer", title="alpha").wait(30)
    llm.fail_on = {"text 4": ModelError("down")}
    key = next(fm for fm, text in wiki.store.raw_copies() if "text 1" in text)["hash"].removeprefix("sha256:")
    assert wiki.purge(f"text:{key}").stopped
    llm.fail_on = {}

    others = [t for t in TITLES if t != "yankee"]
    assert names(wiki) == [*others, "alpha"]
    assert {n: b for n, b in arrivals(wiki).items() if "alpha" not in n} == {n: b for n, b in before.items() if "yankee" not in n}
    wiki.rebuild(wiki.raw_items())
    assert [t for t in sources(wiki) if t != "alpha"] == others and not wiki.check()


def test_a_text_that_arrived_after_raw_items_read_is_filed_wherever_its_clock_stood(tmp_path: Path) -> None:
    wiki, _ = said(tmp_path)
    items = wiki.raw_items()
    wiki.store.save_raw("topic: red-1\nfrom another process", title="late", resource=None, slug="20000101-000000-late")

    wiki.rebuild(items)

    assert "late" in sources(wiki)


def test_a_copy_that_cannot_be_read_stays_and_the_report_names_it(tmp_path: Path) -> None:
    wiki, _ = said(tmp_path)
    broken = wiki.store.root / "raw" / "20260101-000000-broken.md"
    broken.write_bytes(b"---\ntitle: a: b\n---\nkept")

    report = wiki.rebuild(wiki.raw_items())

    assert broken.read_bytes().endswith(b"kept") and any("broken" in item.filename for item, _ in report.results[-1:])


def test_a_text_forgotten_after_raw_items_read_is_not_filed_again(tmp_path: Path) -> None:
    wiki, _ = said(tmp_path)
    items = wiki.raw_items()
    key = next(fm for fm, text in wiki.store.raw_copies() if "text 1" in text)["hash"].removeprefix("sha256:")
    wiki.purge(f"text:{key}")

    report = wiki.rebuild(items)

    assert "yankee" not in sources(wiki) and not any("text 1" in p.read_text("utf-8") for p in wiki.store.root.rglob("*.md"))
    assert any("forgotten" in str(r) for _, r in report.results)


def test_the_items_of_another_wiki_leave_nothing_of_this_one(tmp_path: Path) -> None:
    other, _ = said(tmp_path / "a", ["one"])
    wiki, _ = said(tmp_path / "b")

    wiki.rebuild(other.raw_items())

    assert sources(wiki) == ["one"] and [n[16:] for n in arrivals(wiki)] == ["one.md"]


def test_two_rebuilds_change_no_raw_copy(tmp_path: Path) -> None:
    wiki, _ = said(tmp_path)
    before = arrivals(wiki)
    wiki.rebuild(wiki.raw_items())
    wiki.rebuild(wiki.raw_items())
    assert arrivals(wiki) == before and sources(wiki) == TITLES


def test_a_purge_keeps_the_copies_its_new_notes_cite(tmp_path: Path) -> None:
    wiki, _ = said(tmp_path)
    before = arrivals(wiki)
    key = next(fm for fm, text in wiki.store.raw_copies() if "text 1" in text)["hash"].removeprefix("sha256:")

    wiki.purge(f"text:{key}")

    assert arrivals(wiki) == {n: b for n, b in before.items() if "yankee" not in n} and not wiki.check()


def test_copies_of_one_second_are_not_after_one_another(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def same_second(store: WikiStore, title: str, arrived: str | None = None) -> str:
        return store.unique_slug(Folder(store.root / "raw", "raw"), f"20260101-000000-{slugify(title, max_len=40)}")

    monkeypatch.setattr(WikiStore, "raw_slug", same_second)
    wiki, _ = said(tmp_path)

    wiki.rebuild(wiki.raw_items())

    assert len(wiki.store.load().all_notes()) == 1


def test_an_origin_once_external_stays_so_after_two_rebuilds(tmp_path: Path) -> None:
    wiki, _ = make(tmp_path / "w", ContentLLM(UsageTracker()))
    origin = Origin("api", "", "doc")
    wiki.ingest("topic: red-1\nversion one", title="v1", origin=origin, external=True)
    wiki.ingest("topic: red-1\nversion two", title="v2", origin=origin)

    for _ in range(2):
        wiki.rebuild(wiki.raw_items())
        assert [n.external for n in wiki.store.load().all_notes()] == [True]


def test_a_copy_touched_by_hand_stays_the_one_cited(tmp_path: Path) -> None:
    wiki, _ = said(tmp_path, ["old", "new"])
    path = next((wiki.store.root / "raw").glob("*old.md"))
    path.write_text(path.read_text(encoding="utf-8").replace("text 0", "text 0 by hand"), encoding="utf-8", newline="\n")

    wiki.rebuild(wiki.raw_items())

    assert sources(wiki) == ["old", "new"] and len(arrivals(wiki)) == 2


def test_a_document_filed_again_stays_marked_as_removed(tmp_path: Path) -> None:
    wiki, _ = make(tmp_path / "w", ContentLLM(UsageTracker()))
    wiki.ingest("topic: red-1\ngone at its source", title="doc", origin=Origin("api", "", "doc"))
    key = Origin("api", "", "doc").key
    assert wiki.mark_removed(key)

    wiki.rebuild(wiki.raw_items())

    assert wiki.origin(key).removed


def test_the_same_wiki_by_another_path_keeps_its_copies(tmp_path: Path) -> None:
    wiki, _ = said(tmp_path)
    before = arrivals(wiki)
    items = [replace(item, root=tmp_path / "w" / ".." / "w") for item in wiki.raw_items()]

    wiki.rebuild(items)

    assert arrivals(wiki) == before


class Replaces(Client):
    """A classifier for which only the lamp's note takes another text of its subject, and, once `on`, every document asked about
    replaces every note it is shown."""

    on = False

    def decide(self, q: dict[str, Any]) -> Any:
        if q["type"] != "choice" and "same subject as the note titled" in q["instructions"]:
            return 0.95 if '"Lamp"' in q["instructions"] else 0.02
        return super().decide(q)

    def call(self, kind: str, step: str, system: str, prompt: str) -> str:
        out = super().call(kind, step, system, prompt)
        if step == "librarian/summarize" and "is off" in prompt:
            return json.dumps({**json.loads(out), "title": "Lamp"})
        if kind != "decide" or not (self.on or "is on" in prompt):
            return out
        data = json.loads(out)
        for key in data["answers"]:
            if not self.on:
                if re.fullmatch(r"m\d+", key):  # the other note takes nothing of the lamp's
                    data["answers"][key] = 0.02
            elif re.fullmatch(r"[uv]\d+", key):
                data["answers"][key] = 0.9 if key[0] == "u" else {"replace": 1.0}
        return json.dumps(data)


@pytest.mark.parametrize("later", [True, False], ids=["a note that arrived after", "a note that arrived before"])
def test_a_text_filed_again_by_a_purge_replaces_only_what_arrived_before_it(tmp_path: Path, later: bool) -> None:
    client = Replaces()
    wiki = client_wiki(tmp_path, client)
    wiki.init()
    wiki.create_folder("/", "alpha", "Notes of alpha.")

    def other() -> None:  # a note of its own, which shares a rare value
        for i in range(12):
            wiki.ingest(f"Unrelated filler number {i}.", title=f"filler {i}")
        wiki.ingest("The lamp of ZK-4471 is on.", title="other")

    def pair() -> None:  # one note: the text filed again and the one to purge
        wiki.ingest("The lamp of ZK-4471 is off.", title="again")
        wiki.remember("Something else, ZK-9999.", title="gone", key="k").wait(30)

    for step in (pair, lambda: time.sleep(1.1), other) if later else (other, lambda: time.sleep(1.1), pair):
        step()
    client.on = True
    wiki.purge("k")

    arcs = {n.frontmatter["sources"][0]["title"]: n.frontmatter for n in wiki.store.load().all_notes()}
    assert ("changed_by" in arcs["other"]) == (not later)
    assert "changed_by" not in arcs["again"]


@pytest.mark.parametrize("how", ["rebuild", "purge"])
def test_a_version_that_arrived_while_the_others_were_filed_again_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    wiki, _ = said(tmp_path, ["first"])
    wiki.remember("topic: red-1\nprice 100", title="price", key="price").wait(30)
    wiki.remember("topic: red-1\nto forget", title="gone", key="gone").wait(30)
    time.sleep(1.1)
    many = Wiki.ingest_many

    def ingest_many(self: Wiki, *args: Any, **kwargs: Any) -> Any:  # the notes are gone, nothing is filed again yet
        monkeypatch.undo()
        self.remember("topic: red-1\nprice 200", title="price", key="price").wait(30)
        return many(self, *args, **kwargs)

    monkeypatch.setattr(Wiki, "ingest_many", ingest_many)
    wiki.rebuild(wiki.raw_items()) if how == "rebuild" else wiki.purge("gone")

    said_now = "\n".join(n.body for n in wiki.store.load().all_notes())
    assert "price 200" in said_now and "price 100" not in said_now
