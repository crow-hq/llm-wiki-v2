# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`Wiki.purge`: a document taken out for good. Its raw copies, archived versions and notes go; a note it was fused into goes too,
and the other documents of that note are filed again from their raw copies, so no sentence of it survives in a text a model wrote."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from llmw2 import Item, LocalFolderSource, Origin, Wiki, cli, sync
from llmw2.bundle import txn
from llmw2.bundle.store import FILED
from llmw2.bundle.tree import LOG
from llmw2.errors import ModelError
from tests.wiki.fakes import ContentLLM
from tests.wiki.problems import errors
from tests.wiki.test_delete_by_index import complete
from tests.wiki.test_ingest_many import make_wiki
from tests.wiki.test_path_safety import link_folder
from tests.wiki.test_sheets import workbook

SECRET = "the purple falcon lands at midnight"
OTHER = "the green heron sleeps at noon"
KEY_A, KEY_B, KEY_C = "test:acct:a.md", "test:acct:b.md", "test:acct:c.md"


def doc(name: str, topic: str, line: str, version: str = "v1") -> Item:
    return Item(name, text=f"topic: {topic}\n{line}", origin=Origin("test", "acct", name, version=version))


def everything(wiki: Wiki) -> str:
    """Every text file of the bundle but the model's cache, read as one text."""
    return "\n".join(
        p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(wiki.cfg.bundle.rglob("*"))
        if p.is_file() and ".llmw2" not in p.relative_to(wiki.cfg.bundle).parts
    )


def raw_keys(wiki: Wiki) -> list[str]:
    return sorted(k for k in (wiki.store.origin_keys("")) if k)


def log_lines(wiki: Wiki) -> list[str]:
    found = [line for line in (wiki.cfg.bundle / LOG).read_text(encoding="utf-8").splitlines() if line.startswith("* **")]
    return found[::-1]  # the newest first


def file_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.fixture
def wiki(bundle: Path) -> Wiki:
    return make_wiki(bundle)


# -- a note of one origin ------------------------------------------------------------------------------------------


