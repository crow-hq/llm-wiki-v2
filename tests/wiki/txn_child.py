# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A child process of `test_txn`: one write section of the store, killed (`os._exit`) before the N-th durable system call.

    python -m tests.wiki.txn_child <bundle> <scenario> <crash-at>     crash-at 0: no crash, print the number of calls made
                                                                      crash-at -N: at the commit of the N-th section, all written
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import os
import sys
from collections.abc import Callable
from pathlib import Path

from llmw2 import Wiki, WikiConfig
from llmw2.bundle import txn
from llmw2.bundle.proposals import Proposal, write_proposals
from llmw2.bundle.store import WikiStore, write_atomic
from llmw2.bundle.tree import Folder
from llmw2.models.usage import UsageTracker

CALLS = ("replace", "fsync", "fdatasync", "write", "pwrite", "link", "ftruncate", "unlink", "rmdir", "mkdir", "rename")
GROUP = "a"  # the folder the scenarios work in; it holds notes "Note 1" ... "Note 6"


def setup(root: Path) -> None:
    """The bundle before a scenario: a folder with six notes, each with a raw copy and a log line."""
    store = WikiStore(root, actor="test")
    store.init()
    with store.lock():
        folder, _ = store.create_folder(store.load(), GROUP, "A folder.")
        for n in range(1, 7):
            raw = store.save_raw(f"Text of note {n}.", title=f"Note {n}", resource=None)
            store.write_note(
                folder, title=f"Note {n}", summary=f"About {n}.", body="# Overview\n\nFacts.", tags=[], source={"resource": raw}
            )
            store.append_log("Created", f"Note {n}")


def setup_linked(root: Path) -> None:
    """`setup`, and a log line for each note that names it by its path and its title, with an author (what a filing writes)."""
    setup(root)
    store = WikiStore(root, actor="test")
    with store.lock():
        for n in range(1, 7):
            store.append_log("Linked", "Facts of the note, with a secret in it", f"{GROUP}/note-{n}.md", f"Note {n}")


def _folder(store: WikiStore) -> Folder:
    found = store.load().find(GROUP)
    assert found is not None
    return found


def _new(store: WikiStore, links: int, declare: bool = False) -> None:
    folder = _folder(store)
    raw_slug = note_slug = None
    if declare:  # the way a filing does it: one undo record for the two files it makes and the two it appends to
        raw_slug, note_slug = store.declare_filing(folder, raw_title="New", note_title="New")
    raw = store.save_raw("A new text.", title="New", resource=None, slug=raw_slug)
    note = store.write_note(
        folder, title="New", summary="About new.", body="# Overview\n\nFacts.", tags=[], source={"resource": raw}, slug=note_slug
    )
    for other in folder.notes[:links]:
        if other is not note:
            store.link(note, other)
    store.append_log("Created", "New", note.rel, note.title)


def _merge(store: WikiStore) -> None:
    folder = _folder(store)
    note = folder.notes[0]
    raw = store.save_raw("More text.", title="More", resource=None)
    store.update_note(
        note, title="Note 1 revised", summary="About one, revised.", body="# Overview\n\nMore facts.", tags=["x"], source={"resource": raw}
    )
    store.append_log("Merged", "Note 1", note.rel, note.title)


def _split(store: WikiStore) -> None:
    folder = _folder(store)
    sub, _ = store.create_folder(folder, "sub", "A subject.", " (split)")
    for note in list(folder.notes)[:2]:
        store.move_note(note.rel, sub.rel)
    store.append_log("Split", "2 opened", f"{folder.rel}/index.md", folder.label)


def _tidy(store: WikiStore) -> None:
    folder = _folder(store)
    sub, _ = store.create_folder(folder, "lone", "One note.")
    note = folder.notes[0]
    store.move_note(note.rel, sub.rel)
    store.move_note(f"{sub.rel}/{note.path.name}", folder.rel)
    store.remove_empty_folder(sub.rel, "emptied")


def _delete(store: WikiStore) -> None:
    store.delete_note(f"{GROUP}/note-3.md")


def _append(store: WikiStore) -> None:
    txn.append(store.root / "log.md", "* **Appended**: one\n")
    txn.append(store.root / "log.md", "* **Appended**: two\n")
    txn.append(store.root / "fresh.txt", "new\n")


def _scrub(store: WikiStore) -> None:
    store.scrub_log([f"{GROUP}/note-3.md", f"{GROUP}/note-5.md"])


def _scrub_and_delete(store: WikiStore) -> None:
    store.delete_note(f"{GROUP}/note-3.md")
    store.scrub_log([f"{GROUP}/note-3.md", "[Note 3]("])


def _scrub_then_append(store: WikiStore) -> None:
    store.scrub_log([f"{GROUP}/note-2.md", f"{GROUP}/note-4.md"])
    store.append_log("Purged", "two lines")


def _scrub_then_rewrite(store: WikiStore) -> None:
    store.scrub_log([f"{GROUP}/note-2.md", f"{GROUP}/note-6.md"])
    path = store.root / "log.md"
    write_atomic(path, path.read_text(encoding="utf-8") + "* **Rewritten**: whole\n")


def _scrub_short(store: WikiStore) -> None:
    store.append_log("Tiny", "n.md")  # a line too short to hold the marker: the file is written whole
    store.scrub_log(["n.md", f"{GROUP}/note-1.md"])


