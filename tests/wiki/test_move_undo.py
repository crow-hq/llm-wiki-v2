# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The moves of whole folders (an area renamed, two merged, one confirmed, the tidy-up of a batch) are done whole or not at all: whenever
the process dies, also while the next one undoes the move, whatever a person or another program did to the files meanwhile."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import errno
import os
import shutil
import struct
import subprocess
import sys
import time
import zlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.bundle import journal, txn
from llmw2.bundle.check import check
from llmw2.bundle.store import WikiStore, write_atomic
from llmw2.errors import FilerError, InputError
from llmw2.models.usage import UsageTracker
from tests.wiki import txn_child
from tests.wiki.fakes import ContentLLM
from tests.wiki.problems import errors
from tests.wiki.test_filer_rehearse import ContentClassifier
from tests.wiki.test_path_safety import link_folder
from tests.wiki.test_txn import ROOT, child, digest

STRIDE = int(os.environ.get("LLMW2_TXN_STRIDE", "7"))  # 1: a crash before every system call; 7 in a run of the suite
FORMATS = ["line", "segment"]
WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="elsewhere an open file does not hold its folder")

Tree = tuple[str, tuple[str, ...]]


def tree(root: Path) -> Tree:
    """The bundle: its files, without times, and its folders."""
    folders = (p.relative_to(root) for p in root.rglob("*") if p.is_dir())
    return digest(root, normalize=True), tuple(sorted(f.as_posix() for f in folders if ".llmw2" not in f.parts))


def titles(root: Path) -> list[str]:
    return sorted(n.title for n in WikiStore(root, actor="test").load().all_notes())


@pytest.fixture
def base(tmp_path: Path) -> Path:
    root = tmp_path / "base"
    txn_child.setup_areas(root)
    return root


def copy(base: Path, name: str) -> Path:
    return Path(shutil.copytree(base, base.parent / name))


def clean(base: Path, move: str, fmt: str = "") -> tuple[Tree, int]:
    """What the move gives when nothing stops it, and the system calls it makes."""
    where = copy(base, f"clean-{move}")
    done = child(where, move, 0, fmt)
    assert done.returncode == 0, done.stderr
    return tree(where), int(done.stdout.strip().splitlines()[-1])


def crashed(base: Path, move: str, fmt: str = "") -> Path:
    """The bundle of a process that died as the move's last section was to commit: everything is moved, and has to go back."""
    where = copy(base, "crashed")
    assert child(where, move, -2 if move == "lift" else -1, fmt).returncode == 3 and txn.pending(where)
    return where


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("move", ["rename", "mergeroots", "confirm", "lift"])
def test_a_crash_before_any_system_call_of_a_move_leaves_the_wiki_as_before_or_as_after(base: Path, move: str, fmt: str) -> None:
    before, notes = tree(base), titles(base)
    after, total = clean(base, move, fmt)
    whole = {before, after}
    if move == "lift":  # a folder to a section: one tidied and the other not yet is a whole wiki too
        whole.add(clean(base, "lift1", fmt)[0])

    def one(n: int, again: int = 0) -> str | None:
        work = copy(base, f"crash-{n}-{again}")
        assert child(work, move, n, fmt).returncode == 3, f"no crash at call {n}"
        if again:  # the next process dies too, as it undoes the move (or not, when it has less to do)
            child(work, "recover", again, fmt)
        elif STRIDE == 1 and (why := one(n, 1 + n * 7 % 50)):
            return f"{why}, and a crash of the next"
        WikiStore(work, actor="test").init()  # the next process to open the bundle
        now, problems = tree(work), [str(p) for p in errors(check(work))]
        if now not in whole or problems or txn.pending(work) or titles(work) != notes or list(work.rglob("*.tmp")):
            return f"call {n}: {problems or 'neither as before nor as after'}"
        if now == before and (child(work, move, 0, fmt).returncode != 0 or tree(work) != after):
            return f"call {n}: made again, it gives something else"
        return None

    with ThreadPoolExecutor(4) as pool:
        assert [why for why in pool.map(one, range(1, total + 1, STRIDE)) if why] == []


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("move", ["rename", "mergeroots", "confirm", "lift"])
def test_a_crash_while_a_move_is_undone_is_undone_by_the_next(base: Path, move: str, fmt: str) -> None:
    whole = clean(base, "lift1", fmt)[0] if move == "lift" else tree(base)
    half = crashed(base, move, fmt=fmt)
    assert tree(half) != whole
    total = int(child(copy(half, "undone"), "recover", 0, fmt).stdout.strip().splitlines()[-1])

    def one(n: int) -> str | None:
        work = copy(half, f"again-{n}")
        assert child(work, "recover", n, fmt).returncode == 3, f"no crash at call {n}"
        WikiStore(work, actor="test").init()
        if tree(work) != whole or errors(check(work)) or txn.pending(work) or list(work.rglob("*.tmp")):
            return f"call {n}: {[str(p) for p in check(work)]}"
        return None

    with ThreadPoolExecutor(4) as pool:
        assert [why for why in pool.map(one, range(1, total + 1, STRIDE)) if why] == []


