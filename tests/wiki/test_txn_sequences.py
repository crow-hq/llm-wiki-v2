# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A write section does several things to the same path (write it and delete it, overwrite bytes in place and rewrite it, append and
patch, make a folder and empty it): whatever the order, and in either format of the undo log, rolling the section back gives the bundle
as it was."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from collections.abc import Callable
from pathlib import Path

import pytest

from llmw2.bundle import txn
from llmw2.bundle.store import write_atomic
from tests.wiki import txn_child
from tests.wiki.test_txn import digest

Op = Callable[[Path], None]


def _write(path: Path) -> None:
    write_atomic(path, "rewritten by the section\n")


def _remove(path: Path) -> None:
    txn.unlink(path)


def _append(path: Path) -> None:
    txn.append(path, "a line the section added\n")


def _patch(path: Path) -> None:
    was = path.read_bytes()[:4]
    txn.patch(path, [(0, was, b"X" * len(was))])


OPS: dict[str, Op] = {"write": _write, "remove": _remove, "append": _append, "patch": _patch}
FORMATS = [pytest.param(False, id="line"), pytest.param(True, id="segment")]


@pytest.fixture
def base(tmp_path: Path) -> Path:
    root = tmp_path / "base"
    txn_child.setup(root)
    return root


def rolled_back(base: Path, work: Callable[[], None], *, declare: Callable[[txn.Txn], None] | None = None) -> txn.Restored:
    section = txn.Txn(base, id=None)
    with txn.active(section):
        if declare is not None:
            declare(section)
        work()
    return section.rollback()


@pytest.mark.parametrize("segment", FORMATS)
@pytest.mark.parametrize("second", sorted(OPS))
@pytest.mark.parametrize("first", sorted(OPS))
def test_two_things_done_to_a_note_in_one_section_are_both_undone(
    base: Path, monkeypatch: pytest.MonkeyPatch, segment: bool, first: str, second: str
) -> None:
    monkeypatch.setattr(txn, "PREALLOCATED", segment)
    note = base / "a" / "note-3.md"
    before = digest(base)

    def work() -> None:
        OPS[first](note)
        if note.exists() or second in ("write", "append"):  # a note that was deleted is made again by a write or an append only
            OPS[second](note)

    done = rolled_back(base, work)

    assert done.rolled_back and digest(base) == before and not txn.pending(base)


@pytest.mark.parametrize("segment", FORMATS)
@pytest.mark.parametrize("second", ["write", "remove", "append", "patch"])
@pytest.mark.parametrize("first", ["write", "append"])
def test_two_things_done_to_a_note_the_section_makes_are_undone_by_deleting_it(
    base: Path, monkeypatch: pytest.MonkeyPatch, segment: bool, first: str, second: str
) -> None:
    monkeypatch.setattr(txn, "PREALLOCATED", segment)
    fresh = base / "a" / "fresh.md"
    before = digest(base)

    def work() -> None:
        OPS[first](fresh)
        if second != "remove" or fresh.exists():
            OPS[second](fresh)

    done = rolled_back(base, work)

    assert done.rolled_back and digest(base) == before and not fresh.exists()


@pytest.mark.parametrize("segment", FORMATS)
@pytest.mark.parametrize("second", sorted(OPS))
@pytest.mark.parametrize("first", sorted(OPS))
def test_the_paths_a_section_declared_are_undone_whatever_it_does_to_them(
    base: Path, monkeypatch: pytest.MonkeyPatch, segment: bool, first: str, second: str
) -> None:
    monkeypatch.setattr(txn, "PREALLOCATED", segment)
    note, log = base / "a" / "note-4.md", base / "log.md"
    target = log if first == "append" else note  # a path declared for appending is the one appended to
    before = digest(base)

    def declare(section: txn.Txn) -> None:
        section.declare(new=[base / "a" / "declared.md"], extend=[log], images=[note, base / "a" / "missing.md"])

    def work() -> None:
        OPS[first](target)
        if target.exists() or second in ("write", "append"):
            OPS[second](target)
        _write(base / "a" / "declared.md")

    done = rolled_back(base, work, declare=declare)

    assert done.rolled_back and digest(base) == before and not (base / "a" / "declared.md").exists()


@pytest.mark.parametrize("segment", FORMATS)
def test_a_declared_new_path_that_is_deleted_again_leaves_nothing(base: Path, monkeypatch: pytest.MonkeyPatch, segment: bool) -> None:
    monkeypatch.setattr(txn, "PREALLOCATED", segment)
    fresh = base / "a" / "declared.md"
    before = digest(base)

    def work() -> None:
        _write(fresh)
        _remove(fresh)

    done = rolled_back(base, work, declare=lambda s: s.declare(new=[fresh]))

    assert done.rolled_back and digest(base) == before and not fresh.exists()


