# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A folder synced again after a rebuild: a file gone meanwhile is found gone, marked and never purged; nothing else is taken for gone."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from llmw2 import Item, LocalFolderSource, Origin, SyncReport, Wiki, cli, import_notes, sync
from llmw2.bundle import origin_index, txn
from llmw2.bundle.filelock import FileLock
from llmw2.bundle.origin import content_hash
from llmw2.errors import InputError, ModelError
from llmw2.sources import ChangeBatch, documents, local
from llmw2.sources.sync import _state_path
from tests.wiki.fakes import ContentLLM
from tests.wiki.office_files import xlsx
from tests.wiki.test_path_safety import link_folder
from tests.wiki.test_remember import make


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    return fill(tmp_path / "docs", "a", "b", "sub/c")


@pytest.fixture
def wiki(bundle: Path, docs: Path) -> Iterator[Wiki]:
    w, _ = make(bundle)
    assert sync(w, LocalFolderSource(docs)).created == 3
    yield w
    w.close()


def fill(folder: Path, *names: str) -> Path:
    for name in names:
        path = folder / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"topic: {folder.name}-{name.replace('/', '-')}\nThe price of {name} is {'1' * len(name)}.", "utf-8")
    return folder


def removed(wiki: Wiki) -> dict[str, bool]:
    keys = wiki.store.origin_keys("")
    return {key.rpartition(":")[2]: record.removed for key in keys if (record := wiki.origin(key)) is not None}


def notes(wiki: Wiki) -> int:
    return len(wiki.store.load().all_notes())


both = pytest.mark.parametrize("purge", [False, True])


@both
@pytest.mark.parametrize("times", [1, 2])
def test_a_file_gone_around_a_rebuild_is_marked_and_not_purged(
    wiki: Wiki, docs: Path, purge: bool, times: int, capsys: pytest.CaptureFixture[str]
) -> None:
    (docs / "b.md").unlink()
    for _ in range(times):
        wiki.rebuild(wiki.raw_items())

    report = sync(wiki, LocalFolderSource(docs), purge_removed=purge)

    assert (report.removed, report.created, report.errors) == (1, 0, [])
    assert removed(wiki) == {"a.md": False, "b.md": True, "sub/c.md": False} and notes(wiki) == 3
    assert [path for path, _ in report.warnings] == (["b.md"] if purge else [])
    cli._report(report, False, "stopped")
    assert ("b.md: gone since before a rebuild: its text is still in the wiki, marked as removed" in capsys.readouterr().err) is purge
    again = sync(wiki, LocalFolderSource(docs), purge_removed=purge)
    assert (again.removed, again.warnings, notes(wiki)) == (0, [], 3)


def test_a_file_gone_after_the_sync_that_follows_is_purged_as_always(wiki: Wiki, docs: Path) -> None:
    wiki.rebuild(wiki.raw_items())
    sync(wiki, LocalFolderSource(docs), purge_removed=True)
    (docs / "b.md").unlink()
    assert sync(wiki, LocalFolderSource(docs), purge_removed=True).removed == 1
    assert removed(wiki) == {"a.md": False, "sub/c.md": False} and notes(wiki) == 2


@both
def test_a_folder_that_is_empty_now_marks_nothing(wiki: Wiki, docs: Path, purge: bool) -> None:
    wiki.rebuild(wiki.raw_items())
    shutil.rmtree(docs)
    docs.mkdir()  # as a drive that is not mounted
    with pytest.raises(InputError, match="nothing was done"):
        sync(wiki, LocalFolderSource(docs), purge_removed=purge)
    assert set(removed(wiki).values()) == {False} and notes(wiki) == 3