# the scenarios of a log with linked lines (`setup_linked`): the purge of lines of log.md
SCRUBS: dict[str, Callable[[WikiStore], None]] = {
    "scrub": _scrub,
    "scrubdel": _scrub_and_delete,
    "scrubappend": _scrub_then_append,
    "scrubrewrite": _scrub_then_rewrite,
    "scrubshort": _scrub_short,
}

SCENARIOS: dict[str, Callable[[WikiStore], None]] = {
    "new0": lambda s: _new(s, 0),
    "new2": lambda s: _new(s, 2),
    "new5": lambda s: _new(s, 5),
    "newd0": lambda s: _new(s, 0, True),
    "newd2": lambda s: _new(s, 2, True),
    "merge": _merge,
    "split": _split,
    "tidy": _tidy,
    "delete": _delete,
    "append": _append,
}


def setup_areas(root: Path) -> None:
    """The bundle before a move of whole folders: two areas that share the name of a subfolder, a wrapper made by a batch, links between
    the notes of all of them, archived copies, a file that is not a note, the mark of a folder made by filing, and a proposed area."""
    store = WikiStore(root, actor="test")
    store.init()
    with store.lock():
        for rel, titles in AREAS.items():
            above, _, name = rel.rpartition("/")
            parent = store.load().find(above) if above else store.load()
            assert parent is not None
            folder, _ = store.create_folder(parent, name, f"About {name}.")
            for title in titles:
                raw = store.save_raw(f"Text of {title}.", title=title, resource=None)
                store.write_note(folder, title=title, summary=f"{title}.", body="# Overview\n\nFacts.", tags=[], source={"resource": raw})
                store.append_log("Created", title)
        notes = {n.title: n for n in store.load().all_notes()}
        for one, other in LINKS:
            store.link(notes[one], notes[other])
        for title in ("One", "Eight"):
            store.archive_note(notes[title])
    (root / "a/deep/photo.bin").write_bytes(b"\x00not a note")
    (root / "a/.filed").write_text("", encoding="utf-8")
    write_proposals(root, [Proposal("Fresh", "A new area.", [str(notes["One"].id), str(notes["Six"].id)], id="p1")])


AREAS = {
    "a": ["One", "Two"],
    "a/deep": ["Three", "Four"],
    "b": ["Five"],
    "b/deep": ["Six"],
    "w": [],
    "w/in": ["Seven"],
    "w/in/x": ["Eight", "Nine"],
    "w/in/y": ["Ten", "Eleven"],
    "w/in/y/solo": ["Twelve"],
}
LINKS = [("One", "Three"), ("One", "Five"), ("Three", "Six"), ("Seven", "One"), ("Eight", "Two"), ("Nine", "Ten"), ("Eleven", "Twelve")]


def open_wiki(root: Path) -> Wiki:
    from tests.wiki.fakes import ContentLLM, FakeClassifier  # only the moves need it: the other scenarios start faster without

    llm = ContentLLM(UsageTracker())
    return Wiki(WikiConfig(bundle=root, mode="crow", concurrency=1), llm=llm, classifier=FakeClassifier(llm.usage))


def _tidied(wiki: Wiki, *rels: str) -> None:
    found = [wiki.store.load().find(rel) for rel in rels]
    wiki._tidy([f for f in found if f is not None])


# the moves of whole folders, as the wiki makes them: each opens its own sections (`setup_areas`)
MOVES: dict[str, Callable[[Wiki], object]] = {
    "rename": lambda w: w.rename_root("/a", "money"),
    "mergeroots": lambda w: w.merge_roots("/b", "/a"),
    "confirm": lambda w: w.confirm_proposal("p1"),
    "lift": lambda w: _tidied(w, "w", "w/in", "w/in/x", "w/in/y", "w/in/y/solo"),
    "lift1": lambda w: _tidied(w, "w/in/y/solo"),  # the first step of "lift"
}


def main(argv: list[str]) -> int:
    root, scenario, crash_at = Path(argv[1]), argv[2], int(argv[3])
    count = 0
    if os.environ.get("LLMW2_TXN_FORMAT"):  # "segment": the preallocated log (the default on POSIX); "line": the other one
        txn.PREALLOCATED = os.environ["LLMW2_TXN_FORMAT"] == "segment"

    def wrap(name: str) -> None:
        real = getattr(os, name)

        def counted(*args: object, **kwargs: object) -> object:
            nonlocal count
            count += 1
            if count == crash_at:
                os._exit(3)
            return real(*args, **kwargs)

        setattr(os, name, counted)

    wiki = open_wiki(root) if scenario in MOVES else None
    for name in CALLS:
        if hasattr(os, name):
            wrap(name)
    if crash_at < 0:
        left = iter(range(-crash_at - 1, -1, -1))
        commit = txn.Txn.commit
        txn.Txn.commit = lambda self: commit(self) if next(left) else os._exit(3)  # type: ignore[method-assign]
    if wiki is not None:
        MOVES[scenario](wiki)
    elif scenario == "recover":
        WikiStore(root, actor="test").recover()
    else:
        store = WikiStore(root, actor="test")
        with store.lock(id="the-id"):
            {**SCENARIOS, **SCRUBS}[scenario](store)
    print(count)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