@pytest.mark.parametrize("segment", FORMATS)
def test_a_folder_made_in_a_section_and_the_notes_in_it_are_removed_and_one_deleted_comes_back(
    base: Path, monkeypatch: pytest.MonkeyPatch, segment: bool
) -> None:
    monkeypatch.setattr(txn, "PREALLOCATED", segment)
    made = base / "b" / "c"
    empty = base / "empty"
    empty.mkdir()
    before = digest(base)  # an empty folder holds no file: the digest does not see it, the listing below does

    def work() -> None:
        txn.mkdir(made, parents=True)
        _write(made / "inside.md")
        txn.touch(made / "marker")
        txn.rmtree(base / "a")
        txn.rmtree(empty)
        txn.rmtree(base / "never-was", ignore_errors=True)

    done = rolled_back(base, work)

    assert done.rolled_back and digest(base) == before
    assert not (base / "b").exists() and empty.is_dir() and (base / "a" / "note-1.md").is_file()


def test_a_tree_that_is_not_there_is_refused_unless_errors_are_ignored(base: Path) -> None:
    section = txn.Txn(base, id=None)
    with txn.active(section):
        with pytest.raises(FileNotFoundError):
            txn.rmtree(base / "never-was")
        txn.rmtree(base / "never-was", ignore_errors=True)
    section.finish()


@pytest.mark.parametrize("prealloc", FORMATS)
def test_a_folder_moved_goes_back_with_what_was_written_in_it_before_and_after(
    base: Path, monkeypatch: pytest.MonkeyPatch, prealloc: bool
) -> None:
    monkeypatch.setattr(txn, "PREALLOCATED", prealloc)
    before = digest(base)

    def work() -> None:
        for n, op in enumerate(OPS.values(), 1):
            op(base / f"a/note-{n}.md")
        txn.replace_dir(base / "a", base / "z")
        for n, op in enumerate(OPS.values(), 2):  # note-1 stays as it was before the move, the others are written again, or a second time
            if (base / f"z/note-{n}.md").exists():
                op(base / f"z/note-{n}.md")
        txn.mkdir(base / "z/deep")
        txn.replace_dir(base / "z/deep", base / "z/lower")
        _write(base / "z/lower/new.md")

    done = rolled_back(base, work)

    assert done.rolled_back and done.conflicts == [] and digest(base) == before and not (base / "z").exists()


def test_a_name_is_not_used_again_after_a_move_in_the_same_section(base: Path) -> None:
    before = digest(base)

    def work() -> None:
        _write(base / "b/one.md")
        with pytest.raises(txn.TxnUnsupported):
            txn.replace_dir(base / "a", base / "b")  # not free
        txn.replace_dir(base / "a", base / "z")
        for again in (lambda: _write(base / "a/note-1.md"), lambda: txn.mkdir(base / "a"), lambda: txn.replace_dir(base / "b", base / "a")):
            with pytest.raises(txn.TxnUnsupported):
                again()

    (base / "b").mkdir()
    assert rolled_back(base, work).conflicts == [] and digest(base) == before


def test_a_folder_does_not_leave_the_wiki_inside_a_section(base: Path, tmp_path: Path) -> None:
    section = txn.Txn(base, id=None)
    with txn.active(section), pytest.raises(txn.TxnUnsupported):
        txn.replace_dir(base / "a", tmp_path / "z")
    section.finish()
    assert (base / "a").is_dir()


def test_a_folder_may_be_moved_outside_a_section(base: Path, tmp_path: Path) -> None:
    txn.replace_dir(base / "a", tmp_path / "z")

    assert (tmp_path / "z" / "note-1.md").is_file() and not (base / "a").exists()


def test_a_patch_that_changes_the_length_is_refused_before_anything_is_written(base: Path) -> None:
    note = base / "a" / "note-1.md"
    before = note.read_bytes()

    with pytest.raises(ValueError, match="keeps the length"):
        txn.patch(note, [(0, b"ab", b"x")])

    assert note.read_bytes() == before


def test_paths_outside_the_bundle_are_not_covered_by_a_section(base: Path, tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere.txt"
    section = txn.Txn(base, id=None)
    with txn.active(section):
        txn.append(outside, "not in the bundle\n")
        write_atomic(outside.with_name("second.txt"), "nor this\n")
        txn.unlink(outside)
    done = section.rollback()

    assert section.touched() == [] and not outside.exists() and (tmp_path / "second.txt").exists() and not done.paths


def test_the_commit_of_a_section_that_wrote_nothing_is_a_commit_and_leaves_no_log(base: Path) -> None:
    section = txn.Txn(base, id=None)
    with txn.active(section):
        pass
    section.commit()

    assert section.committed and not section.opened
    section.finish()
    assert not txn.pending(base)


def test_a_section_that_is_committed_keeps_what_it_did(base: Path) -> None:
    section = txn.Txn(base, id="entry-9")
    note = base / "a" / "note-5.md"
    with txn.active(section):
        _write(note)
        _append(base / "log.md")
        section.set_result({"note": "a/note-5.md"})
    section.commit()
    records = txn.read_records(base / txn.UNDO_FILE)
    section.finish()

    assert records[-1]["t"] == "commit" and records[-1]["id"] == "entry-9" and records[-1]["r"] == {"note": "a/note-5.md"}
    done = txn.recover(base)  # the entry's `F` record is still owed: recovery writes it and undoes nothing
    assert not done.rolled_back and note.read_text(encoding="utf-8") == "rewritten by the section\n"