@pytest.mark.parametrize("fmt", FORMATS)
def test_what_a_person_wrote_after_the_crash_is_kept_where_the_folder_goes_back(base: Path, fmt: str) -> None:
    half = crashed(base, "lift", fmt=fmt)
    for name in ("eight.md", "nine.md", "new.md"):  # the move wrote the first two (their links changed); the third is new
        (half / "w/x" / name).write_text(f"{name}, by hand\n", encoding="utf-8")

    WikiStore(half, actor="test").init()

    assert not (half / "w/x").exists() and not txn.pending(half)
    for name in ("eight.md", "nine.md", "new.md"):
        assert (half / "w/in/x" / name).read_text(encoding="utf-8") == f"{name}, by hand\n"
    left = [str(p) for p in check(half) if "interrupted filing" in str(p)]
    assert [p.partition(":")[0] for p in left] == ["w/in/x/eight.md", "w/in/x/nine.md"]


def test_the_old_folder_made_again_after_the_crash_takes_its_files_back(base: Path) -> None:
    half = crashed(base, "rename")
    same = (half / "money/two.md").read_bytes()
    (half / "a/deep").mkdir(parents=True)
    (half / "a/two.md").write_bytes(same)  # a synchronisation client that brought a note back
    (half / "a/deep/three.md").write_text("another text\n", encoding="utf-8")

    WikiStore(half, actor="test").init()

    assert not txn.pending(half)
    assert (half / "a/two.md").read_bytes() == same and not (half / "money/two.md").exists()
    assert (half / "a/one.md").is_file() and (half / "a/deep/photo.bin").is_file()
    assert (half / "a/deep/three.md").read_text(encoding="utf-8") == "another text\n"  # neither is lost: the other stays where it was
    assert [p.relative_to(half).as_posix() for p in (half / "money").rglob("*") if p.is_file()] == ["money/deep/three.md"]
    assert any(str(p).startswith("money/deep/three.md") and "another file or a link has its place" in str(p) for p in check(half))


def test_two_processes_that_come_after_the_crash_undo_it_once_and_both_write(base: Path) -> None:
    half = crashed(base, "rename")

    with ThreadPoolExecutor(2) as pool:
        done = list(pool.map(lambda _: child(half, "new0", 0), range(2)))

    assert [d.returncode for d in done] == [0, 0], [d.stderr for d in done]
    assert sum("restored the wiki" in d.stderr for d in done) == 1
    assert titles(half) == sorted([*titles(base), "New", "New"])
    assert not (half / "money").exists() and errors(check(half)) == []


def test_a_merge_of_a_folder_that_holds_another_file_changes_nothing(base: Path) -> None:
    (base / "b/deep/scan.png").write_bytes(b"not a note")
    before = tree(base)

    with pytest.raises(InputError, match=r"scan\.png"):
        txn_child.open_wiki(base).merge_roots("/b", "/a")

    assert tree(base) == before and errors(check(base)) == []


def test_a_move_tells_the_search_where_the_notes_are(base: Path) -> None:
    wiki = txn_child.open_wiki(base)
    assert {h.path for h in wiki.search("Four")} >= {"a/deep/four.md"}

    wiki.rename_root("/a", "money")

    found = {h.path for h in wiki.search("Four")}
    assert "money/deep/four.md" in found and not any(p.startswith("a/") for p in found)


# -- another program in the folder (Windows) ---------------------------------------------------------------------------