def test_purge_deletes_the_origins_raw_copy_and_note_and_leaves_the_other_notes_as_they_were(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", "red-1", SECRET), doc("b.md", "blue-1", OTHER)])
    notes = wiki.store.load().all_notes()
    blue, red = next(n for n in notes if "blue" in n.rel), next(n for n in notes if "red" in n.rel)
    wiki.store.link(blue, red)
    assert "About red-1" in file_text(blue.path)
    before_blue = file_text(blue.path)

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and len(report.notes) == 1 and len(report.sources) == 1
    assert report.refiled == [] and report.errors == [] and report.stopped is None
    assert SECRET not in everything(wiki) and OTHER in everything(wiki)
    assert raw_keys(wiki) == [KEY_B] and [n.rel for n in wiki.store.load().all_notes()] == [blue.rel]
    assert errors(wiki.check()) == []
    assert "About red-1" not in file_text(blue.path)
    assert file_text(blue.path) != before_blue and report.unlinked == [blue.rel]  # the See-also entry to the deleted note went
    assert "red-1" not in file_text(wiki.cfg.bundle / "index.md")


def test_purge_of_an_unknown_key_is_none_and_changes_nothing(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", "red-1", SECRET)])
    before = everything(wiki)

    # ACT / ASSERT
    assert wiki.purge("test:acct:nothing.md") is None
    assert everything(wiki) == before


def test_a_dry_run_says_what_would_go_and_changes_nothing(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", "red-1", SECRET), doc("b.md", "red-1", OTHER)])
    before = everything(wiki)

    # ACT
    report = wiki.purge(KEY_A, dry_run=True)

    # ASSERT
    assert report is not None and len(report.notes) == 1 and len(report.sources) == 1 and report.refiled == [KEY_B]
    assert report.filed == [] and everything(wiki) == before


# -- a note fused from several origins -----------------------------------------------------------------------------


def test_a_fused_note_is_deleted_and_its_other_origins_are_filed_again_from_their_raw_copies(wiki: Wiki) -> None:
    # ARRANGE: a and b are about one topic, so one note holds both; c is elsewhere
    wiki.ingest_many([doc("a.md", "red-1", SECRET), doc("b.md", "red-1", OTHER), doc("c.md", "blue-1", "the blue whale sings")])
    fused = wiki.store.load().all_notes()
    assert len(fused) == 2 and SECRET in everything(wiki) and OTHER in everything(wiki)

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.refiled == [KEY_B] and len(report.filed) == 1 and report.errors == []
    text = everything(wiki)
    assert SECRET not in text and OTHER in text and "the blue whale sings" in text
    assert raw_keys(wiki) == [KEY_B, KEY_C]  # one raw copy each: b's old one went when the new one was filed
    assert len(wiki.store.origin_raws(KEY_B)) == 1 and wiki.origin(KEY_B) is not None
    assert len(wiki.store.load().all_notes()) == 2 and errors(wiki.check()) == []
    assert report.sources and not any((wiki.cfg.bundle / s.lstrip("/")).exists() for s in report.sources)


def test_the_other_origins_are_filed_again_on_the_folders_there_are(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", "red-1", SECRET), doc("b.md", "red-1", OTHER)])
    folders = sorted(f.label for f in wiki.store.load().subfolders)

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT: no folder made or removed, and no model asked to rewrite a text (only the other document is summarized)
    assert report is not None and sorted(f.label for f in wiki.store.load().subfolders) == folders
    assert isinstance(wiki.llm, ContentLLM) and wiki.llm.ops.count("librarian/summarize") == 3


def test_a_fused_note_is_deleted_even_when_the_purged_origin_is_the_second_one(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", "red-1", SECRET), doc("b.md", "red-1", OTHER)])

    # ACT
    report = wiki.purge(KEY_B)

    # ASSERT
    assert report is not None and report.refiled == [KEY_A]
    assert OTHER not in everything(wiki) and SECRET in everything(wiki) and errors(wiki.check()) == []


def test_a_document_marked_removed_is_purged_as_any_other(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", "red-1", SECRET), doc("b.md", "red-1", OTHER)])
    wiki.mark_removed(KEY_A)

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and SECRET not in everything(wiki)
    # the other document was not filed again (the run stopped): its raw copy stays, no note cites it, until a rebuild
    left = [p.message for p in errors(wiki.check())]
    assert left == (["no note cites this raw copy"] if report.stopped else [])


def test_when_filing_the_others_again_fails_their_raw_copies_stay_and_the_purged_text_is_gone_all_the_same(bundle: Path) -> None:
    # ARRANGE
    wiki = make_wiki(bundle, llm=None)
    wiki.ingest_many([doc("a.md", "red-1", SECRET), doc("b.md", "red-1", OTHER)])
    assert isinstance(wiki.llm, ContentLLM)
    wiki.llm.fail_on[OTHER] = ModelError("down")

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.stopped is not None
    assert SECRET not in everything(wiki)
    assert len(wiki.store.origin_raws(KEY_B)) == 1 and wiki.origin(KEY_B) is None  # its raw copy stays, no note cites it
    wiki.llm.fail_on.clear()
    assert len(wiki.rebuild(wiki.raw_items()).results) == 1 and wiki.origin(KEY_B) is not None  # a rebuild files it again


# -- sheets and the archive ----------------------------------------------------------------------------------------


def test_a_spreadsheet_is_purged_with_all_its_sheets(wiki: Wiki) -> None:
    # ARRANGE
    origin = Origin("test", "acct", "plan.xlsx", version="v1")
    wiki.ingest_many([Item("plan.xlsx", fetch=lambda: workbook(North=2, South=2), origin=origin), doc("a.md", "blue-1", OTHER)])
    assert wiki.store.origin_keys("test:acct:plan.xlsx#") == {"test:acct:plan.xlsx#North", "test:acct:plan.xlsx#South"}

    # ACT
    report = wiki.purge("test:acct:plan.xlsx")

    # ASSERT
    assert report is not None and len(report.notes) == 1 and len(report.sources) == 2  # the fake fuses both sheets in one note
    assert wiki.store.origin_keys("test:acct:plan.xlsx#") == set()
    assert "North-1" not in everything(wiki) and OTHER in everything(wiki) and errors(wiki.check()) == []


def test_the_archived_versions_of_the_notes_deleted_go_too(wiki: Wiki) -> None:
    # ARRANGE: a revision archives the note as it was
    wiki.ingest_many([doc("a.md", "red-1", SECRET), doc("b.md", "blue-1", OTHER)])
    for note in wiki.store.load().all_notes():
        wiki.store.archive_note(note)
    archive = wiki.cfg.bundle / ".archive"
    assert list(archive.rglob("*.md")), "the second version should have archived the first"

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and len(report.archived) >= 1
    assert len(list(archive.rglob("*.md"))) == 1 and "falcon" not in everything(wiki) and OTHER in everything(wiki)
    assert errors(wiki.check()) == []


def test_the_archived_version_of_a_note_that_moved_goes_with_it(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", "red-1", SECRET)])
    note = wiki.store.load().all_notes()[0]
    wiki.store.archive_note(note)
    wiki.create_folder("/", "elsewhere", "Somewhere else.")
    wiki.move_note(note.rel, "/elsewhere")

    # ACT
    wiki.purge(KEY_A)

    # ASSERT
    assert not list((wiki.cfg.bundle / ".archive").rglob("*.md")) and "falcon" not in everything(wiki)


def test_the_archived_versions_of_the_notes_that_stay_name_nothing_of_what_was_purged(wiki: Wiki) -> None:
    # ARRANGE: a See-also entry has the title and the summary of the note it leads to, and a revision archives it with the note
    texts = {"a": ("red-1", SECRET), "b": ("blue-1", OTHER), "c": ("green-1", "the third one"), "d": ("gold-1", "the fourth one")}
    wiki.ingest_many([doc(f"{name}.md", *text) for name, text in texts.items()])
    notes = {n.title: n for n in wiki.store.load().all_notes()}
    red, blue, green, gold = (notes[f"About {topic}"] for topic, _ in texts.values())
    wiki.store.link(blue, red)
    wiki.store.link(blue, green)
    wiki.store.archive_note(blue)
    arc = {"note": red.rel, "type": "amends", "title": red.title, "on": "2026-01-01"}
    wiki.store.change_frontmatter(green, lambda fm: fm.update(changes=[arc]) is None)
    wiki.store.archive_note(green)
    gold.body = f"{gold.body.rstrip()}\n\nRead [this](/{red.rel}) and [that](/{green.rel}).\n"
    wiki.store.archive_note(gold)
    archive = wiki.cfg.bundle / ".archive"
    assert sum("red-1" in file_text(p) for p in archive.rglob("*.md")) == 3

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    kept = "\n".join(file_text(p) for p in sorted(archive.rglob("*.md")))
    assert report is not None and report.archived == [] and len(list(archive.rglob("*.md"))) == 3
    assert "red-1" not in everything(wiki) and "falcon" not in everything(wiki)
    assert "* [About green-1](" in kept and "Read this and [that](" in kept and OTHER in kept  # the rest is as it was


@pytest.mark.parametrize("since", ["another note took its place", "it has another title"])
def test_an_archived_version_that_links_to_where_a_purged_note_was_does_not_keep_its_title(wiki: Wiki, since: str) -> None:
    # ARRANGE: no move follows the links of the archived versions
    wiki.ingest_many([doc("a.md", "red-1", SECRET), doc("b.md", "blue-1", OTHER)])
    notes = wiki.store.load().all_notes()
    blue, red = next(n for n in notes if "blue" in n.rel), next(n for n in notes if "red" in n.rel)
    wiki.store.link(blue, red)
    wiki.store.archive_note(blue)
    wiki.create_folder("/", "elsewhere", "Somewhere else.")
    moved = wiki.move_note(red.rel, "/elsewhere")
    if since == "it has another title":
        wiki.store.change_frontmatter(moved, lambda fm: fm.update(title="Crimson") is None)
    else:
        red.path.write_text(file_text(blue.path), encoding="utf-8")

    # ACT
    wiki.purge(KEY_A)

    # ASSERT
    assert "About red-1" not in everything(wiki)


def test_a_delete_leaves_the_archived_versions_of_the_other_notes_as_they_were(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", "red-1", SECRET), doc("b.md", "blue-1", OTHER)])
    blue, red = sorted(wiki.store.load().all_notes(), key=lambda n: n.rel)
    wiki.store.link(blue, red)
    version = wiki.cfg.bundle / wiki.store.archive_note(blue).lstrip("/")
    before = file_text(version)

    # ACT
    wiki.delete_note(red.rel)

    # ASSERT
    assert file_text(version) == before


# -- the log -------------------------------------------------------------------------------------------------------


def test_the_log_lines_naming_what_was_deleted_say_purged_and_one_purged_line_is_added_without_the_title(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", "red-1", SECRET), doc("b.md", "blue-1", OTHER)])
    created = [line for line in log_lines(wiki) if "red-1" in line]
    assert created, "the log should name the note about red-1"
    count = len(log_lines(wiki))

    # ACT
    report = wiki.purge(KEY_A, author="ada")

    # ASSERT
    lines = log_lines(wiki)
    assert report is not None and report.log_lines >= 1 and len(lines) == count + 1
    assert not any("red-1" in line or "a.md" in line or "falcon" in line for line in lines)
    assert any(line.startswith("* **Created**: [purged]") for line in lines)
    assert lines[0].startswith("* **Purged**: ") and lines[0].endswith(" · by ada") and "red" not in lines[0].lower()
    assert any("blue-1" in line for line in lines)  # the lines about the other note are as they were


def test_a_log_line_keeps_its_author_when_it_says_purged(bundle: Path) -> None:
    # ARRANGE
    wiki = make_wiki(bundle)
    wiki.author = "bob"
    wiki.ingest_many([doc("a.md", "red-1", SECRET)])

    # ACT
    wiki.purge(KEY_A, author="ada")

    # ASSERT
    lines = log_lines(wiki)
    assert any(" ".join(line.split()) == "* **Created**: [purged] · by bob" for line in lines)  # blanks make up the length
    assert lines[0].endswith(" · by ada")


def test_the_log_lines_of_a_note_that_moved_since_are_purged_by_its_title(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", "red-1", SECRET)])
    note = wiki.store.load().all_notes()[0]
    wiki.create_folder("/", "elsewhere", "Somewhere else.")
    wiki.move_note(note.rel, "/elsewhere")

    # ACT
    wiki.purge(KEY_A)

    # ASSERT
    assert not any("red-1" in line for line in log_lines(wiki))


# -- sync ----------------------------------------------------------------------------------------------------------


def folder_of(path: Path) -> Path:
    path.mkdir()
    (path / "a.md").write_text(f"topic: red-1\n{SECRET}", encoding="utf-8")
    (path / "b.md").write_text(f"topic: red-1\n{OTHER}", encoding="utf-8")
    return path


def test_a_sync_marks_a_removed_document_as_removed_and_keeps_its_notes_unless_told_to_purge(wiki: Wiki, tmp_path: Path) -> None:
    # ARRANGE
    folder = folder_of(tmp_path / "docs")
    source = LocalFolderSource(folder)
    sync(wiki, source)
    (folder / "a.md").unlink()

    # ACT
    kept = sync(wiki, source)

    # ASSERT
    assert kept.removed == 1 and SECRET in everything(wiki)


def test_a_sync_with_purge_removed_purges_what_was_removed_at_the_source(wiki: Wiki, tmp_path: Path) -> None:
    # ARRANGE
    folder = folder_of(tmp_path / "docs")
    source = LocalFolderSource(folder)
    sync(wiki, source)
    (folder / "a.md").unlink()

    # ACT
    report = sync(wiki, source, purge_removed=True)
    again = sync(wiki, source, purge_removed=True)

    # ASSERT
    assert (report.removed, report.errors, report.stopped) == (1, [], None)
    assert SECRET not in everything(wiki) and OTHER in everything(wiki) and errors(wiki.check()) == []
    assert (again.removed, again.created, again.merged) == (0, 0, 0)  # b is filed again already; nothing is done twice


def test_a_sync_with_purge_removed_skips_a_removal_of_something_never_filed(wiki: Wiki, tmp_path: Path) -> None:
    # ARRANGE
    folder = folder_of(tmp_path / "docs")
    (folder / "c.md").write_text("topic: blue-1\nnot filed yet", encoding="utf-8")
    source = LocalFolderSource(folder)
    sync(wiki, source)
    (folder / "c.md").unlink()
    wiki.purge("local:" + str(folder.resolve()) + ":c.md")

    # ACT
    report = sync(wiki, source, purge_removed=True)

    # ASSERT
    assert (report.removed, report.skipped) == (0, 1)


# -- the command line ----------------------------------------------------------------------------------------------


def test_the_command_asks_for_yes_and_then_prints_what_it_deleted(
    bundle: Path, wiki: Wiki, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # ARRANGE
    monkeypatch.setattr(cli, "make_wiki", lambda **_: wiki)
    wiki.ingest_many([doc("a.md", "red-1", SECRET), doc("b.md", "red-1", OTHER)])
    capsys.readouterr()

    # ACT
    refused = cli.main(["--bundle", str(bundle), "purge", KEY_A])
    said = capsys.readouterr().err
    still = SECRET in everything(wiki)
    done = cli.main(["--bundle", str(bundle), "purge", KEY_A, "--yes"])
    out = capsys.readouterr().out

    # ASSERT
    assert refused == 2 and "Nothing was done" in said and "1 other document" in said and still
    assert done == 0 and "deleted note: " in out and f"filed again: {KEY_B}" in out and "1 document(s) filed again" in out
    assert SECRET not in everything(wiki)
    assert lines_by(wiki, "Purged")[0].endswith(" · by " + (wiki.author or ""))


def lines_by(wiki: Wiki, verb: str) -> list[str]:
    return [line for line in log_lines(wiki) if line.startswith(f"* **{verb}**")]


def test_the_command_says_so_when_no_raw_copy_has_the_key(
    bundle: Path, wiki: Wiki, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # ARRANGE
    monkeypatch.setattr(cli, "make_wiki", lambda **_: wiki)

    # ACT
    code = cli.main(["--bundle", str(bundle), "purge", "test:acct:none.md", "--yes"])

    # ASSERT
    assert code == 1 and "no raw copy" in capsys.readouterr().err


def test_sync_has_a_purge_removed_flag(
    bundle: Path, wiki: Wiki, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # ARRANGE
    monkeypatch.setattr(cli, "make_wiki", lambda **_: wiki)
    folder = folder_of(tmp_path / "docs")
    assert cli.main(["--bundle", str(bundle), "sync", str(folder)]) == 0
    (folder / "a.md").unlink()

    # ACT
    code = cli.main(["--bundle", str(bundle), "sync", str(folder), "--purge-removed"])

    # ASSERT
    assert code == 0 and "removed 1" in capsys.readouterr().out and SECRET not in everything(wiki)


def test_the_command_says_what_is_pending_and_exits_with_3(
    bundle: Path, wiki: Wiki, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2.wiki import Purged

    monkeypatch.setattr(cli, "make_wiki", lambda **_: wiki)
    monkeypatch.setattr(wiki, "purge", lambda key, **_: Purged(notes=["a.md"], entries=2, pending=["index"]))
    code = cli.main(["--bundle", str(bundle), "purge", KEY_A, "--yes"])
    seen = capsys.readouterr()
    assert code == 3 and "2 entry(ies) of the journal forgotten" in seen.out and "still in: index" in seen.err


# -- the folders the document made -----------------------------------------------------------------------------------

MARKER = "zorblax"


def holding(wiki: Wiki, word: str) -> list[str]:
    """The files under the bundle (the model's cache and the hidden folders included) with `word`, in any case, in a byte of them. The
    lock files are left out: they hold no text, and on Windows one cannot be read while a thread of the wiki holds it."""
    found = word.encode()
    return [
        p.relative_to(wiki.cfg.bundle).as_posix()
        for p in sorted(wiki.cfg.bundle.rglob("*"))
        if p.suffix != ".lock" and p.is_file() and found in p.read_bytes().lower()
    ]


def folders_of(wiki: Wiki) -> list[str]:
    return [f.label for f in wiki.store.load().walk() if not f.is_root]


@pytest.mark.parametrize("indexed", [False, True], ids=["tree", "index"])
def test_no_word_the_model_wrote_for_a_purged_document_is_left_in_any_file_of_the_bundle(wiki: Wiki, indexed: bool) -> None:
    # ARRANGE: the folder's name and description, the note's title, summary and tags are all made of the marker
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    assert holding(wiki, MARKER) and (wiki.cfg.bundle / MARKER).is_dir()
    if indexed:
        complete(wiki)

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [f"/{MARKER}"] and report.described == []
    assert holding(wiki, MARKER) == [] and not (wiki.cfg.bundle / MARKER).exists()
    assert OTHER in everything(wiki) and folders_of(wiki) == ["/blue"] and errors(wiki.check()) == []


def test_a_purge_takes_the_note_out_of_the_conflicts_noted_and_leaves_the_others(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    root = wiki.cfg.bundle
    txn._note_conflicts(root, {n.rel: "it was changed after the interrupted filing" for n in wiki.store.load().all_notes()})
    read, wipe = txn._read, txn.wipe

    def held(path: Path) -> bytes | None:
        if path.parent.name == "blue":
            raise PermissionError(13, "held by another program")
        return read(path)

    def wiped(where: Path) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(txn, "_read", held)
            wipe(where)

    monkeypatch.setattr(txn, "wipe", wiped)
    wiki.purge(KEY_A)

    assert holding(wiki, MARKER) == []
    assert [rel.partition("/")[0] for rel, _ in txn.conflicts(root)] == ["blue"]


def test_a_purge_while_a_program_holds_the_conflicts_says_so_and_the_filer_empties_them_later(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    root = wiki.cfg.bundle
    txn._note_conflicts(root, {n.rel: "changed" for n in wiki.store.load().all_notes()})
    read = txn._read

    def held(path: Path) -> bytes | None:
        if path.name == "conflicts":
            raise PermissionError(13, "held by another program")
        return read(path)

    with monkeypatch.context() as patch:
        patch.setattr(txn, "_read", held)
        report = wiki.purge(KEY_A)

    assert report is not None and "undo" in report.pending and holding(wiki, MARKER) == [txn.CONFLICTS_FILE]
    wiki._start_filer()
    for _ in range(300):
        if MARKER not in (root / txn.CONFLICTS_FILE).read_text(encoding="utf-8"):
            break
        time.sleep(0.1)
    wiki.close()  # the files the filer locks cannot be read while it runs (Windows)
    assert holding(wiki, MARKER) == [] and [rel.partition("/")[0] for rel, _ in txn.conflicts(root)] == ["blue"]


def test_a_purge_names_the_folder_that_keeps_the_images_of_a_write_that_was_not_undone(
    wiki: Wiki, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # ARRANGE: a write that touches the note and a folder kept elsewhere through a link, and does not end
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    root = wiki.cfg.bundle
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere/f.md").write_text("x", encoding="utf-8")
    link_folder(root / "linked", tmp_path / "elsewhere")
    note = next(n for n in wiki.store.load().all_notes() if n.rel.startswith(MARKER))
    monkeypatch.setattr(cli, "make_wiki", lambda **_: wiki)
    section = txn.Txn(root, id=None)
    section.before_write(root / "linked/f.md", b"y")
    section.before_write(note.path, b"z")
    wiki.store.init()

    # ACT
    code = cli.main(["--bundle", str(root), "purge", KEY_A, "--yes"])

    # ASSERT
    [aside] = txn.asides(root)
    assert {rel.rpartition("/")[0] for rel in holding(wiki, MARKER)} == {aside, f"{aside}/trash"}
    assert code == 0 and f"delete it by hand: {aside}" in capsys.readouterr().err
    shutil.rmtree(root / aside)
    assert holding(wiki, MARKER) == []


def test_a_conflict_noted_after_a_purge_cut_as_it_shortened_the_file_is_not_lost(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    root = wiki.cfg.bundle
    gone, stays = sorted((n.rel for n in wiki.store.load().all_notes()), reverse=True)
    txn._note_conflicts(root, {gone: "changed"})
    (root / gone).unlink()

    ftruncate = os.ftruncate

    def cut(fd: int, size: int) -> None:
        if os.path.samestat(os.fstat(fd), os.stat(root / txn.CONFLICTS_FILE)):
            raise OSError("the power went")
        ftruncate(fd, size)

    with monkeypatch.context() as patch, pytest.raises(OSError, match="the power went"), wiki.store.lock(undo=False):
        patch.setattr(os, "ftruncate", cut)
        txn.wipe(root)
    txn._note_conflicts(root, {stays: "changed"})

    assert txn.conflicts(root) == [(stays, "changed")]


def test_a_dry_run_names_the_folders_that_a_purge_removes(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    before = everything(wiki)

    # ACT
    dry = wiki.purge(KEY_A, dry_run=True)
    assert everything(wiki) == before and (wiki.cfg.bundle / MARKER).is_dir()
    real = wiki.purge(KEY_A)

    # ASSERT
    assert dry is not None and real is not None and dry.folders == real.folders == [f"/{MARKER}"]
    assert dry.described == real.described


def test_the_log_lines_of_the_folder_removed_say_purged_with_their_author_and_those_of_other_folders_stay(bundle: Path) -> None:
    # ARRANGE
    wiki = make_wiki(bundle)
    wiki.author = "bob"
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    created = [line for line in log_lines(wiki) if line.startswith("* **Created folder**")]
    assert len(created) == 2

    # ACT
    report = wiki.purge(KEY_A, author="ada")

    # ASSERT
    lines = log_lines(wiki)
    assert report is not None and not any(MARKER in line for line in lines)
    assert any(" ".join(line.split()) == "* **Created folder**: [purged] · by bob" for line in lines)
    assert sum(1 for line in lines if line.startswith("* **Created folder**") and "blue" in line) == 1


def test_a_folder_made_by_filing_with_a_note_of_another_document_stays_and_the_report_says_its_description_may_be_the_documents(
    wiki: Wiki,
) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", f"{MARKER}-2", OTHER)])
    assert folders_of(wiki) == [f"/{MARKER}"] and len(wiki.store.load().all_notes()) == 2

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [] and report.described == [f"/{MARKER}"]
    assert folders_of(wiki) == [f"/{MARKER}"] and len(wiki.store.load().all_notes()) == 1 and OTHER in everything(wiki)
    assert errors(wiki.check()) == []


def test_a_folder_a_person_made_stays_when_the_note_filed_in_it_is_purged(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET)])
    wiki.create_folder("/", "mine", "Kept by hand.")
    wiki.move_note(wiki.store.load().all_notes()[0].rel, "/mine")

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [] and report.described == ["/mine"]
    assert "/mine" in folders_of(wiki) and "Kept by hand." in everything(wiki)


def test_a_folder_made_by_filing_that_a_person_described_stays(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET)])
    wiki.describe_folder(f"/{MARKER}", "My own words.")

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [] and report.described == [f"/{MARKER}"]
    assert folders_of(wiki) == [f"/{MARKER}"] and "My own words." in everything(wiki)


def test_a_folder_an_earlier_version_made_stays_because_nothing_says_a_person_did_not(wiki: Wiki) -> None:
    # ARRANGE: the marker is what the version that made the folder did not write
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET)])
    (wiki.cfg.bundle / MARKER / FILED).unlink()

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [] and report.described == [f"/{MARKER}"]
    assert folders_of(wiki) == [f"/{MARKER}"]


def test_a_folder_that_holds_a_file_that_is_not_a_note_stays(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET)])
    (wiki.cfg.bundle / MARKER / "figure.png").write_bytes(b"png")

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [] and (wiki.cfg.bundle / MARKER / "figure.png").exists()


def test_the_folders_made_by_filing_that_hold_only_the_notes_deleted_go_together_with_the_ones_below(wiki: Wiki) -> None:
    # ARRANGE: a chain of folders, each made by filing, with the note at the bottom
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    note = wiki.store.load().find(MARKER).all_notes()[0]  # type: ignore[union-attr]
    with wiki.store.lock():
        top = wiki.store.load().find(MARKER)
        assert top is not None
        low, _ = wiki.store.create_folder(top, "deeper", "Under it.", filed=True)
        wiki.store.move_note(note.rel, f"/{low.rel}")

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [f"/{MARKER}", f"/{MARKER}/deeper"]
    assert folders_of(wiki) == ["/blue"] and holding(wiki, MARKER) == [] and errors(wiki.check()) == []


def test_a_folder_a_person_made_inside_one_made_by_filing_keeps_both(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET)])
    wiki.create_folder(f"/{MARKER}", "mine", "Kept by hand.")

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [] and folders_of(wiki) == [f"/{MARKER}", f"/{MARKER}/mine"]


def test_the_other_documents_of_a_fused_note_are_filed_again_after_its_folder_went(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", f"{MARKER}-1", OTHER)])

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [f"/{MARKER}"] and report.refiled == [KEY_B] and report.errors == []
    assert OTHER in everything(wiki) and SECRET not in everything(wiki) and errors(wiki.check()) == []


# -- a folder that cannot go, and a folder a person changed -------------------------------------------------------------------


def refuse_rmdir(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """The system refuses to delete the folder called `name` (a program holds it open), as Windows does."""
    real = os.rmdir

    def rmdir(path: str | os.PathLike[str], *args: object, **kwargs: object) -> None:
        if Path(path).name == name:
            raise PermissionError(32, "in use by another process")
        real(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "rmdir", rmdir)


def test_a_folder_the_system_will_not_delete_does_not_stop_the_purge_and_is_reported_as_left(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    refuse_rmdir(monkeypatch, MARKER)

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT: the text is gone, in every file and in the index and the log; what is left is an empty folder
    assert report is not None and report.left == [f"/{MARKER}"] and report.folders == [] and report.described == []
    assert holding(wiki, MARKER) == [] and list((wiki.cfg.bundle / MARKER).iterdir()) == []
    assert SECRET not in everything(wiki) and not any(MARKER in line for line in log_lines(wiki))
    assert raw_keys(wiki) == [KEY_B] and OTHER in everything(wiki)


def test_a_system_file_whose_image_cannot_be_kept_does_not_stop_the_purge(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    # ARRANGE: another program holds Thumbs.db and lets nobody read it
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    held = wiki.cfg.bundle / MARKER / "Thumbs.db"
    held.write_bytes(b"thumbnails")
    read = txn._read

    def refuse(path: Path) -> bytes | None:
        if Path(path).name == held.name:
            raise PermissionError(13, "the file is used by another process", str(path))
        return read(path)

    monkeypatch.setattr(txn, "_read", refuse)

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.left == [f"/{MARKER}"] and [p.name for p in held.parent.iterdir()] == [held.name]
    assert SECRET not in everything(wiki) and not any(MARKER in line for line in log_lines(wiki))


def test_a_folder_that_cannot_go_is_dry_run_as_one_that_goes_and_a_folder_beside_it_goes_all_the_same(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ARRANGE: two documents about two topics, the purge of the first meets a folder it cannot delete
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    refuse_rmdir(monkeypatch, "blue")

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT: the folder it can delete goes, the other is not its business
    assert report is not None and report.folders == [f"/{MARKER}"] and report.left == []
    assert (wiki.cfg.bundle / "blue").is_dir() and not (wiki.cfg.bundle / MARKER).exists()


@pytest.mark.skipif(os.name != "nt", reason="the read-only mark of a folder and a file blocks their deletion on Windows only")
def test_a_read_only_folder_and_file_are_deleted_all_the_same(wiki: Wiki) -> None:
    # ARRANGE: as a synchronisation client may leave them
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    folder = wiki.cfg.bundle / MARKER
    os.chmod(folder / "index.md", stat.S_IREAD)
    os.chmod(folder, stat.S_IREAD)

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [f"/{MARKER}"] and report.left == [] and not folder.exists()
    assert holding(wiki, MARKER) == [] and errors(wiki.check()) == []


@pytest.mark.skipif(os.name != "nt", reason="a program's current folder blocks its deletion on Windows only")
def test_a_folder_that_a_process_has_as_its_current_folder_is_left_and_the_text_is_gone(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", "blue-1", OTHER)])
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=wiki.cfg.bundle / MARKER)
    try:
        time.sleep(0.5)

        # ACT
        report = wiki.purge(KEY_A)
    finally:
        holder.kill()
        holder.wait()

    # ASSERT
    assert report is not None and report.left == [f"/{MARKER}"] and holding(wiki, MARKER) == []
    assert SECRET not in everything(wiki) and raw_keys(wiki) == [KEY_B]


def test_a_folder_whose_description_a_person_edited_in_the_index_stays(wiki: Wiki) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET)])
    index = wiki.cfg.bundle / "index.md"
    index.write_text(index.read_text(encoding="utf-8").replace(f"Notes on {MARKER}.", "Mine now."), encoding="utf-8")

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [] and report.described == [f"/{MARKER}"] and "Mine now." in everything(wiki)


def test_the_mark_of_a_folder_holds_no_word_of_it(wiki: Wiki) -> None:
    # ARRANGE / ACT
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET)])

    # ASSERT
    mark = (wiki.cfg.bundle / MARKER / FILED).read_bytes()
    assert mark and MARKER.encode() not in mark.lower() and b"Notes" not in mark


def test_a_mark_with_no_content_still_lets_the_folder_go(wiki: Wiki) -> None:
    # ARRANGE: no hash to compare
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET)])
    (wiki.cfg.bundle / MARKER / FILED).write_bytes(b"")

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [f"/{MARKER}"]


@pytest.mark.parametrize("change", ["rename", "close", "reopen", "merge", "move"])
def test_a_folder_a_person_renamed_closed_moved_or_merged_into_is_hers_and_stays(wiki: Wiki, change: str) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET)])
    where = f"/{MARKER}"
    if change == "rename":
        where = wiki.rename_root(where, "mine").label
    elif change == "close":
        wiki.set_routable(where, False)
    elif change == "reopen":
        wiki.set_routable(where, False)
        wiki.set_routable(where, True)
    elif change == "merge":
        wiki.create_folder("/", "other", "Another one.")
        wiki.merge_roots("/other", where)
    else:
        wiki.create_folder("/", "box", "A box.")
        wiki.store.move_folder(MARKER, "box/inner")
        where = "/box/inner"

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [] and where in folders_of(wiki)


@pytest.mark.parametrize("name", [".DS_Store", "Thumbs.db", "desktop.ini", "._figure"])
def test_the_files_of_the_system_in_a_folder_do_not_keep_it(wiki: Wiki, name: str) -> None:
    # ARRANGE
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET)])
    (wiki.cfg.bundle / MARKER / name).write_bytes(b"x")

    # ACT
    report = wiki.purge(KEY_A)

    # ASSERT
    assert report is not None and report.folders == [f"/{MARKER}"] and not (wiki.cfg.bundle / MARKER).exists()


