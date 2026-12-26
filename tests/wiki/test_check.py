# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from llmw2.bundle import check as module
from llmw2.bundle import document
from llmw2.bundle.check import check
from llmw2.bundle.store import WikiStore
from llmw2.bundle.tree import Folder, Note
from tests.wiki.problems import errors

SOURCE = {"resource": "/raw/source.md", "title": "Source"}


@pytest.fixture
def store(bundle: Path) -> WikiStore:
    wiki = WikiStore(bundle, actor="llmw2/test")
    wiki.init()
    return wiki


def _problems(bundle: Path) -> list[str]:
    return [str(p) for p in errors(check(bundle))]


def _put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _note(store: WikiStore, folder: Folder, title: str, body: str = "# Overview\n\nText.") -> Note:
    return store.write_note(folder, title=title, summary=f"About {title}.", body=body, tags=[], source=SOURCE)


def test_a_wiki_built_by_the_store_has_no_problems(store: WikiStore, bundle: Path) -> None:
    root = store.load()
    finance, _ = store.create_folder(root, "finance", "Money.")
    pricing, _ = store.create_folder(finance, "pricing", "Prices.")
    raw = store.save_raw("Original text.", title="Q3 Report", resource="https://example.com/q3")
    overview = _note(store, root, "Overview", body=f"# Overview\n\nFrom [the report]({raw}).")
    tiers = _note(store, pricing, "Tiers")
    store.link(overview, tiers)
    store.update_note(tiers, title="Tiers", summary="Updated.", body="New body.", tags=["x"], source={"resource": raw})
    store.append_log("Created", f"from {raw}", tiers.rel, tiers.title)
    assert _problems(bundle) == []


def test_missing_type_is_reported(store: WikiStore, bundle: Path) -> None:
    note = _note(store, store.load(), "Revenue")
    _put(note.path, "---\ntitle: Revenue\n---\n\nBody.\n")
    assert _problems(bundle) == ["revenue.md: Missing required frontmatter keys: type"]


def test_unterminated_frontmatter_is_reported(store: WikiStore, bundle: Path) -> None:
    note = _note(store, store.load(), "Revenue")
    _put(note.path, "---\ntype: Note\n\nBody.\n")
    assert _problems(bundle) == ["revenue.md: Unterminated YAML frontmatter block"]


def test_a_sub_index_with_frontmatter_is_reported(store: WikiStore, bundle: Path) -> None:
    store.create_folder(store.load(), "finance", "Money.")
    _put(bundle / "finance/index.md", '---\nokf_version: "0.2"\n---\n\n# Notes\n')
    assert _problems(bundle) == ["finance/index.md: only the root index.md may carry frontmatter"]


def test_an_index_listing_a_missing_file_is_reported(store: WikiStore, bundle: Path) -> None:
    _note(store, store.load(), "Revenue").path.unlink()
    assert _problems(bundle) == ["index.md: lists missing revenue.md"]


def test_a_note_missing_from_its_index_is_reported(store: WikiStore, bundle: Path) -> None:
    store.create_folder(store.load(), "finance", "Money.")
    _put(bundle / "finance/orphan.md", "---\ntype: Note\n---\n\nBody.\n")
    assert _problems(bundle) == ["finance/index.md: does not list orphan.md"]


def test_an_unlisted_subfolder_is_reported(store: WikiStore, bundle: Path) -> None:
    _put(bundle / "finance/index.md", "# Notes\n")
    assert _problems(bundle) == ["index.md: does not list finance"]


def test_a_subfolder_entry_without_description_is_reported(store: WikiStore, bundle: Path) -> None:
    store.create_folder(store.load(), "finance", "")
    assert _problems(bundle) == ["index.md: subfolder finance/index.md has no description"]


def test_a_folder_without_index_is_reported(store: WikiStore, bundle: Path) -> None:
    store.create_folder(store.load(), "finance", "Money.")
    (bundle / "finance/index.md").unlink()
    assert _problems(bundle) == ["index.md: lists missing finance/index.md", "finance: folder has no index.md"]


def test_a_broken_relative_link_in_a_note_is_reported(store: WikiStore, bundle: Path) -> None:
    root = store.load()
    finance, _ = store.create_folder(root, "finance", "Money.")
    _note(store, root, "Target")
    body = "See [ok](../target.md), [anchored](../target.md#top), [absolute](/target.md) and [gone](../gone.md)."
    revenue = _note(store, finance, "Revenue")  # a note written with a link to nowhere has it turned into text: write the link after
    _put(revenue.path, f"---\ntype: Note\ntitle: Revenue\n---\n\n{body}\n")
    assert _problems(bundle) == ["finance/revenue.md: broken link to ../gone.md"]


def test_links_with_a_scheme_are_ignored(store: WikiStore, bundle: Path) -> None:
    _note(store, store.load(), "Revenue", body="See [the docs](https://example.com/docs/page.md).")
    assert _problems(bundle) == []


def test_a_log_heading_that_is_not_an_iso_date_is_reported(store: WikiStore, bundle: Path) -> None:
    _put(bundle / "log.md", "# Wiki log\n\n## Yesterday\n\n* **Created**: x\n")
    assert _problems(bundle) == ["log.md: log heading is not ## YYYY-MM-DD: '## Yesterday'"]