HOLDER = """
import ctypes, os, sys
kind, note = sys.argv[1], sys.argv[2]
def hold(path, access, share, flags):
    create = ctypes.WinDLL("kernel32").CreateFileW
    create.restype = ctypes.c_void_p
    assert create(path, access, share, None, 3, flags, None) != ctypes.c_void_p(-1).value
if kind == "reader": kept = open(note)  # shared to read and write, not to delete
if kind == "alone": hold(note, 0x80000000, 0, 0x80)
if kind == "sharing": hold(note, 0x80000000, 7, 0x80)
if kind == "watcher": hold(os.path.dirname(note), 1, 7, 0x02000000)  # as a file watcher does
if kind == "terminal": os.chdir(os.path.dirname(note))
print("held", flush=True)
sys.stdin.read()
"""


@contextmanager
def held(kind: str, note: Path) -> Iterator[None]:
    """Another process that holds `note`, or is in its folder, until the block ends."""
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, kind, str(note)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=ROOT
    )
    assert holder.stdin is not None and holder.stdout is not None
    try:
        assert holder.stdout.readline().strip() == "held"
        yield
    finally:
        holder.stdin.close()
        holder.wait(30)
        holder.stdout.close()


@WINDOWS
@pytest.mark.parametrize("kind", ["reader", "alone", "sharing", "watcher", "terminal"])
def test_a_folder_another_program_holds_is_not_renamed_and_nothing_changes(base: Path, kind: str) -> None:
    before = tree(base)
    wiki = txn_child.open_wiki(base)

    with held(kind, base / "a/deep/four.md"), pytest.raises(InputError, match="is in it, or has a file of it open"):
        wiki.rename_root("/a", "money")

    assert tree(base) == before and not txn.pending(base)
    wiki.rename_root("/a", "money")
    assert (base / "money/one.md").is_file()


@WINDOWS
@pytest.mark.parametrize("kind", ["sharing", "watcher", "terminal"])
def test_a_program_in_the_folder_does_not_stop_the_undo(base: Path, kind: str) -> None:
    before = tree(base)
    half = crashed(base, "rename")

    with held(kind, half / "money/deep/four.md"):
        assert child(half, "new0", 0).returncode == 0  # a writer undoes the move, then writes
        assert titles(half) == sorted([*titles(base), "New"])
        assert not [p for p in (half / "money").rglob("*") if p.is_file()]

    shutil.rmtree(half / "money", ignore_errors=True)  # what a terminal in it leaves: an empty folder
    assert set(before[1]) == set(tree(half)[1]) and errors(check(half)) == []


@WINDOWS
@pytest.mark.parametrize("kind", ["reader", "alone"])
def test_a_file_held_open_makes_the_writers_wait_and_loses_nothing(base: Path, kind: str) -> None:
    half = crashed(base, "rename")
    llm = ContentLLM(UsageTracker())
    wiki = Wiki(WikiConfig(bundle=half, mode="crow", concurrency=1), llm=llm, classifier=ContentClassifier(llm.usage))

    with held(kind, half / "money/deep/four.md"):
        for _ in range(2):  # each writer that comes tries again, and says what to close
            with pytest.raises(txn.RestoreBlocked, match=r"money/deep/four\.md is held by another program"):
                wiki.rename_root("/b", "other")
        assert (half / "a/one.md").is_file()  # all the others are back
        size, tail = (half / txn.UNDO_FILE).stat().st_size, txn.read_records(half / txn.UNDO_FILE)
        with pytest.raises(txn.RestoreBlocked):
            wiki.rename_root("/b", "other")
        assert (half / txn.UNDO_FILE).stat().st_size == size and txn.read_records(half / txn.UNDO_FILE) == tail  # it does not grow
        (half / "b/five.md").unlink()  # what a person does meanwhile is not undone when it goes on
        txn_child.MOVES["lift"](wiki)  # the end of a batch comes back, with nothing tidied
        saved = wiki.remember("The boiler is serviced in May.", title="Boiler")
        with pytest.raises(FilerError, match="close it there, and the wiki goes on by itself"):
            saved.wait(30)
        assert "Boiler" in {h.title for h in wiki.search("boiler")}
        other = Wiki(WikiConfig(bundle=half, mode="crow"), llm=llm, classifier=ContentClassifier(llm.usage))  # as another process
        for one in (wiki, other):  # said only while the lock is free: a filer may be trying again right now
            end = time.monotonic() + 30
            while not any("/money/deep/four.md is held by another program: close it" in w for w in one.status()["warnings"]):
                assert time.monotonic() < end
                time.sleep(0.05)

    assert saved.wait(60)["note"]  # by itself, once the file is let go
    assert txn.blocked(half) is None
    assert not (half / "money").exists() and not (half / "b/five.md").exists() and (half / "w/in").is_dir()
    assert (half / "a/deep/four.md").is_file() and (half / "a/deep/photo.bin").is_file()
    wiki.close()


