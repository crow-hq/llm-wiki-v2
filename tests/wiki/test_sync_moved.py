# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A file of a synced folder that only changed its path: its note follows it, with no model call."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from llmw2 import CLASSIC, Change, LocalFolderSource, StepContext, SyncReport, Wiki, WikiConfig, sync
from llmw2.sources import local
from tests.wiki.fakes import FakeLLM
from tests.wiki.problems import errors
from tests.wiki.test_sources import made, script, seed, touch  # noqa: F401


@pytest.fixture
def wiki(classic_wiki: Wiki) -> Wiki:
    return seed(classic_wiki)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return put(tmp_path / "repo", {"a.md": "Alpha.", "sub/b.md": "Beta."})


def put(folder: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    return folder


def key(folder: Path, rel: str) -> str:
    return f"local:{folder.resolve()}:{rel}"


def synced(wiki: Wiki, llm: FakeLLM, folder: Path, n: int) -> int:
    for i in range(n):
        script(llm, f"Note {i}")
    assert sync(wiki, LocalFolderSource(folder)).created == n
    return len(llm.calls)


def rename(folder: Path, old: str, new: str) -> None:
    (folder / new).parent.mkdir(parents=True, exist_ok=True)
    (folder / old).rename(folder / new)


@pytest.mark.parametrize("purge", [False, True])
def test_a_renamed_file_costs_no_call_and_keeps_its_note(wiki: Wiki, llm: FakeLLM, folder: Path, purge: bool) -> None:
    calls = synced(wiki, llm, folder, 2)
    was = wiki.origin(key(folder, "a.md"))
    rename(folder, "a.md", "docs/alpha.md")
    touch(folder / "docs" / "alpha.md", "Alpha.", 1_700_000_000)  # as a git checkout leaves it

    report = sync(wiki, LocalFolderSource(folder), purge_removed=purge)

    assert (report.unchanged, report.created, report.merged, report.removed, report.errors) == (1, 0, 0, 0, [])
    now = wiki.origin(key(folder, "docs/alpha.md"))
    assert len(llm.calls) == calls and wiki.origin(key(folder, "a.md")) is None
    assert was is not None and now is not None and (now.notes, now.raw, now.hash) == (was.notes, was.raw, was.hash)
    [cited] = [s for s in wiki.store.read(now.notes[0]).frontmatter["sources"] if s["resource"] == now.raw]
    assert cited["origin"]["id"] == "docs/alpha.md" and cited["origin"]["link"].endswith("alpha.md")
    assert errors(wiki.check()) == []
    assert sync(wiki, LocalFolderSource(folder)) == SyncReport()


def test_a_renamed_file_edited_later_goes_to_its_note(wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    synced(wiki, llm, folder, 2)
    note = wiki.origin(key(folder, "a.md"))
    rename(folder, "a.md", "alpha.md")
    sync(wiki, LocalFolderSource(folder))
    touch(folder / "alpha.md", "Alpha, edited.", 1_700_000_000)
    script(llm, "Alpha two")

    assert sync(wiki, LocalFolderSource(folder)).merged == 1
    after = wiki.origin(key(folder, "alpha.md"))
    assert note is not None and after is not None and after.notes == note.notes


def test_equal_files_of_a_moved_folder_each_keep_their_own_note_across_pages(
    wiki: Wiki, llm: FakeLLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = put(tmp_path / "repo", {f"src/{d}/LICENSE.md": "Same text." for d in "abc"} | {"keep.md": "Kept."})
    calls = synced(wiki, llm, folder, 4)
    was = {d: wiki.origin(key(folder, f"src/{d}/LICENSE.md")) for d in "abc"}
    rename(folder, "src", "lib")
    monkeypatch.setattr(local, "PAGE", 2)

    report = sync(wiki, LocalFolderSource(folder), purge_removed=True)

    assert (report.unchanged, report.created, report.removed, len(llm.calls)) == (3, 0, 0, calls)
    for d, before in was.items():
        after = wiki.origin(key(folder, f"lib/{d}/LICENSE.md"))
        assert before is not None and after is not None and after.raw == before.raw


def test_a_copy_and_a_second_twin_are_new_documents(wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    synced(wiki, llm, folder, 2)
    put(folder, {"copy.md": "Alpha."})  # a.md is still there
    script(llm, "Copy")
    assert sync(wiki, LocalFolderSource(folder)).unchanged == 0
    (folder / "a.md").unlink()
    (folder / "copy.md").unlink()
    put(folder, {"one.md": "Alpha.", "two.md": "Alpha.", "three.md": "Alpha."})
    script(llm, "Three")
    report = sync(wiki, LocalFolderSource(folder))
    assert (report.unchanged, report.created + report.merged) == (2, 1)


def test_as_long_but_with_another_text_is_filed(wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    synced(wiki, llm, folder, 2)
    (folder / "a.md").unlink()
    put(folder, {"c.md": "Omega."})
    script(llm, "Omega")
    report = sync(wiki, LocalFolderSource(folder))
    assert (report.unchanged, report.created + report.merged, report.removed) == (0, 1, 1)


def test_the_fields_of_the_new_path_are_added(wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    fields = lambda rel: {"top": rel.parts[0]} if len(rel.parts) > 1 else {}  # noqa: E731
    for title in ("Alpha", "Beta"):
        script(llm, title)
    sync(wiki, LocalFolderSource(folder, fields=fields))
    rename(folder, "a.md", "docs/a.md")
    assert sync(wiki, LocalFolderSource(folder, fields=fields)).unchanged == 1
    record = wiki.origin(key(folder, "docs/a.md"))
    assert record is not None and wiki.store.read(record.notes[0]).frontmatter["fields"] == {"top": "docs"}


def test_a_purge_after_a_rename_leaves_no_trace_of_the_old_path(wiki: Wiki, llm: FakeLLM, tmp_path: Path) -> None:
    folder = put(tmp_path / "repo", {"zebra.md": "Alpha.", "keep.md": "Kept."})
    synced(wiki, llm, folder, 2)
    rename(folder, "zebra.md", "plain.md")
    sync(wiki, LocalFolderSource(folder))
    wiki.purge(key(folder, "plain.md"))
    (folder / "plain.md").unlink()
    sync(wiki, LocalFolderSource(folder))
    left = [p for p in wiki.cfg.bundle.rglob("*") if p.is_file() and p.suffix in (".md", ".json", ".jsonl")]
    assert [p.name for p in left if "zebra" in p.read_text(encoding="utf-8")] == []


def test_a_file_declared_external_now_is_filed_apart_from_the_user_s_note(wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    synced(wiki, llm, folder, 2)
    mine = wiki.origin(key(folder, "a.md"))
    rename(folder, "a.md", "moved.md")
    script(llm, "From outside")

    report = sync(wiki, LocalFolderSource(folder), external=True)

    now = wiki.origin(key(folder, "moved.md"))
    assert (report.created, report.unchanged, report.removed, report.errors) == (1, 0, 1, [])
    assert mine is not None and now is not None and now.notes != mine.notes and wiki.store.read(now.notes[-1]).external


def test_a_renamed_external_file_stays_external_when_the_flag_is_left_out(wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    script(llm, "One")
    script(llm, "Two")
    sync(wiki, LocalFolderSource(folder), external=True)
    calls = len(llm.calls)
    rename(folder, "a.md", "moved.md")
    assert sync(wiki, LocalFolderSource(folder)).unchanged == 1
    now = wiki.origin(key(folder, "moved.md"))
    assert now is not None and wiki.store.read(now.notes[-1]).external and len(llm.calls) == calls


@pytest.mark.parametrize("step", ["now", "since", "fails since"])
@pytest.mark.parametrize("hidden", [False, True])
def test_a_file_read_by_a_step_of_the_user_s_keeps_its_note(
    bundle: Path, llm: FakeLLM, folder: Path, step: str, hidden: bool
) -> None:
    # ARRANGE: files read by an `extract` of the user's, or filed before there was one
    def extract(ctx: StepContext, data: bytes, filename: str) -> str:
        if step == "fails since":
            raise RuntimeError("the reader is down")
        return f"Read by me: {data.decode()}"

    cfg, mine = WikiConfig(bundle=bundle, mode="classic"), replace(CLASSIC, name="mine", extract=extract)
    wiki = seed(Wiki(cfg, llm=llm, steps=mine if step == "now" else CLASSIC))
    calls = synced(wiki, llm, put(folder, {"drafts/plan.md": "The plan."}), 3)
    wiki = Wiki(cfg, llm=llm, steps=mine)
    if hidden:
        put(folder, {".gitignore": "drafts/\n"})
    rename(folder, "drafts/plan.md", "drafts/plan-v2.md")

    # ACT
    report = sync(wiki, LocalFolderSource(folder), purge_removed=True)

    # ASSERT
    assert (report.unchanged, report.removed, report.created, report.stopped, len(llm.calls)) == (1, 0, 0, None, calls)
    assert wiki.origin(key(folder, "drafts/plan.md")) is None and wiki.origin(key(folder, "drafts/plan-v2.md")) is not None


def test_equal_files_moved_together_each_keep_their_note(wiki: Wiki, llm: FakeLLM, tmp_path: Path) -> None:
    folder = put(tmp_path / "repo", {"a/LICENSE.md": "Licence.", "b/LICENSE.md": "Licence."})
    synced(wiki, llm, folder, 2)
    was = {top: wiki.origin(key(folder, f"{top}/LICENSE.md")) for top in "ab"}
    rename(folder, "a/LICENSE.md", "pkg/a/LICENSE.md")
    rename(folder, "b/LICENSE.md", "COPYING.md")  # asked first, and like neither

    assert sync(wiki, LocalFolderSource(folder)).unchanged == 2

    for top, rel in (("a", "pkg/a/LICENSE.md"), ("b", "COPYING.md")):
        before, now = was[top], wiki.origin(key(folder, rel))
        assert before is not None and now is not None and now.raw == before.raw


@pytest.mark.parametrize("purge", [False, True])
def test_a_file_renamed_where_the_rules_leave_it_out_is_still_followed(wiki: Wiki, llm: FakeLLM, folder: Path, purge: bool) -> None:
    calls = synced(wiki, llm, put(folder, {"drafts/plan.md": "The plan."}), 3)
    put(folder, {".gitignore": "drafts/\n"})
    rename(folder, "drafts/plan.md", "drafts/plan-v2.md")
    report = sync(wiki, LocalFolderSource(folder), purge_removed=purge)
    assert (report.unchanged, report.removed, report.warnings, len(llm.calls)) == (1, 0, [], calls)
    assert wiki.origin(key(folder, "drafts/plan.md")) is None and wiki.origin(key(folder, "drafts/plan-v2.md")) is not None
    touch(folder / "drafts" / "plan-v2.md", "Another plan.", 1_700_000_000)
    script(llm, "Plan")
    assert sync(wiki, LocalFolderSource(folder), purge_removed=purge).merged == 1


@pytest.mark.parametrize("n", [199, 200, 201, 401])  # around the real size of a page
def test_a_folder_renamed_where_the_rules_leave_it_out_comes_to_an_end(folder: Path, n: int) -> None:
    names = [f"{i:03}.md" for i in range(n)]
    put(folder, {f"private/old/{name}": name for name in names})
    cursor = LocalFolderSource(folder).changes(None).cursor
    while (batch := LocalFolderSource(folder).changes(cursor)).more:
        cursor = batch.cursor
    put(folder, {".gitignore": "private/\n"})
    rename(folder, "private/old", "private/new")
    source = LocalFolderSource(folder)
    source.followed = {"a.md", "sub/b.md", *(f"private/old/{name}" for name in names)}  # as `sync` says, once for all its pages

    given: list[Change] = []
    for _ in range(9):  # more pages than it takes
        batch = source.changes(batch.cursor)
        given += batch.changes
        if not batch.more:
            break

    assert not batch.more
    assert {c.origin.id for c in given if c.kind == "remove"} == {f"private/old/{name}" for name in names}
    assert {c.origin.id for c in given if c.kind == "upsert"} == {f"private/new/{name}" for name in names}


@pytest.mark.parametrize("new", [0, 5])
def test_what_moved_in_a_long_sync_is_followed_only_if_it_was_left_out(
    wiki: Wiki, llm: FakeLLM, folder: Path, monkeypatch: pytest.MonkeyPatch, new: int
) -> None:
    put(folder, {f"drafts/{i}.md": f"Draft {i}." for i in range(5)} | {"docs/plan.md": "The plan."})
    calls = synced(wiki, llm, folder, 8)
    put(folder, {".gitignore": "drafts/\n"} | {f"new/{i}.md": f"New {i}." for i in range(new)})
    for i in range(5):
        rename(folder, f"drafts/{i}.md", f"drafts/old/{i}.md")
    rename(folder, "docs/plan.md", "drafts/plan.md")  # from where files are taken: marked, and what it says from now on is private
    monkeypatch.setattr(local, "PAGE", 2)
    for i in range(new):
        script(llm, f"New note {i}")

    report = sync(wiki, LocalFolderSource(folder), purge_removed=True)

    assert (report.unchanged, report.created, report.removed, report.stopped) == (5, new, 1, None)
    assert all(wiki.origin(key(folder, f"drafts/old/{i}.md")) for i in range(5)) and wiki.origin(key(folder, "drafts/plan.md")) is None
    record = wiki.origin(key(folder, "docs/plan.md"))
    assert record is not None and record.removed and len(llm.calls) == calls + (calls // 8) * new
    put(folder, {"drafts/plan.md": "Private from now on."})
    again = sync(wiki, LocalFolderSource(folder), purge_removed=True)
    assert (again.created, again.merged, again.unchanged, again.removed, again.errors) == (0, 0, 0, 0, [])


def test_a_private_file_of_the_same_time_and_size_is_not_one_that_moved(wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    put(folder, {".gitignore": "", "drafts/plan.md": "The plan."})
    touch(folder / "drafts" / "plan.md", "The plan.", 1_700_000_000)
    synced(wiki, llm, folder, 3)
    put(folder, {".gitignore": "drafts/\n", "drafts/mine.md": "My plan 2"})
    touch(folder / "drafts" / "mine.md", "My plan 2", 1_700_000_000)
    (folder / "drafts" / "plan.md").unlink()
    for _ in range(2):
        report = sync(wiki, LocalFolderSource(folder), purge_removed=True)
        assert (report.created, report.merged, report.errors) == (0, 0, [])
    record = wiki.origin(key(folder, "drafts/plan.md"))
    assert record is not None and record.removed and wiki.origin(key(folder, "drafts/mine.md")) is None