def test_log_days_out_of_order_are_reported(store: WikiStore, bundle: Path) -> None:
    _put(bundle / "log.md", "# Wiki log\n\n## 2026-01-01\n\n* **Created**: x\n\n## 2026-02-01\n\n* **Created**: y\n")
    assert _problems(bundle) == ["log.md: log days are not newest first"]


def _first_raw(bundle: Path) -> str:
    return "/raw/" + sorted(p.name for p in (bundle / "raw").glob("*.md"))[0]


def test_raw_is_not_required_in_the_root_index(store: WikiStore, bundle: Path) -> None:
    store.save_raw("Original text.", title="Q3 Report", resource=None)
    store.write_note(store.load(), title="Q3", summary="Numbers.", body="# Q3\n\nFacts.", tags=[], source={"resource": _first_raw(bundle)})
    assert "raw" not in (bundle / "index.md").read_text()
    assert not (bundle / "raw/index.md").exists()
    assert _problems(bundle) == []


def test_an_index_with_malformed_frontmatter_is_reported_not_raised(store: WikiStore, bundle: Path) -> None:
    store.create_folder(store.load(), "finance", "Money.")
    _put(bundle / "finance/index.md", "---\ntitle: unterminated\n")
    assert any(p.startswith("finance/index.md: ") for p in _problems(bundle))


def test_links_inside_raw_copies_are_not_checked(store: WikiStore, bundle: Path) -> None:
    store.save_raw("Read the [intro](docs/intro.md) first.", title="README", resource="https://example.com/readme")
    source = {"resource": _first_raw(bundle)}
    store.write_note(store.load(), title="Readme", summary="A readme.", body="# Readme\n\nFacts.", tags=[], source=source)
    assert _problems(bundle) == []


def test_an_index_entry_with_a_dot_slash_link_counts_as_listed(store: WikiStore, bundle: Path) -> None:
    _note(store, store.load(), "Revenue")
    _put(bundle / "index.md", '---\nokf_version: "0.2"\n---\n\n# Notes\n\n* [Revenue](./revenue.md) - About Revenue.\n')
    assert _problems(bundle) == []


@pytest.mark.parametrize("gone", ["raw copy", "note", "folder"])
def test_a_file_that_another_session_takes_away_while_it_is_checked_is_no_problem(
    store: WikiStore, bundle: Path, monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    # ARRANGE: a wiki with no problem, and a purge, a move or a merge that lands between the listing and the reading
    finance, _ = store.create_folder(store.load(), "finance", "Money.")
    old, _ = store.create_folder(store.load(), "old", "Emptied meanwhile.")
    raw = store.save_raw("Original text.", title="Q3 Report", resource=None)
    note = store.write_note(finance, title="Q3", summary="About Q3.", body="Text.", tags=[], source={"resource": raw})
    assert _problems(bundle) == []
    real = module._listed

    def listed(root: Path) -> list[Path]:
        found = real(root)
        monkeypatch.undo()
        if gone == "raw copy":  # forgotten, its note with it
            store.delete_note(note.rel)
        elif gone == "note":
            store.move_note(note.rel, "old")
        else:
            store.delete_folder("old")
        return found

    monkeypatch.setattr(module, "_listed", listed)

    # ACT and ASSERT
    assert _problems(bundle) == []
    assert not (old.path if gone == "folder" else note.path).exists()


@pytest.mark.parametrize("time", [1, 2], ids=["while its files are listed", "while the folders are listed"])
def test_a_folder_that_another_session_takes_away_while_it_is_listed_is_no_problem(
    store: WikiStore, bundle: Path, monkeypatch: pytest.MonkeyPatch, time: int
) -> None:
    # ARRANGE
    old, _ = store.create_folder(store.load(), "old", "Emptied meanwhile.")
    assert _problems(bundle) == []
    real, asked = os.scandir, []

    def scandir(path: Any = ".") -> Any:
        if Path(path).name == "old":
            asked.append(path)
            if len(asked) == time:
                monkeypatch.undo()
                store.delete_folder("old")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)

    # ACT and ASSERT
    assert _problems(bundle) == [] and len(asked) == time and not old.path.exists()


def test_an_index_and_a_log_that_another_process_is_replacing_are_read_a_moment_later(
    store: WikiStore, bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ARRANGE: Windows refuses to open a file that is being replaced
    _note(store, store.load(), "Revenue")
    real, refused = document.open_note, []

    def open_note(path: Path) -> Any:
        if path.name in ("index.md", "log.md") and path not in refused:
            refused.append(path)
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(document, "open_note", open_note)

    # ACT and ASSERT
    assert _problems(bundle) == [] and {path.name for path in refused} == {"index.md", "log.md"}


def test_a_raw_copy_that_goes_with_the_archived_version_citing_it_is_no_problem(
    store: WikiStore, bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ARRANGE: a copy that only an archived version cites, and a purge of both while the archive is read
    raw = store.save_raw("Original text.", title="Q3 Report", resource=None)
    _put(bundle / ".archive" / "q3--1.md", f"---\ntype: Note\ntitle: Q3\nsources:\n- resource: {raw}\n---\n\nText.\n")
    assert _problems(bundle) == []
    real = module._listed

    def listed(root: Path) -> list[Path]:
        found = real(root)
        for path in [*found, bundle / raw.lstrip("/")] if root.name == ".archive" else []:
            path.unlink()
        return found

    monkeypatch.setattr(module, "_listed", listed)

    # ACT and ASSERT
    assert _problems(bundle) == [] and not (bundle / raw.lstrip("/")).exists()
