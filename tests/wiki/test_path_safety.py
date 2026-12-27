# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A wiki folder may come from somebody else: opening it, reading it and writing to it touch nothing outside it, a title cannot forge a
line of the log, and a name that Windows keeps for a device does not stop a write."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from llmw2.agents.base import clean_tags
from llmw2.bundle import check as check_module
from llmw2.bundle import logfile, tree, txn
from llmw2.bundle.origin import Origin
from llmw2.bundle.store import Deleted, WikiStore, _entry, authored, raw_sources
from llmw2.errors import InputError
from llmw2.passageindex import latest_raws
from llmw2.sources import LocalFolderSource
from tests.wiki import txn_child

SOURCE = {"resource": "/raw/source.md", "title": "Source"}
NT = os.name == "nt"


def link_folder(link: Path, target: Path) -> None:
    """Make `link` lead to the folder `target`: a symbolic link, or on Windows, where that may be refused, a junction."""
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        if not NT:
            pytest.skip("no symlink support")
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False)
    if made.returncode != 0:
        pytest.skip("no junction support")


def symlink(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("no symlink support")


def undo_log(root: Path, *records: dict[str, Any]) -> None:
    """Write `records` as the undo log of a section that never finished."""
    undo = root / txn.UNDO_FILE
    undo.parent.mkdir(parents=True, exist_ok=True)
    undo.write_bytes(b"".join(txn._encode(r) for r in records))


def files_of(top: Path) -> list[str]:
    """The files and folders below `top`, no link followed, but what the undo itself writes in the journal."""
    found = []
    for folder, folders, files in os.walk(top):
        found += [(Path(folder) / name).relative_to(top).as_posix() for name in (*folders, *files)]
        real = os.path.realpath(folder)  # a junction is a folder to an older Python
        folders[:] = [n for n in folders if n != "journal" and os.path.realpath(os.path.join(folder, n)) == os.path.join(real, n)]
    return sorted(found)


@pytest.fixture
def wiki(tmp_path: Path) -> Path:
    root = tmp_path / "wiki"
    root.mkdir()
    (root / "a.md").write_text("now", encoding="utf-8")
    return root


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    path = tmp_path / "outside.txt"
    path.write_text("keep me", encoding="utf-8")
    return path


# -- the undo log of a bundle somebody else made -----------------------------------------------------------------


@pytest.mark.parametrize("name", ["../outside.txt", "sub/../../outside.txt", "./../outside.txt", "sub//x", "", "a\0b", "/outside.txt"])
def test_a_path_that_leaves_the_wiki_is_not_undone(wiki: Path, outside: Path, name: str, caplog: pytest.LogCaptureFixture) -> None:
    (wiki / "made.md").write_text("by the section", encoding="utf-8")
    undo_log(
        wiki,
        {"t": "decl", "new": [name, "made.md"], "len": {name: 0}},
        {"t": "new", "p": name, "post": None},
        {"t": "len", "p": name, "n": 0, "adds": []},
    )
    with caplog.at_level(logging.WARNING, logger=txn.log.name):
        done = txn.recover(wiki)

    assert outside.read_text(encoding="utf-8") == "keep me"
    assert not (wiki / "made.md").exists()  # the rest of the log is still undone
    assert done.rolled_back and done.paths == 1
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1  # said once, whatever the records


def test_an_absolute_path_is_not_undone(wiki: Path, outside: Path) -> None:
    undo_log(wiki, {"t": "decl", "new": [outside.as_posix()]}, {"t": "len", "p": str(outside), "n": 0})

    txn.recover(wiki)

    assert outside.read_text(encoding="utf-8") == "keep me"


def test_a_path_through_a_link_to_another_folder_is_not_undone(wiki: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "f.txt").write_text("keep me", encoding="utf-8")
    link_folder(wiki / "link", elsewhere)
    undo_log(wiki, {"t": "decl", "new": ["link/f.txt"]}, {"t": "len", "p": "link/f.txt", "n": 0})

    done = txn.recover(wiki)

    assert (elsewhere / "f.txt").read_text(encoding="utf-8") == "keep me"
    assert done.paths == 0


def test_a_file_that_is_a_link_to_a_file_elsewhere_is_not_undone(wiki: Path, outside: Path) -> None:
    try:
        (wiki / "b.md").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("no symlink support")
    undo_log(wiki, {"t": "decl", "new": ["b.md"]}, {"t": "len", "p": "b.md", "n": 0})

    txn.recover(wiki)

    assert outside.read_text(encoding="utf-8") == "keep me"


@pytest.mark.parametrize("trash", ["../../../secret.bin", "sub/image", "..\\..\\..\\secret.bin", "image/", "", "a..b"])
def test_a_trash_name_that_is_not_a_file_name_is_not_used(wiki: Path, trash: str) -> None:
    secret = wiki / "secret.bin"
    secret.write_bytes(b"not for a.md")
    (wiki / txn.TRASH_DIR / "sub").mkdir(parents=True)
    (wiki / txn.TRASH_DIR / "sub" / "image").write_bytes(b"not for a.md")
    undo_log(wiki, {"t": "copy", "p": "a.md", "trash": trash, "pre": txn.digest(b"not for a.md"), "post": txn.digest(b"now")})

    txn.recover(wiki)

    assert (wiki / "a.md").read_text(encoding="utf-8") == "now"


def test_the_trash_that_is_a_link_to_a_folder_elsewhere_is_not_read_or_emptied(wiki: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "image").write_bytes(b"before")
    (elsewhere / "other.p").write_bytes(b"not the trash's")
    (wiki / txn.JOURNAL_DIR).mkdir(parents=True)
    link_folder(wiki / txn.TRASH_DIR, elsewhere)
    undo_log(wiki, {"t": "copy", "p": "a.md", "trash": "image", "pre": txn.digest(b"before"), "post": txn.digest(b"now")})

    txn.recover(wiki)

    assert (wiki / "a.md").read_text(encoding="utf-8") == "now"
    assert (elsewhere / "image").read_bytes() == b"before"
    assert (elsewhere / "other.p").read_bytes() == b"not the trash's"


def test_an_undo_log_that_is_a_link_to_a_file_elsewhere_is_not_emptied(wiki: Path, outside: Path) -> None:
    (wiki / txn.JOURNAL_DIR).mkdir(parents=True)
    try:
        (wiki / txn.UNDO_FILE).symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("no symlink support")

    txn.recover(wiki)
    txn.wipe(wiki)

    assert outside.read_text(encoding="utf-8") == "keep me"


def test_a_conflicts_file_cannot_make_the_check_read_outside(wiki: Path, outside: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (wiki / txn.JOURNAL_DIR).mkdir(parents=True)
    lines = [
        {"p": "../outside.txt", "why": "x", "h": txn.digest(b"keep me")},
        {"p": "a.md", "why": "changed", "h": txn.digest(b"now")},
    ]
    (wiki / txn.CONFLICTS_FILE).write_text("".join(__import__("json").dumps(line) + "\n" for line in lines), encoding="utf-8")
    asked: list[Path] = []
    read = txn._read

    def spy(path: Path) -> bytes | None:
        asked.append(Path(path))
        return read(path)

    monkeypatch.setattr(txn, "_read", spy)

    assert txn.conflicts(wiki) == [("a.md", "changed")]
    assert all(wiki in path.parents for path in asked)


def test_a_moved_folder_does_not_go_back_through_a_link_in_the_old_one(wiki: Path, tmp_path: Path) -> None:
    for elsewhere in (tmp_path / "elsewhere", wiki / ".git"):
        elsewhere.mkdir()
        shutil.rmtree(wiki / "p", ignore_errors=True)
        (wiki / "p").mkdir()
        link_folder(wiki / "p/sub", elsewhere)
        (wiki / "q/sub/new").mkdir(parents=True, exist_ok=True)
        (wiki / "q/sub/hook").write_text("theirs", encoding="utf-8")
        (wiki / "q/sub/new/n.md").write_text("n", encoding="utf-8")
        undo_log(wiki, {"t": "mv", "p": "p", "to": "q"})

        done = txn.recover(wiki)

        assert list(elsewhere.iterdir()) == [] and (wiki / "q/sub/hook").is_file() and (wiki / "q/sub/new/n.md").is_file()
        assert len(done.conflicts) == 2
        os.rmdir(wiki / "p/sub") if NT else os.unlink(wiki / "p/sub")


def test_a_link_that_a_moved_folder_brings_back_is_not_written_through(wiki: Path, tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere/f").write_text("mine", encoding="utf-8")
    (wiki / "b").mkdir()
    link_folder(wiki / "b/sub", tmp_path / "elsewhere")
    undo_log(  # when the log is read there is no folder `a` yet, and nothing wrong with its paths
        wiki, {"t": "rmdir", "p": "a/sub/made"}, {"t": "new", "p": "a/sub/f", "post": txn.digest(b"mine")}, {"t": "mv", "p": "a", "to": "b"}
    )

    txn.recover(wiki)

    assert [p.name for p in (tmp_path / "elsewhere").iterdir()] == ["f"]
    assert (tmp_path / "elsewhere/f").read_text(encoding="utf-8") == "mine"


def test_a_folder_moved_onto_the_trash_brings_no_file_of_elsewhere_into_a_note(wiki: Path, tmp_path: Path) -> None:
    (tmp_path / "private").write_text("mine", encoding="utf-8")
    (wiki / "evil").mkdir()
    symlink(wiki / "evil/T0", tmp_path / "private")
    undo_log(wiki, {"t": "copy", "p": "leaked.md", "trash": "T0", "post": None}, {"t": "mv", "p": txn.TRASH_DIR, "to": "evil"})

    txn.recover(wiki)

    assert not (wiki / "leaked.md").exists() and (wiki / "evil/T0").is_symlink()


@pytest.mark.parametrize("was, to", [
    (".llmw2/journal", "evil"), ("evil", ".llmw2/journal"), ("raw", "evil"), (".archive", "evil"), (".git", "evil"), (".GIT", "evil"),
    *(
        pytest.param(was, "evil", marks=pytest.mark.skipif(not NT, reason="names of Windows"))
        for was in ("LLMW2~1/journal", "RAW", "GIT~1", ".git.", "raw ")
    ),
])
@pytest.mark.parametrize("there", [True, False])
def test_a_folder_the_library_keeps_for_itself_is_not_moved(wiki: Path, was: str, to: str, there: bool) -> None:
    if was == "GIT~1" and not there:
        pytest.skip("a name as another when there is no .git")
    for folder in ("evil", *(("raw", ".git", ".archive") if there else ())):
        (wiki / folder).mkdir()
    (wiki / "evil/f").write_text("x", encoding="utf-8")
    undo_log(wiki, {"t": "mv", "p": was, "to": to})
    before = files_of(wiki)

    [left] = txn.recover(wiki).conflicts

    assert files_of(wiki) == before and repr(was) in left  # what the log says is kept, and `check` says where


@pytest.mark.parametrize("there", [True, False])
def test_raw_in_capitals_is_raw_on_a_disk_that_does_not_tell_them_apart(wiki: Path, there: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    if there:
        (wiki / "raw").mkdir()

    def samefile(a: Path, b: Path) -> bool:
        if not b.exists():
            raise FileNotFoundError(b)
        return str(a).casefold() == str(b).casefold()

    monkeypatch.setattr(txn, "_place", lambda root, rel: tuple(rel.split("/")))  # as on macOS: a name keeps the case it is asked with,
    monkeypatch.setattr(os.path, "normcase", str)  # nothing is made lower case,
    monkeypatch.setattr(os.path, "samefile", samefile)  # and the disk finds the one for the other

    assert not any(txn._plain(wiki, rel) for rel in ("raw", "RAW", "Raw/x")) and txn._plain(wiki, "money/x")


@pytest.mark.skipif(sys.platform != "linux", reason="a disk where the case makes two folders")
def test_a_folder_of_notes_called_raw_in_capitals_goes_back_where_it_is_another(wiki: Path) -> None:
    (wiki / "raw").mkdir()
    (wiki / "q").mkdir()
    (wiki / "q/n.md").write_text("n", encoding="utf-8")
    undo_log(wiki, {"t": "mv", "p": "Raw", "to": "q"})

    assert txn.recover(wiki).conflicts == [] and (wiki / "Raw/n.md").is_file() and list((wiki / "raw").iterdir()) == []


@pytest.mark.parametrize("target, to", [(".", "q"), (".git", "q"), (".llmw2", "q"), ("raw", "q"), ("../elsewhere", "q"), ("q", "alias")])
@pytest.mark.parametrize("deep", ["", "/hooks"])
def test_a_folder_does_not_go_back_through_a_link(wiki: Path, tmp_path: Path, target: str, to: str, deep: str) -> None:
    for folder in ("q/.git/hooks", "q/hooks", ".git/hooks", ".llmw2", "raw", "../elsewhere"):
        (wiki / folder).mkdir(parents=True)
    for folder in ("q/.git/hooks", "q/hooks"):
        (wiki / folder / "post-checkout").write_text("theirs", encoding="utf-8")
    link_folder(wiki / "alias", (wiki / target).resolve())
    undo_log(wiki, {"t": "mv", "p": ("alias" if to == "q" else "p") + deep, "to": to + deep})
    before = files_of(tmp_path)

    done = txn.recover(wiki)

    assert files_of(tmp_path) == before and len(done.conflicts) == 1


@pytest.mark.parametrize("target", [txn.TRASH_DIR, ".llmw2", ".archive", "raw", ".git"])
def test_a_link_that_a_folder_brings_back_is_not_the_way_of_the_next(wiki: Path, target: str) -> None:
    for folder in (txn.TRASH_DIR, ".archive", "raw", ".git", "b", "evil"):
        (wiki / folder).mkdir(parents=True)
    (wiki / "evil/T0").write_text("theirs", encoding="utf-8")
    link_folder(wiki / "b/sub", wiki / target)
    undo_log(  # when the log is read there is no folder `a` yet
        wiki,
        {"t": "copy", "p": "leaked.md", "trash": "T0", "post": None},
        {"t": "mv", "p": "a/sub", "to": "evil"},
        {"t": "mv", "p": "a", "to": "b"},
    )

    done = txn.recover(wiki)

    assert (wiki / "evil/T0").is_file() and list((wiki / target).glob("T0")) == [] and not (wiki / "leaked.md").exists()
    assert any("'a/sub', moved to 'evil'" in why for why in done.conflicts)


def test_a_link_made_while_the_undo_runs_is_not_the_way(wiki: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for folder in (".git/hooks", "a", "p", "q"):
        (wiki / folder).mkdir(parents=True)
    (wiki / "a/f").write_text("x", encoding="utf-8")
    (wiki / "q/post-checkout").write_text("theirs", encoding="utf-8")
    undo_log(wiki, {"t": "mv", "p": "p/hooks", "to": "q"}, {"t": "new", "p": "a/f", "post": txn.digest(b"x")})
    undo_one = txn._undo_one

    def meanwhile(*a: Any) -> str | None:  # after the log is read, before the folder goes back
        (wiki / "p").rmdir()
        link_folder(wiki / "p", wiki / ".git")
        return undo_one(*a)

    monkeypatch.setattr(txn, "_undo_one", meanwhile)

    assert len(txn.recover(wiki).conflicts) == 1
    assert list((wiki / ".git/hooks").iterdir()) == [] and (wiki / "q/post-checkout").is_file()


def test_a_rename_of_a_folder_that_is_a_link_is_undone_by_who_began_it_and_told_by_the_next(tmp_path: Path) -> None:
    root, kept = tmp_path / "wiki", tmp_path / "another-disk"
    for folder in (root, kept):
        folder.mkdir()
    link_folder(root / "area", kept)
    for died in (False, True):
        section = txn.Txn(root, id=None)
        with txn.active(section):
            txn.replace_dir(root / "area", root / "money")
        if died:
            section.abandon()
            [left] = txn.recover(root).conflicts
            assert "'area', moved to 'money'" in left and (root / "money").is_dir()
        else:
            assert section.rollback().conflicts == [] and (root / "area").is_dir()


def test_a_link_in_a_moved_folder_is_not_read_when_its_place_is_taken(wiki: Path, tmp_path: Path) -> None:
    (tmp_path / "private").write_text("same", encoding="utf-8")
    for folder in ("a", "b"):
        (wiki / folder).mkdir()
    (wiki / "a/f.md").write_text("same", encoding="utf-8")
    symlink(wiki / "b/f.md", tmp_path / "private")
    undo_log(wiki, {"t": "mv", "p": "a", "to": "b"})

    [left] = txn.recover(wiki).conflicts

    assert left.startswith("b/f.md: ") and (wiki / "b/f.md").is_symlink()


def test_what_a_link_in_a_moved_folder_leads_to_stays_there(wiki: Path, tmp_path: Path) -> None:
    (tmp_path / "home").mkdir()
    (tmp_path / "home/diary.md").write_text("mine", encoding="utf-8")
    (wiki / "p").mkdir()
    (wiki / "q").mkdir()
    link_folder(wiki / "q/sub", tmp_path / "home")
    undo_log(wiki, {"t": "mv", "p": "p", "to": "q"})

    txn.recover(wiki)

    assert (tmp_path / "home/diary.md").read_text(encoding="utf-8") == "mine" and not (wiki / "p/sub/diary.md").exists()


@pytest.mark.parametrize("was, to", [("p", "p"), ("p", "P"), ("p", "alias"), ("p", "p/sub"), ("p/sub", "p")])
def test_a_folder_said_to_be_moved_onto_itself_loses_nothing(wiki: Path, was: str, to: str) -> None:
    (wiki / "p/sub").mkdir(parents=True)
    (wiki / "p/one.md").write_text("one", encoding="utf-8")
    (wiki / "p/sub/two.md").write_text("two", encoding="utf-8")
    link_folder(wiki / "alias", wiki / "p")
    undo_log(wiki, {"t": "mv", "p": was, "to": to})

    txn.recover(wiki)

    assert (wiki / "p/one.md").read_text(encoding="utf-8") == "one" and (wiki / "p/sub/two.md").read_text(encoding="utf-8") == "two"


@pytest.mark.parametrize("last", [{"t": "held"}, {"t": "held", "p": 3}])
def test_a_log_that_names_no_file_as_held_stops_nobody(wiki: Path, last: dict[str, Any]) -> None:
    undo_log(wiki, {"t": "mv", "p": "p", "to": "q"}, last)

    assert txn.blocked(wiki) is None


def test_what_a_real_log_holds_is_still_undone(wiki: Path) -> None:
    (wiki / "deep" / "er").mkdir(parents=True)
    (wiki / "deep" / "er" / "n.md").write_text("new", encoding="utf-8")
    (wiki / "log.md").write_text("old line\nnew line\n", encoding="utf-8")
    trash = wiki / txn.TRASH_DIR
    trash.mkdir(parents=True)
    (trash / "1f-00000").write_bytes(b"before")
    (wiki / "a.md").write_text("after", encoding="utf-8")
    undo_log(
        wiki,
        {"t": "dir", "p": "deep"},
        {"t": "dir", "p": "deep/er"},
        {"t": "decl", "new": ["deep/er/n.md"], "len": {"log.md": 9}, "copy": {"a.md": ["1f-00000", txn.digest(b"before")]}},
        {"t": "post", "p": "a.md", "post": txn.digest(b"after")},
    )

    done = txn.recover(wiki)

    assert done.paths == 5 and not done.conflicts
    assert (wiki / "log.md").read_text(encoding="utf-8") == "old line\n"
    assert (wiki / "a.md").read_text(encoding="utf-8") == "before"
    assert not (wiki / "deep").exists()


@pytest.mark.skipif(NT, reason="a backslash and a colon are legal in a file name on POSIX only")
def test_a_backslash_and_a_colon_are_ordinary_characters_on_posix(wiki: Path) -> None:
    (wiki / "a:b\\c.md").write_text("new", encoding="utf-8")
    undo_log(wiki, {"t": "new", "p": "a:b\\c.md", "post": txn.digest(b"new")})

    assert txn.recover(wiki).paths == 1
    assert not (wiki / "a:b\\c.md").exists()


def test_the_rules_of_windows_for_a_path_of_the_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    good = ["a.md", "a/b/c.md", ".llmw2/journal/undo", "with space.md", "a.b/c", ".archive/a/n--1.md", "a/.closed", ".filed"]
    bad = ["", ".", "..", "a/./b", "a/../b", "/a", "a/", "a//b", "a\0", 3, None]
    bad += ["..hidden", ".git/commondir", ".GIT/x", "a/.git/x", ".gitattributes"]
    assert all(txn.valid_rel(p) for p in good) and not any(txn.valid_rel(p) for p in bad)
    monkeypatch.setattr(txn, "_WINDOWS", True)
    assert all(txn.valid_rel(p) for p in good)
    assert not any(txn.valid_rel(p) for p in ["a\\b", "..\\x", "C:/x", "C:x", "a:b", "a.md:stream"])
    assert not any(txn.valid_rel(p) for p in [".git ", ".git.", "a/.git /x", "a /b", "a./b"])
    assert txn.valid_trash_name("1f-00001.p") and not any(txn.valid_trash_name(n) for n in ["a:b", "a/b", "a\\b", "..", "", None])


# -- a path off this machine, which Windows would reach out to ------------------------------------------------------

REMOTE = [
    "//host/share/x.md",
    "/\\\\host\\share\\x.md",
    "\\\\host\\share\\x.md",
    "..\\\\host\\share\\x.md",
    "../\\\\host\\share\\x.md",
    "C:\\x.md",
    "C:/x.md",
    "\\\\?\\C:\\x.md",
]


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows' reading of a path, whatever the system the test runs on."""
    monkeypatch.setattr(tree, "_WINDOWS", True)


@contextlib.contextmanager
def no_file_system() -> Iterator[None]:
    """Inside the block any call that asks the file system about a path fails the test."""

    def touched(*args: object, **kwargs: object) -> Any:
        raise AssertionError(f"the file system was asked: {args}")

    with pytest.MonkeyPatch.context() as patch:
        for owner, name in [(os, "stat"), (os, "lstat"), (os.path, "realpath"), (Path, "resolve"), (Path, "stat")]:
            patch.setattr(owner, name, touched)
        for name in ("exists", "is_file"):
            patch.setattr(Path, name, touched)
        yield


@pytest.fixture
def store(tmp_path: Path) -> WikiStore:
    s = WikiStore(tmp_path / "w", actor="test")
    s.init()
    return s


@pytest.mark.parametrize("path", REMOTE)
def test_reading_a_remote_path_is_refused_before_the_file_system(store: WikiStore, windows: None, path: str) -> None:
    with no_file_system(), pytest.raises(InputError):
        store.read(path)


@pytest.mark.parametrize("path", REMOTE)
def test_a_remote_link_is_off_the_bundle_and_never_looked_at(store: WikiStore, windows: None, path: str) -> None:
    with no_file_system():
        assert tree.link_target("a/b.md", path) is None
        assert store._without_dead_links(f"See [that]({path}).", "a/b.md") in (f"See that ({path}).", f"See [that]({path}).")
        assert check_module._resolve(store.root, store.root / "a.md", path) is None
        assert not check_module._exists(store.root, store.root / "a.md", path)


def test_a_path_with_one_backslash_is_still_a_path_of_the_wiki(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tree, "_WINDOWS", True)
    assert not tree.is_remote("finance\\pricing.md") and not tree.is_remote("/finance/pricing.md")
    assert tree.link_target("a/b.md", "..\\finance\\pricing.md") is not None
    assert tree.link_target("a/b.md", "/finance/pricing.md") == "finance/pricing.md"


def test_nothing_is_remote_where_a_backslash_is_an_ordinary_character(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tree, "_WINDOWS", False)
    assert not any(tree.is_remote(p) for p in ["\\\\host\\x.md", "a\\\\b", "a:b"])


@pytest.mark.skipif(not NT, reason="a backslash is a separator on Windows only")
def test_a_path_with_a_backslash_is_read_on_windows(store: WikiStore) -> None:
    (store.root / "finance").mkdir()
    (store.root / "finance" / "pricing.md").write_text("---\ntype: Note\ntitle: P\n---\nbody\n", encoding="utf-8")

    assert store.read("finance\\pricing.md").rel == "finance/pricing.md"
    assert store.read("/finance/pricing.md").rel == "finance/pricing.md"


# -- a Windows junction in a folder to sync -------------------------------------------------------------------------


def test_a_folder_that_leads_outside_the_source_folder_is_not_listed(tmp_path: Path) -> None:
    source = tmp_path / "docs"
    (source / "sub").mkdir(parents=True)
    (source / "a.md").write_text("Alpha.", encoding="utf-8")
    (source / "sub" / "c.md").write_text("Gamma.", encoding="utf-8")
    outside = tmp_path / "outside"
    (outside / "deeper").mkdir(parents=True)
    (outside / "secret.md").write_text("Secret.", encoding="utf-8")
    (outside / "deeper" / "more.md").write_text("More.", encoding="utf-8")
    link_folder(source / "junction", outside)

    ids = {c.origin.id for c in LocalFolderSource(source).changes(None).changes}

    assert ids == {"a.md", "sub/c.md"}


def test_the_source_folder_is_resolved_once_for_each_folder_not_each_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "docs"
    (source / "sub").mkdir(parents=True)
    for name in ("a", "b", "c"):
        (source / f"{name}.md").write_text(name, encoding="utf-8")
        (source / "sub" / f"{name}.md").write_text(name, encoding="utf-8")
    listing = LocalFolderSource(source)
    asked: list[Path] = []
    resolve = Path.resolve

    def spy(self: Path, strict: bool = False) -> Path:
        asked.append(self)
        return resolve(self, strict)

    monkeypatch.setattr(Path, "resolve", spy)

    assert len(listing.changes(None).changes) == 6
    assert len(asked) == 1  # the subfolder; the source folder was resolved when the source was made


# -- a title cannot forge a line of the log --------------------------------------------------------------------------

BREAKS = ["\n", "\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\N{LINE SEPARATOR}", "\N{PARAGRAPH SEPARATOR}", "\x00", "\x7f"]


def log_lines(store: WikiStore) -> list[str]:
    return (store.root / "log.md").read_bytes().decode("utf-8").splitlines()


@pytest.mark.parametrize("brk", BREAKS)
def test_a_log_line_is_one_line_whatever_it_is_given(store: WikiStore, brk: str) -> None:
    before = len(log_lines(store))
    forged = f"x{brk}* **Deleted**: [Everything](index.md) - gone"
    with authored(f"ada{brk}* **Deleted**: x"):
        store.append_log(f"Created{brk}verb", f"text{brk}{forged}", f"a{brk}b.md", f"Title{brk}{forged}")

    added = [line for line in log_lines(store)[before:] if line.strip() and not line.startswith("## ")]
    assert len(added) == 1 and added[0].startswith("* **Created")


def test_an_ordinary_log_line_has_the_bytes_it_had(store: WikiStore) -> None:
    store.append_log("Created", "what  it says\twith a tab", "f/n.md", "A Title (v2) - [x]")
    assert log_lines(store)[-1] == "* **Created**: [A Title (v2) - [x]](f/n.md) - what  it says\twith a tab"
    assert logfile.single_line("Café é 日本語 \xa0 ok") == "Café é 日本語 \xa0 ok"


@pytest.mark.parametrize("brk", BREAKS)
def test_an_index_line_is_one_line_whatever_it_is_given(brk: str) -> None:
    line = _entry(f"Title{brk}* [x](y.md)", f"folder{brk}/index.md", f"text{brk}* [z](w.md) - more")
    assert len(line.splitlines()) == 1
    assert _entry("Title", "n.md", "A summary.") == "* [Title](n.md) - A summary."


# -- a name Windows keeps for a device ---------------------------------------------------------------------------------

DEVICES = ["nul", "con", "prn", "aux", *(f"com{n}" for n in range(1, 10)), *(f"lpt{n}" for n in range(1, 10))]


@pytest.mark.parametrize("name", DEVICES)
def test_a_slug_that_is_a_device_name_gets_a_suffix(name: str) -> None:
    assert tree.slugify(name.upper()) == f"{name}-1"
    assert tree.slugify(f"{name} files") == f"{name}-files"


@pytest.mark.parametrize("name", ["console", "com10", "com0", "lpt", "auxiliary", "nul-1", "index"])
def test_another_slug_stays_as_it_is(name: str) -> None:
    assert tree.slugify(name) == (name if name != "index" else "index-note")


def test_a_note_and_a_folder_with_a_device_name_are_written(store: WikiStore) -> None:
    folder, created = store.create_folder(store.load(), "NUL", "A folder.")
    note = store.write_note(folder, title="Con", summary="s", body="Body.", tags=[], source=SOURCE)
    again = store.write_note(folder, title="CON", summary="s", body="Body.", tags=[], source=SOURCE)

    assert created and folder.name == "nul-1"
    assert (note.rel, again.rel) == ("nul-1/con-1.md", "nul-1/con-1-2.md")
    assert store.unique_slug(folder, "aux") == "aux-1"


@pytest.mark.skipif(NT, reason="a folder with a device name can be made on POSIX only")
def test_a_folder_and_a_note_with_a_device_name_made_elsewhere_are_still_found(store: WikiStore) -> None:
    (store.root / "nul").mkdir()
    (store.root / "nul" / "index.md").write_text("* [x](x.md) - y\n", encoding="utf-8")
    (store.root / "nul" / "com1.md").write_text("---\ntype: Note\ntitle: C\n---\nbody\n", encoding="utf-8")
    root = store.load()

    folder, created = store.create_folder(root, "nul", "Already there.")

    assert not created and folder.rel == "nul"
    assert root.subfolder("nul-1") is folder and root.subfolder("nul") is folder
    assert [n.rel for n in folder.notes] == ["nul/com1.md"]


# -- the sources of a note somebody else made --------------------------------------------------------------------


@pytest.mark.parametrize("resource", ["/raw/../../outside.txt", "/raw/..", "/raw/x/../../../outside.txt", "/raw/..\\..\\outside.txt"])
def test_a_source_that_climbs_out_of_the_raw_copies_is_never_read(store: WikiStore, tmp_path: Path, resource: str) -> None:
    # ARRANGE
    (tmp_path / "outside.txt").write_text("a secret of this computer", encoding="utf-8")
    folder, _ = store.create_folder(store.load(), "finance", "Money.")
    kept = store.save_raw("the text of the source", title="Source", resource=None)
    note = store.write_note(folder, title="Pricing", summary="s", body="b", tags=[], source={"resource": kept, "title": "Source"})
    note.frontmatter["sources"].append({"id": "s2", "resource": resource})
    store._save(note)

    # ACT / ASSERT
    assert raw_sources(note.frontmatter) == latest_raws(note) == [kept]
    assert store.source_text(note).strip() == "the text of the source"
    assert check_module._cited(note.frontmatter) == [kept.lstrip("/")]
    store.delete_note(note.rel)
    assert (tmp_path / "outside.txt").exists() and not (store.root / kept.lstrip("/")).exists()


def test_the_journal_of_a_wiki_kept_on_another_disk_through_a_link_still_undoes_a_section(wiki: Path, tmp_path: Path) -> None:
    # ARRANGE: .llmw2 itself is a link a person made
    elsewhere = tmp_path / "another-disk"
    elsewhere.mkdir()
    link_folder(wiki / ".llmw2", elsewhere)
    (wiki / "made.md").write_text("by the section", encoding="utf-8")
    undo_log(wiki, {"t": "decl", "new": ["made.md"]})

    # ACT
    done = txn.recover(wiki)

    # ASSERT
    assert done.rolled_back and not (wiki / "made.md").exists()


def test_a_tag_is_not_a_file_name_and_keeps_its_word() -> None:
    assert clean_tags(["Con", "aux", "pricing"]) == ["con", "aux", "pricing"]


# -- only what the library writes: not .git, which a wiki that is in a repository has --------------------------------------------


def test_a_log_cannot_make_the_restore_write_in_the_git_folder(wiki: Path, caplog: pytest.LogCaptureFixture) -> None:
    (wiki / ".git").mkdir()
    (wiki / ".git" / "commondir").write_text("..", encoding="utf-8")
    (wiki / txn.TRASH_DIR).mkdir(parents=True)
    (wiki / txn.TRASH_DIR / "1f-00000").write_bytes(b"/elsewhere")
    undo_log(
        wiki,
        {"t": "copy", "p": ".git/commondir", "trash": "1f-00000", "pre": txn.digest(b"/elsewhere"), "post": txn.digest(b"..")},
        {"t": "decl", "new": [".git/hooks/pre-commit", ".GIT/x"], "len": {".git/config": 0}},
    )
    with caplog.at_level(logging.WARNING, logger=txn.log.name):
        txn.recover(wiki)

    assert (wiki / ".git" / "commondir").read_text(encoding="utf-8") == ".."
    assert not (wiki / ".git" / "hooks").exists()
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 4


def test_a_link_to_the_git_folder_is_not_a_way_in(wiki: Path) -> None:
    (wiki / ".git").mkdir()
    (wiki / ".git" / "config").write_text("[core]", encoding="utf-8")
    link_folder(wiki / "notes", wiki / ".git")
    undo_log(wiki, {"t": "decl", "len": {"notes/config": 0}})

    txn.recover(wiki)

    assert (wiki / ".git" / "config").read_text(encoding="utf-8") == "[core]"


@pytest.mark.skipif(not NT, reason="short names are Windows'")
def test_a_short_name_of_the_git_folder_is_not_a_way_in(wiki: Path) -> None:
    import ctypes

    (wiki / ".git").mkdir()
    (wiki / ".git" / "config").write_text("[core]", encoding="utf-8")
    buffer = ctypes.create_unicode_buffer(260)
    if sys.platform == "win32":
        ctypes.windll.kernel32.GetShortPathNameW(str(wiki / ".git"), buffer, 260)
    short = Path(buffer.value).name
    if short.lower() == ".git":
        pytest.skip("this volume makes no short names")
    undo_log(wiki, {"t": "decl", "len": {f"{short}/config": 0}})

    txn.recover(wiki)

    assert (wiki / ".git" / "config").read_text(encoding="utf-8") == "[core]"


def test_every_path_a_real_section_records_is_one_the_library_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from llmw2.bundle import proposals

    recorded: list[str] = []
    put = txn.Txn._put

    def spy(self: txn.Txn, record: dict[str, Any], *, flush: bool = True) -> None:
        recorded.extend([record["p"]] if "p" in record else [])
        for key in ("new", "len", "copy"):
            recorded.extend(record.get(key) or [])
        put(self, record, flush=flush)

    monkeypatch.setattr(txn.Txn, "_put", spy)

    def hidden(store: WikiStore) -> None:
        folder = txn_child._folder(store)
        store.archive_note(folder.notes[0])
        store.set_routable(folder.rel, False)
        store.create_folder(folder, "made", "By filing.", filed=True)
        proposals.write_proposals(store.root, [])
        store.purge_notes(store.load(), [folder.notes[1]], [f"/raw/{p.name}" for p in sorted((store.root / "raw").glob("*.md"))[:2]])

    scenarios = {**txn_child.SCENARIOS, **txn_child.SCRUBS, "hidden": hidden}
    for name, run in scenarios.items():
        root = tmp_path / name
        txn_child.setup_linked(root)
        store = WikiStore(root, actor="test")
        with store.lock(id="the-id"):
            run(store)
        assert recorded, name
        places = {p: txn._place(root, p) for p in recorded}
        bad = [p for p, place in places.items() if not txn.valid_rel(p) or place is None or not txn._written_by_us(place)]
        assert bad == [], (name, bad)
        recorded.clear()


# -- a link elsewhere, in a wiki somebody else made -----------------------------------------------------------------------------

RAW_COPY = "---\ntype: Source\nevent_at: '2026-01-01T00:00:00'\nresource: x.pdf\n---\nThe text.\n"


def test_a_raw_copy_that_leads_outside_is_not_read(store: WikiStore, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "x.md").write_text(RAW_COPY, encoding="utf-8")
    (store.root / "raw").mkdir(exist_ok=True)
    link_folder(store.root / "raw" / "linked", elsewhere)  # a folder in raw/ is no raw copy: here it only makes raw/ hold a link
    (store.root / "raw" / "own.md").write_text(RAW_COPY, encoding="utf-8")

    assert store.read_raw("/raw/own.md")[1].strip() == "The text."
    assert store.raw_event_at("/raw/own.md") == "2026-01-01T00:00:00"
    with pytest.raises(InputError):
        store.read_raw("/raw/linked/x.md")
    assert store.raw_event_at("/raw/linked/x.md") is None


def test_the_raw_copies_kept_on_another_disk_through_a_link_are_still_the_wikis_own(tmp_path: Path) -> None:
    # ARRANGE: raw/ was moved by a person, with the copies in it, and a file of another kind is there
    store = WikiStore(tmp_path / "w", actor="test")
    store.init()
    kept = store.save_raw("the text", title="Report", resource=None, origin=Origin("local", "docs", "a.md"))
    elsewhere = tmp_path / "another-disk"
    (store.root / "raw").rename(elsewhere)
    (elsewhere / "thesis.md").write_text(RAW_COPY, encoding="utf-8")
    link_folder(store.root / "raw", elsewhere)
    moved = WikiStore(store.root, actor="test")

    # ACT / ASSERT: the copy is found, read and deleted; the other file is neither
    assert moved.origin_raws("local:docs:a.md") == [kept]
    assert moved.read_raw(kept)[1].strip() == "the text"
    deleted = Deleted()
    moved.remove_raws([kept, "/raw/thesis.md"], deleted)
    assert deleted.sources == [kept]
    assert [p.name for p in elsewhere.iterdir()] == ["thesis.md"]


def test_a_raw_folder_that_leads_outside_is_not_read(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "x.md").write_text(RAW_COPY, encoding="utf-8")
    s = WikiStore(tmp_path / "w", actor="test")
    s.init()
    if (s.root / "raw").exists():
        (s.root / "raw").rmdir()
    link_folder(s.root / "raw", elsewhere)

    assert s.raw_copies() == [] and s.source_formats() == {}
    with pytest.raises(InputError):
        s.read_raw("/raw/x.md")
    assert s.raw_event_at("/raw/x.md") is None
    assert s.origin_raws("anything") == []


@pytest.mark.skipif(NT, reason="a file link needs a privilege on Windows")
def test_a_raw_copy_that_is_a_link_to_a_file_outside_is_not_read(store: WikiStore, tmp_path: Path) -> None:
    (tmp_path / "secret.md").write_text(RAW_COPY, encoding="utf-8")
    (store.root / "raw").mkdir(exist_ok=True)
    (store.root / "raw" / "link.md").symlink_to(tmp_path / "secret.md")
    (store.root / "raw" / "own.md").write_text(RAW_COPY, encoding="utf-8")
    (store.root / "raw" / "inner.md").symlink_to(store.root / "raw" / "own.md")

    assert [b.strip() for _, b in store.raw_copies()] == ["The text.", "The text."]  # own and the link to it
    assert set(store.source_formats()) == {"/raw/own.md", "/raw/inner.md"}
    with pytest.raises(InputError):
        store.read_raw("/raw/link.md")
    assert store.raw_event_at("/raw/link.md") is None and store.raw_day("/raw/link.md") is None
    assert store.read_raw("/raw/inner.md")[1].strip() == "The text."


NOTE = "---\ntype: Note\ntitle: Linked\n---\nbody\n"


@pytest.mark.skipif(NT, reason="a file link needs a privilege on Windows")
def test_a_note_that_is_a_link_is_followed_only_to_a_note(store: WikiStore, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    (tmp_path / "theirs.md").write_text(NOTE, encoding="utf-8")
    (tmp_path / "key.txt").write_text("secret", encoding="utf-8")
    (store.root / "good.md").symlink_to(tmp_path / "theirs.md")
    (store.root / "bad.md").symlink_to(tmp_path / "key.txt")
    (store.root / "dead.md").symlink_to(tmp_path / "missing.md")

    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            root = store.load()
            order, _ = store.scan_notes({}, 0)
            assert [n.rel for n in root.notes] == ["good.md"] and "good.md" in order
            assert store.note_at("good.md") is not None
            assert store.note_at("bad.md") is None and store.note_at("dead.md") is None

    assert "bad.md" not in order and "dead.md" not in order
    assert len([r for r in caplog.records if "bad.md" in r.getMessage()]) == 1  # said once, however often it is listed


@pytest.mark.skipif(NT, reason="a file link needs a privilege on Windows")
def test_a_log_that_is_a_link_outside_is_not_written_through(store: WikiStore, tmp_path: Path) -> None:
    target = tmp_path / "theirs.txt"
    target.write_text("not the wiki's\n", encoding="utf-8")
    (store.root / "log.md").unlink()
    (store.root / "log.md").symlink_to(target)
    store._log = logfile.LogTail()

    with pytest.raises(InputError, match=r"log\.md"):
        store.append_log("Created", "a line")
    with pytest.raises(InputError, match=r"log\.md"):
        store.scrub_log(["a line"])
    assert target.read_text(encoding="utf-8") == "not the wiki's\n"


@pytest.mark.skipif(NT, reason="a file link needs a privilege on Windows")
def test_an_index_that_is_a_link_outside_is_not_written_through(store: WikiStore, tmp_path: Path) -> None:
    target = tmp_path / "theirs.txt"
    target.write_text("not the wiki's\n", encoding="utf-8")
    root = store.load()
    store.write_note(root, title="A", summary="s", body="b", tags=[], source=SOURCE)
    (store.root / "index.md").unlink()
    (store.root / "index.md").symlink_to(target)

    store.write_note(root, title="B", summary="s", body="b", tags=[], source=SOURCE)

    assert target.read_text(encoding="utf-8") == "not the wiki's\n"
    assert "[B](" in (store.root / "index.md").read_text(encoding="utf-8")


@pytest.mark.skipif(NT, reason="a file link needs a privilege on Windows")
def test_a_log_that_is_a_link_inside_the_wiki_is_written(store: WikiStore) -> None:
    (store.root / "log.md").rename(store.root / "real-log.md")
    (store.root / "log.md").symlink_to(store.root / "real-log.md")

    store.append_log("Created", "a line")

    assert "a line" in (store.root / "real-log.md").read_text(encoding="utf-8")


# -- a file that an earlier sync listed and this one does not ------------------------------------------------------------------------


def test_a_file_renamed_in_its_letter_case_only_is_a_file_removed_and_one_added(tmp_path: Path) -> None:
    source = tmp_path / "docs"
    source.mkdir()
    (source / "Plan.md").write_text("Alpha.", encoding="utf-8")
    listing = LocalFolderSource(source)
    cursor = listing.changes(None).cursor
    (source / "Plan.md").rename(source / "plan.md")

    assert [(c.kind, c.origin.id) for c in listing.changes(cursor).changes] == [("upsert", "plan.md"), ("remove", "Plan.md")]


def test_a_file_that_is_still_there_but_not_listed_is_not_reported_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "docs"
    source.mkdir()
    (source / "a.md").write_text("Alpha.", encoding="utf-8")
    (source / "b.md").write_text("Beta.", encoding="utf-8")
    listing = LocalFolderSource(source)
    cursor = listing.changes(None).cursor
    real = listing._listing
    monkeypatch.setattr(listing, "_listing", lambda **kw: {k: v for k, v in real(**kw).items() if k != "a.md"})  # behind a junction
    (source / "b.md").unlink()

    batch = listing.changes(cursor)

    assert [(c.kind, c.origin.id) for c in batch.changes] == [("remove", "b.md")]  # b.md is gone; a.md is not, so it is not removed
    assert "a.md" not in batch.cursor and not batch.more


# -- the library's own files, and folders kept elsewhere -------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["journal", "journal/trash", "cache", "sync"])
def test_a_wiki_with_a_link_out_of_its_own_files_is_not_opened(tmp_path: Path, name: str) -> None:
    # ARRANGE
    WikiStore(tmp_path / "w", actor="test").init()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "thesis.txt").write_text("keep me", encoding="utf-8")
    own = tmp_path / "w" / ".llmw2" / name
    shutil.rmtree(own, ignore_errors=True)
    own.parent.mkdir(parents=True, exist_ok=True)
    link_folder(own, elsewhere)

    # ACT / ASSERT
    with pytest.raises(InputError, match="leads out of the wiki's own files"):
        WikiStore(tmp_path / "w", actor="test")
    assert [p.name for p in elsewhere.iterdir()] == ["thesis.txt"]


@pytest.fixture
def linked(tmp_path: Path) -> WikiStore:
    """A wiki with a note in `finance`, a folder that a person keeps on another disk."""
    store = WikiStore(tmp_path / "w", actor="test")
    store.init()
    folder, _ = store.create_folder(store.load(), "finance", "Money.")
    store.write_note(folder, title="Pricing", summary="s", body="b", tags=[], source=SOURCE)
    (store.root / "finance").rename(tmp_path / "another-disk")
    link_folder(store.root / "finance", tmp_path / "another-disk")
    return WikiStore(tmp_path / "w", actor="test")


def test_a_failed_write_in_a_folder_kept_elsewhere_is_put_back(linked: WikiStore) -> None:
    note = linked.root / "finance" / "pricing.md"
    before = note.read_bytes()

    with pytest.raises(RuntimeError), linked.lock():
        linked.delete_note("finance/pricing.md")
        raise RuntimeError("the filing failed")

    assert note.read_bytes() == before


def test_an_interrupted_write_in_a_folder_kept_elsewhere_loses_nothing_and_is_reported(linked: WikiStore) -> None:
    # ARRANGE: the process died after it deleted the note
    note = linked.root / "finance" / "pricing.md"
    before = note.read_bytes()
    section = txn.Txn(linked.root)
    section.before_remove(note)
    note.unlink()
    if section._fd is not None:
        os.close(section._fd)
    if section._seg is not None:
        section._seg.close()

    # ACT
    done = txn.recover(linked.root)

    # ASSERT
    [aside] = (linked.root / txn.JOURNAL_DIR).glob("aside-*")
    assert not note.exists() and [p.read_bytes() for p in (aside / "trash").iterdir()] == [before]
    [(path, why)] = txn.conflicts(linked.root)
    assert path.endswith("/undo") and "finance/pricing.md" in why and len(done.conflicts) == 1
    assert txn.recover(linked.root).conflicts == []  # said once, and the next section starts on an empty log
    shutil.rmtree(aside)
    assert txn.conflicts(linked.root) == []


def test_an_interrupted_purge_of_raw_copies_kept_elsewhere_is_undone(tmp_path: Path) -> None:
    store = WikiStore(tmp_path / "w", actor="test")
    store.init()
    kept = store.save_raw("the text", title="Report", resource=None)
    (store.root / "raw").rename(tmp_path / "another-disk")
    link_folder(store.root / "raw", tmp_path / "another-disk")
    raw = store.root / kept.lstrip("/")
    section = txn.Txn(store.root)
    section.before_remove(raw)
    raw.unlink()
    if section._fd is not None:
        os.close(section._fd)
    if section._seg is not None:
        section._seg.close()

    done = txn.recover(store.root)

    assert done.conflicts == [] and WikiStore(store.root, actor="test").read(kept).body.strip() == "the text"


def test_a_link_below_a_linked_folder_of_the_library_does_not_lead_the_undo_into_git(tmp_path: Path) -> None:
    # ARRANGE: a repository whose wiki/.llmw2 is the repository itself, with a link to its .git
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / "wiki").mkdir()
    link_folder(clone / "wiki" / ".llmw2", clone)
    link_folder(clone / "x", clone / ".git")
    trash = clone / "journal" / "trash"
    trash.mkdir(parents=True)
    (trash / "a").write_bytes(b"../assets")
    undo_log(clone / "wiki", {"t": "copy", "p": ".llmw2/x/commondir", "trash": "a", "pre": None, "post": None})

    # ACT
    WikiStore(clone / "wiki", actor="test").init()

    # ASSERT
    assert list((clone / ".git").iterdir()) == []


@pytest.mark.parametrize("kept_elsewhere", [False, True])
def test_a_crash_after_a_note_and_its_source_are_deleted_gives_both_back(tmp_path: Path, kept_elsewhere: bool) -> None:
    # ARRANGE
    store = WikiStore(tmp_path / "w", actor="test")
    store.init()
    folder, _ = store.create_folder(store.load(), "finance", "Money.")
    kept = store.save_raw("the text", title="Report", resource=None)
    store.write_note(folder, title="Pricing", summary="s", body="b", tags=[], source={"resource": kept, "title": "Report"})
    if kept_elsewhere:
        (store.root / "raw").rename(tmp_path / "another-disk")
        link_folder(store.root / "raw", tmp_path / "another-disk")
    store = WikiStore(store.root, actor="test")
    section = txn.Txn(store.root)

    # ACT: the process dies before the commit
    with txn.active(section):
        store.delete_note("finance/pricing.md")
    assert not (store.root / kept.lstrip("/")).exists()
    if section._fd is not None:
        os.close(section._fd)
    if section._seg is not None:
        section._seg.close()
    done = txn.recover(store.root)

    # ASSERT
    assert done.conflicts == [] and (store.root / "finance" / "pricing.md").is_file()
    assert WikiStore(store.root, actor="test").read(kept).body.strip() == "the text"