def test_the_command_prints_the_folders_deleted_kept_and_left_without_yes_and_with_it(
    bundle: Path, wiki: Wiki, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # ARRANGE: one folder goes, one stays (another note in it), one cannot be deleted
    monkeypatch.setattr(cli, "make_wiki", lambda **_: wiki)
    wiki.ingest_many([doc("a.md", f"{MARKER}-1", SECRET), doc("b.md", f"{MARKER}-2", OTHER)])
    wiki.ingest_many([doc("c.md", "gone-1", "the pink owl")])
    wiki.create_folder("/", "stuck", "Held open.")
    capsys.readouterr()

    # ACT / ASSERT: the dry run
    assert cli.main(["--bundle", str(bundle), "purge", KEY_A]) == 2
    err = capsys.readouterr().err
    assert f"folder kept, its description may come from the document: /{MARKER}" in err and f'llmwiki2 describe /{MARKER} "..."' in err
    assert cli.main(["--bundle", str(bundle), "purge", KEY_C]) == 2
    assert "folder would delete: /gone" in capsys.readouterr().out

    # ACT / ASSERT: the real one, with the folder refused
    refuse_rmdir(monkeypatch, "gone")
    assert cli.main(["--bundle", str(bundle), "purge", KEY_C, "--yes"]) == 0
    captured = capsys.readouterr()
    assert "folder left, empty, delete it by hand" in captured.err and "/gone" in captured.err
    monkeypatch.undo()
    monkeypatch.setattr(cli, "make_wiki", lambda **_: wiki)
    assert cli.main(["--bundle", str(bundle), "purge", KEY_A, "--yes"]) == 0
    captured = capsys.readouterr()
    assert f"folder kept, its description may come from the document: /{MARKER}" in captured.err