@both
def test_a_subfolder_that_does_not_open_marks_nothing(wiki: Wiki, docs: Path, purge: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki.rebuild(wiki.raw_items())
    real = os.scandir

    def closed(path: Any = ".") -> Any:
        if Path(path) == docs.resolve() / "sub":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", closed)
    with pytest.raises(OSError, match="cannot be opened"):
        sync(wiki, LocalFolderSource(docs), purge_removed=purge)
    monkeypatch.undo()
    assert set(removed(wiki).values()) == {False} and notes(wiki) == 3


@both
def test_a_file_behind_a_link_now_is_not_marked(wiki: Wiki, docs: Path, tmp_path: Path, purge: bool) -> None:
    wiki.rebuild(wiki.raw_items())
    (docs / "sub").rename(tmp_path / "elsewhere")
    link_folder(docs / "sub", tmp_path / "elsewhere")
    assert sync(wiki, LocalFolderSource(docs), purge_removed=purge).removed == 0
    assert set(removed(wiki).values()) == {False} and notes(wiki) == 3


@both
def test_a_file_renamed_in_its_letter_case_only_is_not_marked(wiki: Wiki, docs: Path, purge: bool) -> None:
    wiki.rebuild(wiki.raw_items())
    (docs / "a.md").rename(docs / "A.md")
    assert sync(wiki, LocalFolderSource(docs), purge_removed=purge).removed == 0
    assert set(removed(wiki).values()) == {False} and notes(wiki) == 3


@both
def test_what_came_from_elsewhere_is_not_marked(wiki: Wiki, docs: Path, tmp_path: Path, purge: bool) -> None:
    other = fill(tmp_path / "docs2", "x", "y")
    sync(wiki, LocalFolderSource(other))
    wiki.remember("topic: told-1\nThe door is green.", key="told").wait(30)
    wiki.drain(30)
    (other / "y.md").unlink()
    wiki.rebuild(wiki.raw_items())
    assert sync(wiki, LocalFolderSource(docs), purge_removed=purge).removed == 0
    assert set(removed(wiki).values()) == {False} and notes(wiki) == 6
    assert sync(wiki, LocalFolderSource(other), purge_removed=purge).removed == 1
    assert [key for key, gone in removed(wiki).items() if gone] == ["y.md"] and notes(wiki) == 6


@both
def test_a_listing_stopped_half_way_goes_on_and_purges_nothing(
    wiki: Wiki, docs: Path, purge: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    (docs / "b.md").unlink()
    wiki.rebuild(wiki.raw_items())
    monkeypatch.setattr(local, "PAGE", 1)

    class Cut(LocalFolderSource):
        asked = 0

        def changes(self, cursor: str | None) -> ChangeBatch:
            self.asked += 1
            if self.asked == 2:
                raise OSError("the drive went away")
            return super().changes(cursor)

    with pytest.raises(OSError, match="went away"):
        sync(wiki, Cut(docs), purge_removed=purge)
    assert set(removed(wiki).values()) == {False}
    assert sync(wiki, LocalFolderSource(docs), purge_removed=purge).removed == 1
    assert removed(wiki) == {"a.md": False, "b.md": True, "sub/c.md": False} and notes(wiki) == 3


@both
def test_the_sheets_of_a_spreadsheet_follow_their_file(wiki: Wiki, docs: Path, purge: bool) -> None:
    (docs / "book.xlsx").write_bytes(xlsx({"Prices": [["topic: sheet-1", "The bolt costs 7."]]}))
    sync(wiki, LocalFolderSource(docs))
    held = notes(wiki)
    wiki.rebuild(wiki.raw_items())
    again = sync(wiki, LocalFolderSource(docs), purge_removed=purge)
    assert (again.created, again.merged, again.removed) == (0, 0, 0)
    wiki.rebuild(wiki.raw_items())
    (docs / "book.xlsx").unlink()
    assert sync(wiki, LocalFolderSource(docs), purge_removed=purge).removed == 1
    assert [key for key, gone in removed(wiki).items() if gone] == ["book.xlsx#Prices"] and notes(wiki) == held


def test_the_cursor_of_another_connector_goes_with_a_rebuild(wiki: Wiki) -> None:
    folder = wiki.cfg.bundle / ".llmw2" / "sync"
    for name, cursor in (("local-drive-1", '{"token": "abc-12"}'), ("mine-x-2", '{"a": "1-2"}'), ("local-3", "not JSON")):
        (folder / f"{name}.json").write_text(json.dumps({"cursor": cursor}), "utf-8")
    wiki.rebuild(wiki.raw_items())
    assert len(list(folder.glob("*.json"))) == 1


def test_a_purged_file_that_is_ignored_does_not_come_back_with_a_rebuild(wiki: Wiki, docs: Path) -> None:
    (docs / ".gitignore").write_text("sub/\n", "utf-8")
    wiki.purge(f"local:{docs.resolve()}:sub/c.md")
    wiki.rebuild(wiki.raw_items())
    assert sync(wiki, LocalFolderSource(docs)).created == 0
    assert set(removed(wiki)) == {"a.md", "b.md"}


@both
def test_a_file_under_a_hidden_name_is_not_marked(wiki: Wiki, docs: Path, purge: bool) -> None:
    fill(docs, ".kept/d")  # in the cursor of a version that listed hidden names
    text = (docs / ".kept" / "d.md").read_text("utf-8")
    wiki.ingest(text, origin=Origin("local", str(docs.resolve()), ".kept/d.md"))
    [state] = (wiki.cfg.bundle / ".llmw2" / "sync").glob("local-*.json")
    seen = json.loads(json.loads(state.read_text("utf-8"))["cursor"])
    state.write_text(json.dumps({"cursor": json.dumps(seen | {".kept/d.md": "1-1"})}), "utf-8")
    wiki.rebuild(wiki.raw_items())
    assert sync(wiki, LocalFolderSource(docs), purge_removed=purge).removed == 0
    assert set(removed(wiki).values()) == {False} and notes(wiki) == 4


@both
def test_a_folder_only_imported_is_not_marked_when_it_is_synced(wiki: Wiki, docs: Path, tmp_path: Path, purge: bool) -> None:
    vault = fill(tmp_path / "vault", "x", "y")  # its notes have the keys a sync of the folder gives
    import_notes(wiki, vault)
    (vault / "y.md").unlink()
    wiki.rebuild(wiki.raw_items(), imported=True)
    for folder in (docs, vault):
        assert sync(wiki, LocalFolderSource(folder), purge_removed=purge).removed == 0
    assert set(removed(wiki)) == {"a.md", "b.md", "sub/c.md", "x.md", "y.md"} and set(removed(wiki).values()) == {False}


@both
def test_a_document_marked_before_a_rebuild_keeps_its_mark_until_it_comes_back(wiki: Wiki, docs: Path, purge: bool) -> None:
    held = (docs / "a.md").read_text("utf-8")
    (docs / "a.md").unlink()
    assert sync(wiki, LocalFolderSource(docs)).removed == 1
    for _ in range(2):
        wiki.rebuild(wiki.raw_items())
        assert {rel for rel, gone in removed(wiki).items() if gone} == {"a.md"} and notes(wiki) == 3
        assert sync(wiki, LocalFolderSource(docs), purge_removed=purge) == SyncReport(skipped=2)
    (docs / "a.md").write_text(held, "utf-8")
    sync(wiki, LocalFolderSource(docs), purge_removed=purge)
    assert set(removed(wiki).values()) == {False} and notes(wiki) == 3


def test_a_document_marked_as_removed_keeps_its_mark_when_a_purge_files_it_again(wiki: Wiki) -> None:
    first, second = Origin("mail", "me", "1"), Origin("mail", "me", "2")
    for origin, line in ((first, "one"), (second, "two")):  # one topic: one note
        wiki.ingest(f"topic: pump-1\n{line}", origin=origin)
    wiki.mark_removed(second.key)
    report = wiki.purge(first.key)
    assert report is not None and len(report.refiled) == 1
    assert (record := wiki.origin(second.key)) is not None and record.removed and record.notes


# -- a rebuild from the folder that stops --------------------------------------------------------------


def rel_of(item: Item) -> str:
    return item.origin.id if item.origin else ""


def away() -> bytes:
    raise OSError("the drive went away")


def stopped(wiki: Wiki, docs: Path, *left: str) -> None:
    """A rebuild from the folder, where .gitignore hides sub/ now, that stops with the documents `left`, the last ones, to file still."""
    (docs / ".gitignore").write_text("sub/\n", "utf-8")
    items = documents(LocalFolderSource(docs), wiki)
    assert {rel_of(item) for item in items} == {"a.md", "b.md", "sub/c.md"}
    report = wiki.rebuild([*(replace(i, fetch=away) if rel_of(i) in left else i for i in items), Item("z.md", fetch=away)])
    assert report.stopped and set(removed(wiki)) == {"a.md", "b.md", "sub/c.md"} - set(left)


@pytest.mark.parametrize("cursor", [True, False])
@pytest.mark.parametrize("times", [1, 2])
@pytest.mark.parametrize("then", ["rebuild", "sync"])
def test_a_file_the_rules_hide_is_filed_when_a_rebuild_that_stopped_goes_on(
    wiki: Wiki, docs: Path, cursor: bool, times: int, then: str
) -> None:
    if not cursor:
        shutil.rmtree(wiki.cfg.bundle / ".llmw2" / "sync")
    for _ in range(times):
        stopped(wiki, docs, "b.md", "sub/c.md")
    fill(docs, "sub/new")  # never taken: it stays out
    if then == "sync":
        assert sync(wiki, LocalFolderSource(docs)).created == 2
    assert wiki.rebuild(documents(LocalFolderSource(docs), wiki)).stopped is None
    assert removed(wiki) == {"a.md": False, "b.md": False, "sub/c.md": False} and notes(wiki) == 3
    assert sync(wiki, LocalFolderSource(docs)).created == 0


@pytest.mark.parametrize("filed", [True, False])
@pytest.mark.parametrize("then", ["rebuild", "sync"])
def test_a_purge_after_a_rebuild_that_stopped_is_for_good(wiki: Wiki, docs: Path, filed: bool, then: str) -> None:
    stopped(wiki, docs, *([] if filed else ["b.md", "sub/c.md"]))
    assert (wiki.purge(f"local:{docs.resolve()}:sub/c.md") is not None) is filed
    if then == "sync":
        sync(wiki, LocalFolderSource(docs))
    wiki.rebuild(documents(LocalFolderSource(docs), wiki))
    assert set(removed(wiki)) == {"a.md", "b.md"}


@pytest.mark.parametrize("then", ["rebuild", "sync"])
@pytest.mark.parametrize(("what", "filed"), [("note", True), ("note", False), ("folder", True), ("wiki", True), ("wiki", False)])
def test_a_hidden_file_deleted_after_a_rebuild_that_stopped_does_not_come_back(
    wiki: Wiki, docs: Path, what: str, filed: bool, then: str
) -> None:
    stopped(wiki, docs, *([] if filed else ["b.md", "sub/c.md"]))
    path = next(n.rel for n in wiki.store.load().all_notes() if f"The price of {'sub/c' if filed else 'a'} is" in n.body)
    if what == "wiki":
        wiki.clear()
        assert wiki.check() == []  # no rebuild to run again
    else:
        wiki.delete_note(path) if what == "note" else wiki.delete_folder("/" + path.split("/")[0])
    if then == "sync":
        sync(wiki, LocalFolderSource(docs))
    wiki.rebuild(documents(LocalFolderSource(docs), wiki))
    # the folder lists a.md: it is filed again. Of sub/c.md nothing was deleted when it was still to file
    assert set(removed(wiki)) == {"a.md", "b.md"} | ({"sub/c.md"} if (what, filed) == ("note", False) else set())


@pytest.mark.parametrize("left", [(), ("sub/c.md",)])
def test_a_wiki_emptied_while_a_rebuild_runs_keeps_its_mark(wiki: Wiki, docs: Path, left: tuple[str, ...]) -> None:
    stopped(wiki, docs, *left)
    with FileLock(wiki.store.root / ".llmw2" / "journal" / "rebuild.lock"):
        wiki.clear()
    assert ["a rebuild did not finish" in str(problem) for problem in wiki.check()] == [True]
    sync(wiki, LocalFolderSource(docs))
    assert set(removed(wiki)) == {"a.md", "b.md"}


def test_a_wiki_emptied_by_a_process_that_dies_does_not_take_a_hidden_file_back(
    wiki: Wiki, docs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def dies(root: Path) -> None:
        raise RuntimeError("died")

    stopped(wiki, docs, "sub/c.md")
    with monkeypatch.context() as patch:
        patch.setattr(txn, "clear_rebuild", dies)
        with pytest.raises(RuntimeError, match="died"):
            wiki.clear()
    sync(wiki, LocalFolderSource(docs))
    assert set(removed(wiki)) == {"a.md", "b.md"}


def test_a_note_deleted_while_a_rebuild_ends_does_not_leave_its_mark(wiki: Wiki, docs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reading, cleared, flush, mark, clear = threading.Event(), threading.Event(), txn.sync_tree, txn.mark_rebuild, txn.clear_rebuild

    def slow_mark(root: Path, **kept: Any) -> Any:  # the delete has read the mark, and is about to write it
        reading.set()
        cleared.wait(0.5)
        return mark(root, **kept)

    def then_clear(root: Path) -> None:
        clear(root)
        cleared.set()

    def ending(root: Path) -> None:
        flush(root)
        monkeypatch.setattr(txn, "mark_rebuild", slow_mark)
        path = next(n.rel for n in wiki.store.load().all_notes())
        threads.append(threading.Thread(target=wiki.delete_note, args=(path,)))
        threads[0].start()
        assert reading.wait(30)

    threads: list[threading.Thread] = []
    monkeypatch.setattr(txn, "sync_tree", ending)
    monkeypatch.setattr(txn, "clear_rebuild", then_clear)
    assert wiki.rebuild(documents(LocalFolderSource(docs), wiki)).stopped is None
    threads[0].join(30)
    assert notes(wiki) == 2 and wiki.check() == []


def test_the_sheets_of_a_hidden_spreadsheet_are_filed_when_a_rebuild_that_stopped_goes_on(wiki: Wiki, docs: Path) -> None:
    (docs / "sub" / "book.xlsx").write_bytes(xlsx({"Q#1": [["topic: sheet-1", "The bolt costs 7."]]}))
    sync(wiki, LocalFolderSource(docs))
    (docs / ".gitignore").write_text("sub/\n", "utf-8")
    assert wiki.rebuild([replace(item, fetch=away) for item in documents(LocalFolderSource(docs), wiki)]).stopped
    wiki.rebuild(documents(LocalFolderSource(docs), wiki))
    assert set(removed(wiki)) == {"a.md", "b.md", "sub/c.md", "sub/book.xlsx#Q#1"}


def test_a_rebuild_of_the_wiki_s_copies_that_stops_too_forgets_none_of_them(wiki: Wiki, docs: Path) -> None:
    stopped(wiki, docs, "b.md", "sub/c.md")
    assert isinstance(wiki.llm, ContentLLM)
    wiki.llm.fail_on = {"price of a": ModelError("down")}
    assert wiki.rebuild(wiki.raw_items()).stopped
    assert {rel_of(item) for item in documents(LocalFolderSource(docs), wiki)} == {"a.md", "b.md", "sub/c.md"}


@pytest.mark.parametrize("filed", [True, False, None])
def test_a_private_file_at_the_path_of_one_gone_does_not_enter_after_a_rebuild_that_stopped(
    wiki: Wiki, docs: Path, filed: bool | None
) -> None:
    if filed is None:  # gone before the rebuild
        (docs / "sub" / "c.md").unlink()
        assert wiki.rebuild([replace(item, fetch=away) for item in documents(LocalFolderSource(docs), wiki)]).stopped
        (docs / ".gitignore").write_text("sub/\n", "utf-8")
    else:
        stopped(wiki, docs, *([] if filed else ["b.md", "sub/c.md"]))
        (docs / "sub" / "c.md").unlink()
        sync(wiki, LocalFolderSource(docs))
    fill(docs, "sub/c")
    for _ in range(2):
        sync(wiki, LocalFolderSource(docs))
    assert removed(wiki) == {"a.md": False, "b.md": False} | ({"sub/c.md": True} if filed else {})
    assert "sub/c.md" not in {rel_of(item) for item in documents(LocalFolderSource(docs), wiki)}


@pytest.mark.parametrize("how", ["never synced", "filed by a rebuild after the last sync"])
@pytest.mark.parametrize("moved", [False, True])
def test_a_file_that_no_sync_listed_is_found_gone_after_a_rebuild_that_stopped(wiki: Wiki, docs: Path, how: str, moved: bool) -> None:
    if how == "never synced":
        shutil.rmtree(wiki.cfg.bundle / ".llmw2" / "sync")
    else:
        fill(docs, "sub/d")
        wiki.rebuild(documents(LocalFolderSource(docs), wiki))
    (docs / ".gitignore").write_text("sub/\n", "utf-8")
    items = documents(LocalFolderSource(docs), wiki)
    assert wiki.rebuild([replace(item, fetch=away) for item in items]).stopped
    gone = docs / items[-1].origin.id if items[-1].origin else docs
    assert gone.parent.name == "sub"
    gone.rename(docs / "moved.md") if moved else gone.unlink()
    sync(wiki, LocalFolderSource(docs))
    fill(docs, f"sub/{gone.stem}")  # another, private
    sync(wiki, LocalFolderSource(docs))
    assert set(removed(wiki)) == {rel_of(item) for item in items[:-1]} | ({"moved.md"} if moved else set())


def test_a_sync_reads_only_the_raw_copies_written_since_the_one_before(
    wiki: Wiki, docs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw, read, parse = wiki.store.root / "raw", [], origin_index._parse_copy

    def counted(name: str, entry: Any) -> Any:
        read.append(name)
        return parse(name, entry)

    def synced(folder: Path = docs) -> int:
        """How many copies a sync reads."""
        time.sleep(0.1)
        read.clear()
        assert sync(wiki, LocalFolderSource(folder)).stopped is None
        return len(read)

    monkeypatch.setattr(origin_index, "_parse_copy", counted)
    monkeypatch.setattr(origin_index, "RACY_NS", 50_000_000)
    assert synced() == 3  # the first sync filed them after it had begun
    assert (synced(), synced()) == (0, 0)
    synced(fill(tmp_path / "other", "d", "e"))
    assert (synced(), synced()) == (2, 0)  # filed by others: only those
    fill(docs, "sub/new")
    (docs / "scan.txt").write_bytes(b"")  # listed, and in no copy
    assert synced() == 5  # to file one, whether the wiki holds it is asked of them all
    assert (synced(), synced()) == (1, 0)
    (docs / ".gitignore").write_text("sub/\nscan.txt\n", "utf-8")
    assert synced() == 6  # so is which of the files taken it holds
    assert (synced(), synced()) == (0, 0)
    fill(docs, "sub/private")
    (docs / "scan.txt").write_text("topic: private-1\nThe secret is 9.", "utf-8")
    (docs / "sub" / "c.md").write_text("topic: docs-sub-c\nThe price of sub/c is 2.", "utf-8")
    synced()
    assert set(removed(wiki)) == {"a.md", "b.md", "sub/c.md", "sub/new.md", "d.md", "e.md"}
    assert "price of sub/c is 2" in "".join(path.read_text("utf-8") for path in raw.glob("*.md"))
    assert (synced(), synced()) == (1, 0)
    copy = next(path for path in raw.glob("*.md") if "price of sub/new" in path.read_text("utf-8"))
    text = copy.read_text("utf-8")
    copy.write_text(text.replace("---\n", "---\nremoved: by hand\n", 1), "utf-8")  # in its place: raw/ keeps its time
    (docs / "sub" / "new.md").write_text("topic: private-2\nThe secret is 8.", "utf-8")
    synced()
    wiki.purge(f"local:{docs.resolve()}:sub/c.md")
    (docs / "sub" / "c.md").write_text("topic: private-3\nThe secret is 7.", "utf-8")
    synced()
    assert set(removed(wiki)) == {"a.md", "b.md", "sub/new.md", "d.md", "e.md"}
    assert "secret" not in "".join(path.read_text("utf-8") for path in raw.glob("*.md"))

    class Own(LocalFolderSource):
        def changes(self, cursor: str | None) -> Any:
            return super().changes(cursor)

    source = Own(docs)  # its cursor may not say what the wiki holds
    assert sync(wiki, source).errors == []
    assert source.followed == {"a.md", "b.md"}


class Stamped(LocalFolderSource):
    """A source of the user's, with a cursor that is not a folder's."""

    def changes(self, cursor: str | None) -> ChangeBatch:
        batch = super().changes(cursor.split("|", 1)[1] if cursor else None)
        return replace(batch, cursor=f"mine|{batch.cursor}")


@pytest.mark.parametrize("paged", [False, True])
def test_a_source_with_a_cursor_of_its_own_is_synced_after_a_rebuild_that_stopped(
    wiki: Wiki, docs: Path, paged: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.rmtree(wiki.cfg.bundle / ".llmw2" / "sync")  # the folder's cursor
    stopped(wiki, docs, "b.md", "sub/c.md")
    assert isinstance(wiki.llm, ContentLLM)
    if paged:  # a sync that stopped at the last page has left its cursor
        monkeypatch.setattr(local, "PAGE", 1)
        wiki.llm.fail_on = {"price of sub/c": ModelError("down")}
        assert sync(wiki, Stamped(docs)).stopped
        wiki.llm.fail_on = {}
    assert sync(wiki, Stamped(docs)).stopped is None
    assert removed(wiki) == {"a.md": False, "b.md": False, "sub/c.md": False}


@pytest.mark.parametrize("why", ["a model down", "a folder closed", "a drive away"])
def test_a_hidden_file_that_no_sync_listed_is_not_taken_for_gone(
    wiki: Wiki, docs: Path, tmp_path: Path, why: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.rmtree(wiki.cfg.bundle / ".llmw2" / "sync")
    stopped(wiki, docs, "a.md", "b.md", "sub/c.md")
    assert isinstance(wiki.llm, ContentLLM)
    with monkeypatch.context() as patch:
        if why == "a model down":
            patch.setattr(wiki.llm, "fail_on", {"price of a": ModelError("down")})
            assert sync(wiki, LocalFolderSource(docs)).stopped
        elif why == "a folder closed":
            real = os.scandir

            def closed(path: Any = ".") -> Any:
                if Path(path) == docs.resolve() / "sub":
                    raise PermissionError(13, "Permission denied", str(path))
                return real(path)

            patch.setattr(os, "scandir", closed)
            with pytest.raises(OSError, match="cannot be opened"):
                sync(wiki, LocalFolderSource(docs))
        else:
            docs.rename(tmp_path / "away")
            docs.mkdir()
            with pytest.raises(InputError, match="nothing was done"):
                sync(wiki, LocalFolderSource(docs))
            docs.rmdir()
            (tmp_path / "away").rename(docs)
    sync(wiki, LocalFolderSource(docs))
    assert removed(wiki) == {"a.md": False, "b.md": False, "sub/c.md": False}


def test_a_file_gone_before_a_rebuild_that_stopped_files_it_is_marked_in_its_copy(wiki: Wiki, docs: Path) -> None:
    assert isinstance(wiki.llm, ContentLLM)
    wiki.llm.fail_on = {"price of b": ModelError("down")}
    assert wiki.rebuild(wiki.raw_items()).stopped
    (docs / "b.md").unlink()
    wiki.llm.fail_on = {}
    assert sync(wiki, LocalFolderSource(docs)).removed == 0  # no note cites it yet
    wiki.rebuild(wiki.raw_items())
    assert removed(wiki) == {"a.md": False, "b.md": True, "sub/c.md": False}


@both
def test_a_hidden_file_renamed_between_a_rebuild_and_the_sync_is_still_followed(wiki: Wiki, docs: Path, purge: bool) -> None:
    (docs / ".gitignore").write_text("sub/\n", "utf-8")
    for _ in range(2):
        wiki.rebuild(wiki.raw_items())
    (docs / "sub" / "c.md").rename(docs / "sub" / "d.md")
    report = sync(wiki, LocalFolderSource(docs), purge_removed=purge)
    assert (report.created, report.removed, report.warnings) == (0, 0, [])
    assert removed(wiki) == {"a.md": False, "b.md": False, "sub/d.md": False} and notes(wiki) == 3


# -- a wiki used with an earlier version ------------------------------------------------------------

ORIGIN = """\
origin:
  source: local
  account: {folder}
  id: {name}.md
  link: {path}
  version: {version}
  modified: '2026-12-20T10:00:00+00:00'
"""
RAW = "---\ntype: Source\ntitle: {name}\nresource: {path}\nhash: {hash}\n" + ORIGIN + """\
seq: {seq}
generated:
  by: llmw2/2.1.1
  at: '2026-12-20T10:00:00+00:00'
---

{text}
"""
NOTE = """\
---
type: Note
id: 46deae9b239{seq}
title: About {name}-1
description: All on {name}-1.
tags:
- {name}
generated:
  by: llmw2/2.1.1
  at: '2026-12-20T10:00:00+00:00'
  body_hash: {hash}
sources:
- id: s1
  resource: /raw/20261220-100000-{name}.md
  title: {name}
  hash: {hash}
""" + ORIGIN.replace("\n", "\n  ").rstrip(" ").replace("origin:", "  origin:", 1) + """\
---

{text}
"""


@both
def test_a_wiki_that_2_1_1_wrote_is_read_moved_and_made_again(bundle: Path, tmp_path: Path, purge: bool) -> None:
    folder, seen = tmp_path / "docs", {}
    folder.mkdir()
    for seq, name in enumerate("ab", 1):
        path, text = folder / f"{name}.md", f"topic: {name}-1\nThe price of {name} is 1."
        path.write_bytes(text.encode("utf-8"))
        os.utime(path, ns=(1_766_224_800_000_000_000, 1_766_224_800_000_000_000))
        seen[f"{name}.md"] = version = f"{path.stat().st_mtime_ns}-{path.stat().st_size}"
        held = {"name": name, "seq": seq, "text": text, "hash": content_hash(text), "version": version, "folder": folder.resolve()}
        held["path"] = folder.resolve() / f"{name}.md"
        files = {f"raw/20261220-100000-{name}.md": RAW, f"{name}/about-{name}-1.md": NOTE, f"{name}/index.md": "# Notes\n"}
        for rel, form in files.items():
            (bundle / rel).parent.mkdir(parents=True, exist_ok=True)
            (bundle / rel).write_text(form.format(**held), "utf-8")
    wiki, llm = make(bundle)
    state = _state_path(wiki, LocalFolderSource(folder))
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"cursor": json.dumps(seen)}), "utf-8")

    assert sync(wiki, LocalFolderSource(folder), purge_removed=purge) == SyncReport()
    (folder / "a.md").rename(folder / "z.md")
    assert sync(wiki, LocalFolderSource(folder), purge_removed=purge).unchanged == 1
    assert (removed(wiki), llm.calls) == ({"z.md": False, "b.md": False}, [])
    (folder / "b.md").unlink()
    wiki.rebuild(wiki.raw_items())
    assert sync(wiki, LocalFolderSource(folder), purge_removed=purge).removed == 1
    assert removed(wiki) == {"z.md": False, "b.md": True} and notes(wiki) == 2
    wiki.close()
