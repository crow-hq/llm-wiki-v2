# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""HTML files filed when their tags were read as text (2.1 and earlier): the first sync after the upgrade asks no model and makes no
second note."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from llmw2 import LocalFolderSource, Wiki, sync
from llmw2.bundle.document import OKFDocument
from llmw2.sources.sync import documents
from llmw2.wiki import IngestResult, Prepared, Read
from tests.wiki.fakes import FakeLLM
from tests.wiki.test_sources import script, seed

PAGE = "<html><body><nav>Home</nav><h1>Alpha</h1><p>Alpha.</p></body></html>\r\n"


@pytest.fixture
def wiki(classic_wiki: Wiki) -> Wiki:
    return seed(classic_wiki)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "docs"
    path.mkdir()
    (path / "a.html").write_bytes(PAGE.encode())
    return path


@pytest.fixture
def as_before(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """The file is read as 2.1 read it, until the test calls `undo`."""

    def old(data: bytes, filename: str) -> str:
        return data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")

    monkeypatch.setattr("llmw2.agents.steps_classic.extract_text", old)
    return monkeypatch


# A wiki as 2.1.1 left it, with the hashes it wrote: a.html came from a sync of its folder, b.html was filed alone.
COPY_2_1_1 = """---
type: Source
title: {name}
resource: {link}
hash: sha256:{hash}
{origin}generated:
  by: llmw2/2.1.1
  at: '2026-12-22T15:48:00+00:00'
---

{text}"""
NOTE_2_1_1 = """---
type: Note
id: {id}
title: {title}
description: About {title}.
tags: []
generated:
  by: llmw2/2.1.1
  at: '2026-12-22T15:48:00+00:00'
  body_hash: sha256:521b25cc458684eb504a7c885adccd748cf2f97429ff80a14886d0804d62c862
sources:
- id: s1
  resource: /raw/20261222-154800-{name}.md
  title: {name}
  hash: sha256:{hash}
  steps:
    name: classic
    hash: dfbda000
---

Body.
"""
ORIGIN_2_1_1 = """origin:
  source: local
  account: {folder}
  id: a.html
  link: {link}
  version: 1766000000000000000-70
  modified: '2025-12-17T19:33:20+00:00'
seq: 1
"""
HASH_2_1_1 = {
    "a": "f12d6cd7e31b73168aa2b39c8342d257b965a726d2882d05c1a03879994fbd66",
    "b": "d8aeebeb51abf0be1cbf29a72570df2367d3dabba189d0263aeca883988cd3d0",
}


def filed_by_2_1_1(bundle: Path, folder: Path) -> None:
    link = folder.resolve() / "a.html"
    origin = ORIGIN_2_1_1.format(folder=folder.resolve(), link=link)
    for name, title, where, from_ in (("a", "Alpha", link, origin), ("b", "Beta", "b.html", "")):
        text = PAGE.replace("Alpha", title).replace("\r\n", "\n")
        copy = COPY_2_1_1.format(name=name, link=where, hash=HASH_2_1_1[name], origin=from_, text=text)
        (bundle / "raw").mkdir(exist_ok=True)
        (bundle / "raw" / f"20261222-154800-{name}.md").write_text(copy, encoding="utf-8")
        note = NOTE_2_1_1.format(id=f"cf667244{name * 4}", title=title, name=name, hash=HASH_2_1_1[name])
        (bundle / "finance" / f"{title.lower()}.md").write_text(note, encoding="utf-8")


@pytest.mark.parametrize("limit", ["", "10"])
def test_a_wiki_that_2_1_1_wrote_is_synced_without_a_call(
    wiki: Wiki, llm: FakeLLM, folder: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setenv("OKF_MAX_TEXT_CHARS", limit or "10000000")  # 2.1 had no limit for these files
    filed_by_2_1_1(wiki.cfg.bundle, folder)
    (folder / "b.html").write_bytes(PAGE.replace("Alpha", "Beta").encode())
    before = state(wiki, llm)
    script(llm, "Spare")

    report = sync(wiki, LocalFolderSource(folder))

    assert (report.unchanged, report.errors) == (2, [])
    assert state(wiki, llm) == before == (3, 2, 0)


def state(wiki: Wiki, llm: FakeLLM) -> tuple[int, int, int]:
    return len(wiki.tree().all_notes()), len(raws(wiki)), len(llm.ops)


def raws(wiki: Wiki) -> list[str]:
    return [OKFDocument.parse(p.read_text(encoding="utf-8")).body for p in sorted((wiki.cfg.bundle / "raw").glob("*.md"))]


def test_the_text_of_before_is_not_held_while_a_batch_waits(wiki: Wiki, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch) -> None:
    held: list[str | None] = []
    summarize = Wiki._summarize

    def watched(self: Wiki, read: Read) -> Prepared | IngestResult:
        assert read.source is not None
        held.append(read.source.before)
        return summarize(self, read)

    monkeypatch.setattr(Wiki, "_summarize", watched)
    script(llm)
    wiki.ingest_file(PAGE.encode(), "a.html")

    assert held == [None]


def test_a_file_with_a_new_date_and_the_same_bytes_is_unchanged(
    wiki: Wiki, llm: FakeLLM, folder: Path, as_before: pytest.MonkeyPatch
) -> None:
    script(llm)
    sync(wiki, LocalFolderSource(folder))
    before = state(wiki, llm)
    as_before.undo()
    script(llm, "Spare")
    os.utime(folder / "a.html", (1, 1))

    report = sync(wiki, LocalFolderSource(folder))

    assert report.unchanged == 1
    assert state(wiki, llm) == before


def test_a_file_renamed_after_the_upgrade_keeps_its_note(wiki: Wiki, llm: FakeLLM, folder: Path, as_before: pytest.MonkeyPatch) -> None:
    script(llm)
    sync(wiki, LocalFolderSource(folder))
    before = state(wiki, llm)
    as_before.undo()
    script(llm, "Spare")
    (folder / "a.html").rename(folder / "z.html")

    report = sync(wiki, LocalFolderSource(folder))

    assert (report.unchanged, report.errors) == (1, [])
    assert state(wiki, llm) == before
    assert wiki.origin(f"local:{folder.resolve()}:z.html") is not None


def test_a_file_filed_alone_is_adopted_by_the_sync(wiki: Wiki, llm: FakeLLM, folder: Path, as_before: pytest.MonkeyPatch) -> None:
    script(llm)
    wiki.ingest_file(PAGE.encode(), "a.html")
    before = state(wiki, llm)
    as_before.undo()
    script(llm, "Spare")

    report = sync(wiki, LocalFolderSource(folder))

    assert report.unchanged == 1
    assert state(wiki, llm) == before


@pytest.mark.parametrize("alone", [True, False])
def test_a_page_with_no_text_filed_before_is_left_as_it_is(
    wiki: Wiki, llm: FakeLLM, folder: Path, as_before: pytest.MonkeyPatch, alone: bool
) -> None:
    page = b"<div id=root></div><script>draw()</script>"
    (folder / "a.html").write_bytes(page)
    script(llm)
    if alone:
        wiki.ingest_file(page, "a.html")
    else:
        sync(wiki, LocalFolderSource(folder))
    before = state(wiki, llm)
    as_before.undo()
    (folder / "b.html").write_bytes(page.replace(b"root", b"new"))
    os.utime(folder / "a.html", (1, 1))

    report = sync(wiki, LocalFolderSource(folder))

    assert report.unchanged == 1
    assert [(key.rpartition(":")[2], said) for key, said in report.errors] == [("b.html", "nothing to ingest: the source is empty")]
    assert state(wiki, llm) == before


def test_after_a_rebuild_from_the_raw_copies_the_sync_files_nothing(
    wiki: Wiki, llm: FakeLLM, folder: Path, as_before: pytest.MonkeyPatch
) -> None:
    script(llm)
    sync(wiki, LocalFolderSource(folder))
    as_before.undo()
    script(llm, "Alpha")
    wiki.rebuild(wiki.raw_items())
    before = state(wiki, llm)
    script(llm, "Spare")
    os.utime(folder / "a.html", (1, 1))

    report = sync(wiki, LocalFolderSource(folder))

    assert report.unchanged == 1
    assert state(wiki, llm) == before


def test_a_rebuild_from_the_folder_reads_the_pages_again(wiki: Wiki, llm: FakeLLM, folder: Path, as_before: pytest.MonkeyPatch) -> None:
    script(llm)
    sync(wiki, LocalFolderSource(folder))
    notes = state(wiki, llm)[0]
    as_before.undo()
    script(llm, "Alpha")

    wiki.rebuild(documents(LocalFolderSource(folder)))

    assert state(wiki, llm)[0] <= notes
    assert any(body.strip() == "Home\n\n# Alpha\n\nAlpha." for body in raws(wiki))


def test_a_page_filed_as_external_is_external_after_a_rebuild_from_the_folder(
    wiki: Wiki, llm: FakeLLM, folder: Path, as_before: pytest.MonkeyPatch
) -> None:
    script(llm)
    wiki.ingest_file(PAGE.encode(), "a.html", external=True)
    as_before.undo()
    script(llm, "Alpha")

    wiki.rebuild(documents(LocalFolderSource(folder)))

    assert [note.external for note in wiki.tree().all_notes() if note.title == "Alpha"] == [True]
