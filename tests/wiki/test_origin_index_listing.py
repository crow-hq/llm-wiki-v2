# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The index of the raw copies and of the notes that cite them follows the folders as they change under it: a folder removed takes its
notes out, a file that vanishes while it is listed is left out, one that cannot be read is forgotten."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from llmw2.bundle import origin_index as OI
from llmw2.bundle.document import OKFDocument


def _note(path: Path, *raws: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fm = {"type": "Note", "title": path.stem, "sources": [{"id": f"s{n}", "resource": r} for n, r in enumerate(raws, 1)]}
    path.write_text(OKFDocument(fm, "Body.\n").serialize(), encoding="utf-8")


def test_a_folder_that_is_removed_takes_its_notes_out_of_the_citations(tmp_path: Path) -> None:
    _note(tmp_path / "top.md", "/raw/a.md")
    _note(tmp_path / "sub" / "one.md", "/raw/a.md")
    _note(tmp_path / "sub" / "deeper" / "two.md", "/raw/a.md", "/raw/b.md")
    index = OI.OriginIndex(tmp_path)
    assert sorted(index.citing(["/raw/a.md"])) == ["sub/deeper/two.md", "sub/one.md", "top.md"]

    shutil.rmtree(tmp_path / "sub")

    assert sorted(index.citing(["/raw/a.md"])) == ["top.md"]
    assert index.citing(["/raw/b.md"]) == {}


def test_a_note_that_is_deleted_from_a_folder_that_stays_goes_from_the_citations(tmp_path: Path) -> None:
    _note(tmp_path / "keep.md", "/raw/a.md")
    _note(tmp_path / "gone.md", "/raw/a.md")
    index = OI.OriginIndex(tmp_path)
    assert sorted(index.citing(["/raw/a.md"])) == ["gone.md", "keep.md"]

    (tmp_path / "gone.md").unlink()
    os.utime(tmp_path, ns=(1, 2 * 10**18))  # the folder's time moves on even on a coarse clock

    assert list(index.citing(["/raw/a.md"])) == ["keep.md"]


def test_the_notes_citing_several_raw_copies_give_the_highest_position_asked(tmp_path: Path) -> None:
    _note(tmp_path / "n.md", "/raw/a.md", "/raw/c.md")
    index = OI.OriginIndex(tmp_path)

    assert index.citing(["/raw/a.md", "/raw/b.md", "/raw/c.md"]) == {"n.md": 2}
    assert index.citing([]) == {}


def test_a_wiki_with_no_raw_folder_and_no_notes_cites_nothing(tmp_path: Path) -> None:
    index = OI.OriginIndex(tmp_path / "nowhere")

    assert index.citing(["/raw/a.md"]) == {} and index.hashes() == set() and index.keys("x") == set()


class _Entry:
    """A directory entry whose file is gone or unreadable by the time it is looked at."""

    def __init__(self, error: type[OSError] | None = None, path: str = "") -> None:
        self.error, self.path = error, path

    def stat(self) -> Any:
        if self.error is not None:
            raise self.error("gone")
        return os.stat(self.path)


def test_a_file_that_vanished_since_the_listing_is_left_out_of_what_is_kept() -> None:
    state: dict[str, Any] = {"old.md": (b"sig", "parsed")}

    OI._update(state, "old.md", _Entry(FileNotFoundError), lambda name, entry: "parsed again")

    assert state == {}


def test_a_file_that_cannot_be_parsed_because_it_is_unreadable_is_forgotten(tmp_path: Path) -> None:
    file = tmp_path / "a.md"
    file.write_text("x", encoding="utf-8")
    state: dict[str, Any] = {"a.md": (b"older signature", "parsed")}

    def unreadable(name: str, entry: Any) -> Any:
        raise PermissionError("no")

    OI._update(state, "a.md", _Entry(path=str(file)), unreadable)

    assert state == {}


def test_a_file_that_is_as_it_was_is_not_parsed_again(tmp_path: Path) -> None:
    file = tmp_path / "a.md"
    file.write_text("x", encoding="utf-8")
    old = 10**9
    os.utime(file, ns=(old, old))  # old enough to be trusted by its time and size
    state: dict[str, Any] = {}
    parsed: list[str] = []

    for _ in range(2):
        OI._update(state, "a.md", _Entry(path=str(file)), lambda name, entry: parsed.append(name) or "copy")

    assert parsed == ["a.md"] and state["a.md"][1] == "copy"


def test_a_note_that_vanished_or_cannot_be_read_is_forgotten_by_the_notes_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "n.md"
    _note(file, "/raw/a.md")
    notes: dict[str, bytes] = {"n.md": b"older"}

    OI._update_note(notes, "n.md", _Entry(FileNotFoundError))  # type: ignore[arg-type]
    assert notes == {}

    notes = {"n.md": b"older"}

    def unreadable(rel: str, entry: Any) -> list[str]:
        raise PermissionError("no")

    monkeypatch.setattr(OI, "_parse_note", unreadable)
    OI._update_note(notes, "n.md", _Entry(path=str(file)))  # type: ignore[arg-type]
    assert notes == {}


def test_a_note_that_is_as_it_was_is_not_parsed_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "n.md"
    _note(file, "/raw/a.md")
    old = 10**9
    os.utime(file, ns=(old, old))
    notes: dict[str, bytes] = {}
    parsed: list[str] = []
    real = OI._parse_note
    monkeypatch.setattr(OI, "_parse_note", lambda rel, entry: parsed.append(rel) or real(rel, entry))

    for _ in range(2):
        OI._update_note(notes, "n.md", _Entry(path=str(file)))  # type: ignore[arg-type]

    assert parsed == ["n.md"] and notes["n.md"].endswith(b"\0/raw/a.md")


def test_a_note_with_a_broken_frontmatter_cites_nothing(tmp_path: Path) -> None:
    (tmp_path / "broken.md").write_text("---\n: : not yaml [\n---\nbody\n", encoding="utf-8")
    index = OI.OriginIndex(tmp_path)

    assert index.citing(["/raw/a.md"]) == {}


def test_a_folder_that_cannot_be_listed_or_a_time_that_cannot_be_read_is_nothing(tmp_path: Path) -> None:
    assert OI._scan(tmp_path / "missing") == [] and OI._mtime(tmp_path / "missing") == -1


def test_a_signature_kept_is_the_files_now_but_one_kept_for_a_file_too_young_never_is(tmp_path: Path) -> None:
    file = tmp_path / "a.md"
    file.write_text("x", encoding="utf-8")
    sig = OI._signature(file.stat())

    assert OI._same(sig, sig) is True
    assert OI._same(OI._YOUNG, OI._YOUNG) is False
