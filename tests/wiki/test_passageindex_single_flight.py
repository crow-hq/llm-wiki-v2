# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Searches of one process that find the passages' index behind the raw folder: one brings it up to date and the others wait for it,
instead of each splitting the same copies and listing the same folder."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from llmw2 import passageindex
from llmw2.bundle.store import WikiStore
from llmw2.passageindex import OK, Making, PassageIndex


def make_store(tmp_path: Path) -> tuple[WikiStore, list[str]]:
    store = WikiStore(tmp_path / "wiki", actor="test")
    store.init()
    return store, [store.save_raw(f"The zebra team reviewed item {i} in Lisbon.", title=f"Copy {i}", resource=None) for i in range(4)]


def while_one_builds(
    monkeypatch: pytest.MonkeyPatch, index: PassageIndex, store: WikiStore, during: Callable[[], None] = lambda: None
) -> tuple[list[str], list[object], list[BaseException]]:
    """Eight syncs, the first held in its first split while the seven others arrive: what was split, listed and raised."""
    split, listed, errors = [], [], []
    building, release, again = threading.Event(), threading.Event(), threading.Event()
    real_split, real_listing = passageindex._split, passageindex._listing

    def held(s: WikiStore, raw: str) -> Any:
        split.append(raw)
        if len(split) == 1:
            building.set()
            release.wait(10)
        else:
            again.set()
        return real_split(s, raw)

    monkeypatch.setattr(passageindex, "_split", held)
    monkeypatch.setattr(passageindex, "_listing", lambda folder: listed.append(folder) or real_listing(folder))

    def run() -> None:
        try:
            index.sync(store)
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=run) for _ in range(8)]
    threads[0].start()
    assert building.wait(10)
    for t in threads[1:]:
        t.start()
    again.wait(0.5)  # without one builder the others split here
    during()
    release.set()
    for t in threads:
        t.join(10)
    return split, listed, errors


def test_the_others_wait_and_nothing_is_split_or_listed_again_for_each(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, raws = make_store(tmp_path)
    index = PassageIndex(store.root)

    split, listed, errors = while_one_builds(monkeypatch, index, store)

    assert not errors and sorted(split) == sorted(raws)
    assert len(listed) <= 2  # the raw folder was just written, so one more pass after the build; not one for each that waited
    assert index.states(raws) == {raw: OK for raw in raws}


def test_a_search_whose_time_is_over_does_not_wait_for_the_builder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, raws = make_store(tmp_path)
    index = PassageIndex(store.root)

    def late() -> None:
        with pytest.raises(Making):
            index.sync(store, until=time.monotonic() - 1)
        assert index.states(raws) == {}  # nor do readers: the lock is not held while copies are split

    assert not while_one_builds(monkeypatch, index, store, late)[2]


def test_a_waiter_takes_over_from_a_builder_that_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, raws = make_store(tmp_path)
    index = PassageIndex(store.root)
    real_add = index._add
    failed = []

    def add(*args: Any) -> bool:
        done = real_add(*args)
        if not failed:
            failed.append(True)
            raise OSError("disk full")
        return done

    monkeypatch.setattr(index, "_add", add)

    errors = while_one_builds(monkeypatch, index, store)[2]

    assert [str(e) for e in errors] == ["disk full"]
    assert index.states(raws) == {raw: OK for raw in raws}
