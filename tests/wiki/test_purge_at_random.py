# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Stories at random with purges that cannot delete their files yet: what follows (files renamed, edited and removed, syncs, texts given
again with an origin or without, memories, the wiki closed and opened) ends as if each purge had been done at once."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import random
from pathlib import Path
from typing import Any

import pytest

from llmw2 import FilerError, NoteChanged, Origin, sync
from llmw2 import filer as F
from llmw2.sources.local import LocalFolderSource
from tests.wiki.test_remember import make, raws


class World:
    """A wiki and a folder synced into it; in one that `waits` a program holds the files of the notes, so that no purge ends, until
    `free`."""

    def __init__(self, base: Path, waits: bool) -> None:
        self.root, self.docs, self.waits, self.held = base / "wiki", base / "docs", waits, False
        self.docs.mkdir(parents=True)
        self.refused: list[tuple[str, str] | None] = []  # (origin id or "", text), None for a sync: to be given again, in their order
        self.forgotten: set[str] = set()  # when the raw copies of what was purged were made: a name may be taken again
        self.open()

    def open(self) -> None:
        self.w, _ = make(self.root)
        real = self.w.store.purge_notes

        def purge_notes(*a: Any, **k: Any) -> Any:
            if self.held:
                raise PermissionError(13, "another program holds it", "note.md")
            return real(*a, **k)

        self.w.store.purge_notes = purge_notes  # type: ignore[method-assign]

    def key(self, name: str) -> str:
        return name.replace("DOCS", str(self.docs.resolve()))

    def keys(self) -> set[str]:
        return {k.replace(str(self.docs.resolve()), "DOCS") for k in self.w._purge_keys()}

    def purge(self, name: str) -> None:
        self.held = self.waits
        self.forgotten |= {self.w.store.read_raw(raw)[0]["generated"]["at"] for raw in self.w._raws_of(self.key(name))}
        self.w.purge(self.key(name))
        self.refused = [r for r in self.refused if r is None or name != (f"src:acct:{r[0]}" if r[0] else F.sha_key(r[1]))]

    def ingest(self, origin: str, text: str) -> None:
        try:
            self.w.ingest(text, origin=Origin("src", "acct", origin) if origin else None)
        except NoteChanged:
            assert self.held
            self.refused.append((origin, text))

    def sync(self) -> None:
        if sync(self.w, LocalFolderSource(self.docs)).stopped is not None:
            assert self.held
            self.refused.append(None)

    def settle(self) -> None:
        with contextlib.suppress(FilerError):  # what waits for a purge
            self.w.drain(30)

    def free(self) -> None:
        """The program lets the files go: the purges end, what was refused is given again, and the folder is synced."""
        self.held = False
        for _ in range(2):  # closed, it completes them
            self.settle()
            self.w.close()
            self.open()
        assert not self.w._journal().forgets()
        again, self.refused = self.refused, []
        for given in [*again, None]:
            self.ingest(*given) if given is not None else self.sync()

    def holds(self) -> dict[str, str]:
        texts = {name: self.w.origin(self.key(name)) for name in self.keys()}
        return {name: self.w.store.read_raw(r.raw)[1].strip() if r is not None else "" for name, r in texts.items()}


@pytest.mark.parametrize("seed", range(16))
def test_what_follows_a_purge_that_waits_ends_as_after_one_done_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(F, "RETRY_LAST", 0.1)
    rnd, story = random.Random(seed), []
    worlds = [World(tmp_path / "waits", True), World(tmp_path / "done", False)]
    slow, done = worlds
    texts: list[str] = []
    dormant: set[str] = set()  # files purged and not touched since: a sync that has to start again takes them again

    def new() -> str:
        if texts and rnd.random() < 0.4:
            return rnd.choice(texts)  # one given before, in another way
        texts.append(f"topic: birds-{rnd.randrange(3)}\nfact number {len(texts):03}.")
        return texts[-1]

    ops = "write rename rename rename remove sync sync sync ingest origin origin remember purge purge reopen free"
    for n, op in enumerate(["write", "write", "write", "ingest", "sync", "purge", *rnd.choices(ops.split(), k=18)]):
        files = sorted(p.name for p in done.docs.iterdir())
        if op == "write":
            name, text = rnd.choice([*files, f"{n}.md"]), new()
            for x in worlds:
                (x.docs / name).write_text(text, encoding="utf-8")
            dormant.discard(name)
        elif op in ("rename", "remove") and len(files) > 1:
            name = rnd.choice(files)
            for x in worlds:
                (x.docs / name).rename(x.docs / f"{n}.md") if op == "rename" else (x.docs / name).unlink()
            dormant.discard(name)
        elif op == "sync" and files:
            for x in worlds:
                x.sync()
        elif op in ("ingest", "origin"):
            name, text = (f"doc{rnd.randrange(3)}" if op == "origin" else ""), new()
            for x in worlds:
                x.ingest(name, text)
        elif op == "remember":
            name, text = rnd.choice(["", "k:0", "k:1"]), new()
            for x in worlds:
                x.w.remember(text, key=name or None)
                x.settle()
        elif op == "purge" and (both := sorted(slow.keys() & done.keys())):
            name = rnd.choice(both)
            for x in worlds:
                x.purge(name)
            if name.startswith("local:"):
                dormant.add(name.rpartition(":")[2])
        elif op == "reopen":
            for x in worlds:
                x.settle()
                x.w.close()
                x.open()
        elif op == "free":
            for x in worlds:
                x.free()
        else:
            continue
        story.append((op, locals().get("name"), locals().get("text")))
    if not any(done.docs.iterdir()):
        for x in worlds:
            (x.docs / "last.md").write_text("topic: birds-0\nthe last.", encoding="utf-8")
    for x in worlds:
        x.free()
        assert x.w.check() == [], story
        assert not x.forgotten & {x.w.store.read_raw(f"/raw/{p.name}")[0]["generated"]["at"] for p in raws(x.root)}, story
    left, right = ({k: v for k, v in x.holds().items() if k not in {f"local:DOCS:{name}" for name in dormant}} for x in worlds)
    assert left == right, story
    for x in worlds:
        x.w.close()