@WINDOWS
@pytest.mark.parametrize("kind", ["reader", "alone"])
@pytest.mark.parametrize("move, name", [
    ("rename", "b/five.md"), ("lift", "w/x/eight.md"), ("mergeroots", "a/five.md"), ("mergeroots", "a/one.md"), ("confirm", "fresh/one.md"),
    ("lift1", "w/in/y/twelve.md"),
])
def test_a_held_note_that_the_move_changed_waits_too(base: Path, move: str, name: str, kind: str) -> None:
    whole = clean(base, "lift1")[0] if move == "lift" else tree(base)
    half = crashed(base, move)

    store = WikiStore(half, actor="test")
    with held(kind, half / name), pytest.raises(txn.RestoreBlocked, match=f"{name} is held by another program"), store.lock():
        pass

    store.init()
    assert tree(half) == whole and errors(check(half)) == [] and txn.blocked(half) is None


@WINDOWS
@pytest.mark.parametrize("move, new, old", [
    ("mergeroots", "a/five.md", "b/five.md"), ("confirm", "fresh/one.md", "a/one.md"),
    ("lift1", "w/in/y/twelve.md", "w/in/y/solo/twelve.md"),
])
def test_a_held_note_written_in_its_new_place_waits_also_before_the_old_one_is_deleted(base: Path, move: str, new: str, old: str) -> None:
    before = tree(base)
    half = base
    for n in range(1, 400, 2):
        half = copy(base, f"both-{n}")
        assert child(half, move, n).returncode == 3
        if (half / new).is_file():
            break
    assert (half / old).is_file()

    store = WikiStore(half, actor="test")
    with held("alone", half / new), pytest.raises(txn.RestoreBlocked, match=f"{new} is held by another program"), store.lock():
        pass

    store.init()
    assert tree(half) == before and errors(check(half)) == []


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_crash_while_the_files_go_back_one_by_one_is_undone_by_the_next(base: Path, fmt: str) -> None:
    half = crashed(base, "rename", fmt=fmt)
    (half / "a").mkdir()  # the old folder made again: the files of the new one go back into it, one by one
    (half / "a/mine.md").write_text("by hand\n", encoding="utf-8")
    done = copy(half, "undone")
    total = int(child(done, "recover", 0, fmt).stdout.strip().splitlines()[-1])
    assert (done / "a/deep/four.md").is_file() and not (done / "money").exists()

    for n in range(1, total + 1, STRIDE):
        work = copy(half, f"again-{n}")
        assert child(work, "recover", n, fmt).returncode == 3, f"no crash at call {n}"
        WikiStore(work, actor="test").init()
        assert tree(work) == tree(done) and not txn.pending(work), f"call {n}"


@pytest.mark.parametrize("newer", ["kind", "v", "committed", "segment", "not json", "segment kind", "segment body"])
def test_the_log_of_a_newer_version_is_not_undone_nor_emptied_and_the_error_says_what_to_do(base: Path, newer: str) -> None:
    undo = base / txn.UNDO_FILE
    if newer == "segment":  # the segment itself is of another format
        undo.write_bytes(journal.Header(journal.VERSION + 1, 1, 7, "undo").pack() + b"what only it can read")
    elif newer.startswith("segment"):
        kind, body = (journal.T_UNDO + 1, journal.encode_body({"t": "new"})) if newer == "segment kind" else (journal.T_UNDO, b"\xff" * 8)
        undo.write_bytes(journal.Header(journal.VERSION, 1, 7, "undo").pack() + journal.pack_record(7, 1, 0, kind, 0, body) + bytes(64))
    elif newer == "not json":
        undo.write_bytes(b"%08x %s\n" % (zlib.crc32(b"swap a b"), b"swap a b"))
    else:
        records: list[dict[str, Any]] = [{"t": "new", "p": "a/two.md", "post": txn.digest((base / "a/two.md").read_bytes())}]
        records.append({"t": "new", "p": "a/one.md", "v": 2} if newer == "v" else {"t": "swap", "p": "a"})
        undo.write_bytes(b"".join(txn._encode(r) for r in [*records, *([{"t": "commit"}] if newer == "committed" else [])]))
    before, log = tree(base), undo.read_bytes()
    llm = ContentLLM(UsageTracker())

    wiki = Wiki(WikiConfig(bundle=base, mode="crow", concurrency=1), llm=llm, classifier=ContentClassifier(llm.usage))
    with pytest.raises(txn.RestoreBlocked, match="open the wiki with that version"):
        wiki.rename_root("/a", "money")
    saved = wiki.remember("The boiler is serviced in May.", title="Boiler")
    with pytest.raises(FilerError, match="a newer version of llmwiki2"):
        saved.wait(30)

    with pytest.raises(txn.RestoreBlocked, match="delete that file: nothing is lost"):
        txn.wipe(base)

    assert tree(base) == before and undo.read_bytes() == log and wiki.search("one")  # it can still be read
    assert any("delete that file" in w for w in wiki.status()["warnings"])
    undo.unlink()  # what the message says, for who does not have that version
    assert saved.wait(60)["note"] and errors(wiki.check()) == []
    wiki.close()


