# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Files put, edited, moved, deleted and left out at random, between one sync and the next, a rebuild that stops, or a note deleted: a
private file never taken does not enter, a rule that changed deletes no note, and what the wiki held of a file still there is not lost."""

from __future__ import annotations

import os
import random
import re
import time
from dataclasses import replace
from pathlib import Path

import pytest

from llmw2 import CLASSIC, LocalFolderSource, StepContext, sync
from llmw2.bundle import origin_index
from llmw2.errors import InputError
from llmw2.sources import local
from llmw2.sources.sync import documents
from tests.wiki.test_remember import make

FOLDERS = ("docs", "drafts", "drafts/old", "archive")
RULES = (".gitignore", ".llmwikiignore")


class Disk:
    """A folder of documents, and what is known of it without the wiki: which document is where, and which paths are left out."""

    def __init__(self, folder: Path, rng: random.Random) -> None:
        self.folder, self.rng = folder, rng
        self.at: dict[str, int] = {}  # path -> document
        self.said: dict[int, list[str]] = {}  # document -> the words only it had, one for each edit
        self.edited: set[int] = set()  # since the last sync
        self.lines: dict[str, set[str]] = {name: set() for name in RULES}
        self.own: set[str] = set()  # folders with a .gitignore of their own that says *
        self.n = 0
        folder.mkdir()
        self.act("put")

    def left_out(self, rel: str) -> bool:
        above = ["/".join(rel.split("/")[:n]) for n in range(1, rel.count("/") + 1)]
        return any(folder in self.own or any(folder in lines for lines in self.lines.values()) for folder in above)

    def write(self, rel: str, doc: int, time: int) -> None:
        self.n += 1
        self.said.setdefault(doc, []).append(f"word{self.n:04}")
        path = self.folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"topic: t{doc % 4}-1\n{self.said[doc][-1]}".encode())
        os.utime(path, (time, time))
        self.at[rel] = doc

    def free(self) -> str:
        return f"{self.rng.choice(FOLDERS)}/{self.rng.choice('abcd')}.md"

    def act(self, kind: str) -> None:
        rel, to = self.rng.choice(sorted(self.at) or [""]), self.free()
        if kind == "put" and to not in self.at:
            self.write(to, len(self.said), 1_700_000_000 + self.rng.randint(0, 1))  # as a checkout: many of one time and size
        elif kind == "edit" and rel:
            self.write(rel, self.at[rel], 1_700_001_000 + self.n)
            self.edited.add(self.at[rel])
        elif kind == "delete" and rel:
            (self.folder / rel).unlink()
            del self.at[rel]
        elif kind in ("move", "move and edit") and rel and to not in self.at:
            (self.folder / to).parent.mkdir(parents=True, exist_ok=True)
            (self.folder / rel).rename(self.folder / to)
            self.at[to] = doc = self.at.pop(rel)
            if kind == "move and edit":
                self.write(to, doc, 1_700_001_000 + self.n)
                self.edited.add(doc)
        elif kind == "move folder":
            old, new = self.rng.sample(("docs", "drafts", "archive"), 2)
            if (self.folder / old).is_dir() and not (self.folder / new).exists():
                (self.folder / old).rename(self.folder / new)
                self.at = {re.sub(f"^{old}/", f"{new}/", path): doc for path, doc in self.at.items()}
                self.own = {re.sub(f"^{old}(?=/|$)", new, path) for path in self.own}
        elif kind == "rule":
            name, folder = self.rng.choice(RULES), self.rng.choice(FOLDERS)
            self.lines[name] ^= {folder}
            (self.folder / name).write_text("".join(f"/{line}/\n" for line in sorted(self.lines[name])), "utf-8")
        elif kind == "own rule" and (self.folder / (folder := self.rng.choice(FOLDERS))).is_dir():
            self.own ^= {folder}
            (self.folder / folder / ".gitignore").write_text("*\n" if folder in self.own else "", "utf-8")


STEPS = ("sync", "sync", "sync and purge", "sync and purge", "rebuild", "rebuild from the folder")
STOPS = (*STEPS, "rebuild that stops", "rebuild that stops")
GONE = (*STOPS, "delete a note", "delete a folder", "clear")
# without the care for what the rules leave out the first four lose a note, and from the fourth on a private file enters
STORIES = [(seed, local.PAGE, STEPS) for seed in (1002, 1006, 1012, 1013, 1043, 1051, 1066, 1107)]
# pages of one change: when what moved together is not all in one page, it is given again and the sync never ends
STORIES += [(seed, 1, STEPS) for seed in (1212, 1242, 1248)]
# rebuilds from the folder that stop, and files read by a step of the user's: the last two follow a file renamed where it is left out
STORIES += [(seed, local.PAGE, STOPS) for seed in (2007, 2011, 2017, 2022, 2031, 3027)]
# what the user deletes after one of them, a note, a folder or the whole wiki, does not come back when it is left out
STORIES += [(seed, local.PAGE, GONE) for seed in (5006, 5440, 5664, 5772, 5780)]


def away() -> bytes:
    raise OSError("the drive went away")


def read(ctx: StepContext, data: bytes, filename: str) -> str:
    return f"{data.decode()}\nRead by a step of the user's."


@pytest.mark.parametrize(("seed", "page", "steps"), STORIES)
def test_whatever_happens_nothing_private_enters_and_no_rule_deletes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int, page: int, steps: tuple[str, ...]
) -> None:
    monkeypatch.setattr(local, "PAGE", page)
    rng = random.Random(seed)
    disk = Disk(tmp_path / "docs", rng)
    wiki, _ = make(tmp_path / "wiki", steps=replace(CLASSIC, name="mine", extract=read) if steps is not STEPS else CLASSIC)
    start = f"local:{disk.folder.resolve()}:"
    was: dict[str, int] = {}  # the documents the wiki follows, by the path the last sync found them at
    out: set[str] = set()  # the paths among those that were left out then
    synced: set[str] = set()  # those of the last sync: the next does not know the time of a file a rebuild from the folder took since
    due: set[str] = set()  # those a rebuild from the folder that stopped has not filed yet

    def words() -> set[str]:
        return set(re.findall(r"word\d{4}", "".join(p.read_text("utf-8") for p in (wiki.store.root / "raw").glob("*.md"))))

    monkeypatch.setattr(origin_index, "RACY_NS", 50_000_000)
    for _ in range(8):
        time.sleep(0.06)  # a sync takes the raw copies of the turns before for settled, and reads only those written since
        for _ in range(rng.randint(1, 4)):
            disk.act(rng.choice(("put", "put", "edit", "delete", "move", "move and edit", "move folder", "rule", "own rule")))
        before, step = words(), rng.choice([s for s in steps if s != "rebuild" or not due])  # of the wiki's copies: it ends the other
        held = {key.removeprefix(start) for key in wiki.store.origin_keys(start, in_force=True)} | due
        used = {key.removeprefix(start) for key in wiki.store.origin_keys(start)}
        if step.startswith(("delete", "clear")):
            found = sorted(note.rel for note in wiki.store.load().all_notes())
            if step == "clear":
                wiki.clear()
                due = set()
            elif found:
                path = rng.choice(found)
                wiki.delete_note(path) if step == "delete a note" else wiki.delete_folder("/" + path.split("/")[0])
            force = {key.removeprefix(start) for key in wiki.store.origin_keys(start, in_force=True)}
            was = {rel: doc for rel, doc in was.items() if rel in force | due}
            out, synced = out & (force | due), synced & force
            continue
        try:
            if step == "rebuild":  # of each document the last text taken stays
                keys = wiki.store.origin_keys(start)
                wiki.rebuild(wiki.raw_items())
                assert wiki.store.origin_keys(start) == keys and words() <= before
                assert {start + rel for rel in held} == wiki.store.origin_keys(start, in_force=True)
                continue
            if step.startswith("rebuild"):
                items = documents(LocalFolderSource(disk.folder), wiki)
                if not items:
                    continue
                if step == "rebuild that stops":
                    n = rng.randrange(len(items))
                    assert wiki.rebuild([*items[:n], *(replace(item, fetch=away) for item in items[n:])]).stopped
                else:
                    assert wiki.rebuild(items).stopped is None
            else:
                report = sync(wiki, LocalFolderSource(disk.folder), purge_removed=step == "sync and purge")
                assert (report.errors, report.stopped) == ([], None)
        except InputError as stopped:  # not a document left in the folder: nothing is done
            assert "lists no document" in str(stopped)
            assert words() == before
            continue
        after = words()
        followed = {was[rel] for rel in held if rel in was}
        for rel, doc in disk.at.items():
            if disk.left_out(rel) and rel not in held and doc not in followed:
                assert disk.said[doc][-1] not in after - before, (step, rel)
        if step.startswith("sync"):
            now = {doc: rel for rel, doc in disk.at.items()}
            for rel, doc in was.items():
                private = rel in out or disk.left_out(rel)
                if rel not in held or rel in disk.at or not before.intersection(disk.said[doc]):
                    continue  # not followed any more, or what is there now is taken for an edit of it
                same = doc in now and (doc not in disk.edited or now[doc].split("/")[-1] == rel.split("/")[-1])
                if private or same:
                    assert after.intersection(disk.said[doc]), (step, rel, now.get(doc))
        force = {key.removeprefix(start) for key in wiki.store.origin_keys(start, in_force=True)}
        if step.startswith("sync"):  # a file only renamed where it is left out is still followed
            for rel, doc in was.items():
                if rel not in synced & held - due or rel in disk.at or not disk.left_out(rel) or doc not in now or doc in disk.edited:
                    continue
                if disk.left_out(now[doc]) and now[doc] not in used:  # nor the path of another, gone before
                    assert now[doc] in force, (step, rel, now[doc])
            disk.edited.clear()
            synced = force.intersection(disk.at)
        due = {rel for rel in held if rel in disk.at} - force if step == "rebuild that stops" else set()
        assert held.intersection(disk.at) <= force | due, step
        force = force | due
        was = {rel: disk.at.get(rel, was.get(rel, -1)) for rel in force}
        was = {rel: doc for rel, doc in was.items() if doc >= 0}
        out = {rel for rel in was if disk.left_out(rel)}
    wiki.close()
