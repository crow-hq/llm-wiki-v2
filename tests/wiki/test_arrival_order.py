# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A wiki made again from its own raw copies (`rebuild(raw_items())`, a purge) files the texts in the order they had arrived in,
which the lines of log.md keep within one second too; a text that arrived later keeps having the last word."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from pathlib import Path
from typing import Any

import pytest

from llmw2 import Item, Origin
from llmw2.bundle.store import WikiStore
from llmw2.bundle.tree import Folder, slugify
from llmw2.memory import ClientFiling
from tests.wiki.test_ask_outside_lock import Client, client_wiki

# in the order they arrive, which is the reverse of the order of their titles
ARRIVED = ["Zulu door code", "Yankee door code", "Xray door code", "Whisky door code", "Victor door code"]


def filing_order(wiki: ClientFiling) -> list[str]:
    """The titles of the documents filed from now on, in the order they are filed."""
    order: list[str] = []
    file = wiki._file

    def filed(prepared: Any, *args: Any, **kwargs: Any) -> Any:
        order.append(prepared.source.title)
        return file(prepared, *args, **kwargs)

    wiki._file = filed  # type: ignore[method-assign]
    return order


@pytest.fixture
def wiki(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ClientFiling:
    """One note made of five texts, their raw copies all of the same second."""

    def same_second(store: WikiStore, title: str, arrived: str | None = None) -> str:
        return store.unique_slug(Folder(store.root / "raw", "raw"), f"20260101-000000-{slugify(title, max_len=40)}")

    monkeypatch.setattr(WikiStore, "raw_slug", same_second)
    wiki = client_wiki(tmp_path, Client())
    wiki.init()
    wiki.create_folder("/", "alpha", "Notes of alpha.")
    wiki.remember(f"{ARRIVED[0]}: 1111.", title=ARRIVED[0]).wait(30)
    wiki.remember(f"{ARRIVED[1]}: 2222.", title=ARRIVED[1], key="second").wait(30)
    wiki.remember(f"{ARRIVED[2]}: 3333.", title=ARRIVED[2], external=True).wait(30)
    wiki.ingest_file(f"{ARRIVED[3]}: 4444.".encode(), f"{ARRIVED[3]}.md", origin=Origin("local", "docs", "w.md"))
    wiki.ingest(f"{ARRIVED[4]}: 5555.", title=ARRIVED[4])
    return wiki


def test_a_rebuild_from_the_raw_copies_files_them_as_they_had_arrived_every_time(wiki: ClientFiling) -> None:
    for again in range(2):
        items = wiki.raw_items()
        assert [item.filename.removesuffix(".md") for item in items] == ARRIVED, again
        order = filing_order(wiki)
        assert len(wiki.rebuild(items).results) == len(ARRIVED)
        assert order == ARRIVED, again


def test_a_purge_files_the_other_texts_of_the_note_as_they_had_arrived(wiki: ClientFiling) -> None:
    key = next(k for k in wiki.store.origin_keys("") if k.endswith(":second"))
    order = filing_order(wiki)

    assert wiki.purge(key) is not None

    others = [t for t in ARRIVED if t != ARRIVED[1] and t != ARRIVED[2]]  # the external one has a note of its own
    assert order == others


def test_an_original_is_in_the_place_of_its_last_copy(wiki: ClientFiling) -> None:
    wiki.ingest_file(f"{ARRIVED[3]}: 6666.".encode(), f"{ARRIVED[3]}.md", origin=Origin("local", "docs", "w.md"))

    assert [item.filename.removesuffix(".md") for item in wiki.raw_items()] == [*ARRIVED[:3], ARRIVED[4], ARRIVED[3]]


def test_documents_that_are_not_raw_copies_are_filed_in_the_order_of_a_batch(wiki: ClientFiling) -> None:
    order = filing_order(wiki)

    wiki.rebuild([Item(f"{title}.md", text=f"{title}: 7777.") for title in ARRIVED])

    assert order == sorted(ARRIVED)