@pytest.mark.parametrize("damage", ["header", "torn", "zeros", b"{}", b"[1]", b'{"t":["new"]}', b'{"v":1,"p":"a"}'])
@pytest.mark.parametrize("fmt", FORMATS)
def test_a_log_that_is_damaged_does_not_stop_the_wiki(base: Path, damage: str | bytes, fmt: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(txn, "PREALLOCATED", fmt == "segment")
    section = txn.Txn(base, id=None)
    section.before_write(base / "a/new.md", b"x")
    section.abandon()
    undo = base / txn.UNDO_FILE
    data = undo.read_bytes()
    start = journal.HEADER_SIZE if fmt == "segment" else 0
    if damage == "header":
        data = data[:9] + b"\xff" * 30 + data[39:]
    elif isinstance(damage, bytes) and fmt == "segment":  # a record whose checksum is right, and that says nothing
        header = journal.parse_header(data)
        assert header is not None
        if damage == b"[1]":
            pytest.skip("in a segment it is a body this version cannot read")
        body = struct.pack("<I", len(damage)) + damage
        data = data[:start] + journal.pack_record(header.salt, 1, 0, journal.T_UNDO, 0, body) + bytes(64)
    elif isinstance(damage, bytes):
        data = b"%08x %s\n" % (zlib.crc32(damage), damage)
    else:
        data = data[: start + 1] + (bytes(len(data) - start - 1) if damage == "zeros" else b"")
    undo.write_bytes(data)
    before = tree(base)

    WikiStore(base, actor="test").init()

    assert tree(base) == before and not txn.pending(base) and txn.blocked(base) is None


def test_a_note_written_and_then_moved_in_one_section_is_known_to_be_moving(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = tree(base)
    section = txn.Txn(base, id=None)
    with txn.active(section):
        write_atomic(base / "a/one.md", "written first\n")
        section.declare(images=[base / "a/one.md"], gone=True)
        write_atomic(base / "b/one-2.md", "written first\n")
    section.abandon()  # it died before the old note was deleted

    def held_file(*_: Any, **__: Any) -> None:
        raise PermissionError(errno.EACCES, "held")

    with monkeypatch.context() as patch:
        patch.setattr(txn, "_remove", held_file)
        with pytest.raises(txn.RestoreBlocked, match=r"^/b/one-2\.md is held"):
            txn.recover(base)

    assert txn.recover(base).conflicts == [] and tree(base) == before


NAMES = [f"Perch{chr(0xE9)}", f"Perche{chr(0x301)}", f"{chr(0x130)}stanbul", chr(0x3A3) + chr(0x391), chr(0x65E5) + chr(0x672C)]
NAMES += [chr(0x1F600), "PROGET~1", "1. A plan", "RAWDATA", "raw2", "x.y", "log"]


@pytest.mark.parametrize("top", ["", f"Above {chr(0xE8)}/one/"])
@pytest.mark.parametrize("again", [False, True])
def test_a_folder_of_any_name_goes_back_also_with_the_wiki_behind_a_link(tmp_path: Path, top: str, again: bool) -> None:
    for i, (was, to) in enumerate(zip(NAMES, [*NAMES[5:], *NAMES[:5]], strict=True)):
        root, door = tmp_path / f"w{i}", tmp_path / f"door{i}"
        (root / top / was / "deep").mkdir(parents=True)
        for note in ("n.md", "deep/m.md"):
            (root / top / was / note).write_text(note, encoding="utf-8")
        link_folder(door, root)
        before = tree(root)
        section = txn.Txn(door if i % 2 else root, id=None)
        with txn.active(section):
            txn.replace_dir(section.root / top / was, section.root / top / to)
        section.abandon()
        if again:  # somebody made it again: its files go back one by one
            (root / top / was).mkdir()

        assert txn.recover(root if i % 2 else door).conflicts == [] and tree(root) == before, was


def test_a_folder_goes_back_also_when_the_one_it_came_from_is_gone(tmp_path: Path) -> None:
    (tmp_path / "p/x").mkdir(parents=True)
    (tmp_path / "p/x/one.md").write_text("one", encoding="utf-8")
    (tmp_path / "q").mkdir()
    section = txn.Txn(tmp_path, id=None)
    with txn.active(section):
        txn.replace_dir(tmp_path / "p/x", tmp_path / "q/x")
    (tmp_path / "p").rmdir()  # a person, as it is empty

    assert section.rollback().conflicts == []
    assert (tmp_path / "p/x/one.md").read_text(encoding="utf-8") == "one" and not (tmp_path / "q/x").exists()


@WINDOWS
def test_the_file_to_close_is_the_one_in_the_folder_made_again(base: Path) -> None:
    half = crashed(base, "rename")
    (half / "a").mkdir()
    (half / "a/two.md").write_text("by hand\n", encoding="utf-8")

    store = WikiStore(half, actor="test")
    with held("alone", half / "a/two.md"), pytest.raises(txn.RestoreBlocked, match=r"^/a/two\.md is held"), store.lock():
        pass

    store.init()
    assert (half / "a/two.md").read_text(encoding="utf-8") == "by hand\n" and (half / "money/two.md").is_file()


def test_a_place_that_cannot_be_reached_does_not_stop_the_wiki(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    half = crashed(base, "rename")
    move = os.replace

    def refuse(src: Any, dst: Any) -> None:
        if Path(dst).name in ("a", "two.md"):
            raise OSError(errno.EXDEV, "another disk")
        move(src, dst)

    monkeypatch.setattr(os, "replace", refuse)
    WikiStore(half, actor="test").init()

    assert not txn.pending(half) and (half / "a/one.md").is_file() and (half / "money/two.md").is_file()
    assert any("money/two.md" in str(p) and "another disk" in str(p) for p in check(half))


def test_a_text_changed_by_hand_is_named_where_it_ends_when_the_next_process_dies_between_two_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a/deep/empty").mkdir(parents=True)
    note = tmp_path / "a/deep/one.md"
    note.write_text("one", encoding="utf-8")
    section = txn.Txn(tmp_path, id=None)
    with txn.active(section):
        txn.replace_dir(tmp_path / "a", tmp_path / "z")
        txn.replace_dir(tmp_path / "z/deep", tmp_path / "z/lower")
        write_atomic(tmp_path / "z/lower/one.md", "two")
    (tmp_path / "z/lower/one.md").write_text("by hand", encoding="utf-8")
    back = txn._move_back

    def dies(root: Path, records: Any, now: str, was: str) -> Any:
        back(root, records, now, was)
        raise KeyboardInterrupt

    monkeypatch.setattr(txn, "_move_back", dies)
    with pytest.raises(KeyboardInterrupt):
        section.rollback()
    monkeypatch.undo()

    txn.recover(tmp_path)

    assert note.read_text(encoding="utf-8") == "by hand" and [rel for rel, _ in txn.conflicts(tmp_path)] == ["a/deep/one.md"]


def test_a_folder_made_again_gets_its_empty_folders_back_too(base: Path) -> None:
    (base / "a/deep/empty").mkdir()
    half = crashed(base, "rename")
    (half / "a").mkdir()

    WikiStore(half, actor="test").init()

    assert (half / "a/deep/empty").is_dir() and not (half / "money").exists()


@WINDOWS
def test_a_folder_that_cannot_be_tidied_stays_as_it_is_and_the_batch_ends(base: Path) -> None:
    one_step = clean(base, "lift1")[0]

    with held("reader", base / "w/in/x/eight.md"):
        txn_child.MOVES["lift"](txn_child.open_wiki(base))

    assert tree(base) == one_step and errors(check(base)) == []
