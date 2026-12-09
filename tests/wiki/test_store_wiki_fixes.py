# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Regression tests for `WikiStore` and `Wiki`: `_parsed` eviction vs concurrent `load()`,
`_scrub_log_whole` respecting `spare` (`kept_paths`), `_raw_item` preserving `event_at`/`event_day`, and
`move_notes` rejecting duplicate source paths."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.bundle.origin import Origin
from llmw2.bundle.store import RACY_NS, WikiStore
from llmw2.errors import InputError
from llmw2.wiki import _raw_item
from tests.wiki.fakes import FakeClassifier, FakeLLM


def _age(root: Path) -> None:
    old = time.time_ns() - 5 * RACY_NS
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            os.utime(Path(dirpath) / fn, ns=(old, old))


def test_unlocked_load_does_not_restore_parsed_entry_evicted_by_concurrent_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = WikiStore(tmp_path, actor="test")
    store.init()
    root = store.load()
    keep = store.write_note(root, title="Keep", summary="k", body="keep body", tags=[], source={"resource": "r1"})
    victim = store.write_note(root, title="Victim", summary="v", body="secret victim body", tags=[], source={"resource": "r2"})
    _age(tmp_path)
    store.load()  # populate _parsed
    assert str(victim.path) in store._parsed

    entered = threading.Event()
    proceed = threading.Event()
    real_load_folder = store._load_folder

    def slow_load_folder(*args: object, **kwargs: object) -> object:
        res = real_load_folder(*args, **kwargs)  # type: ignore[arg-type]
        if args[1] == "":  # root folder finished reading BEFORE _delete ran
            entered.set()
            assert proceed.wait(10)
        return res

    monkeypatch.setattr(store, "_load_folder", slow_load_folder)
    t = threading.Thread(target=store.load)
    t.start()
    assert entered.wait(10)
    # Delete victim while the concurrent unlocked load is about to install its stale `seen` dict
    store._delete(None, [victim], [], kept=[keep])
    assert str(victim.path) not in store._parsed
    proceed.set()
    t.join(timeout=10)
    # The stale `seen` from before `_delete` must NOT restore victim in `_parsed`
    assert str(victim.path) not in store._parsed


def test_scrub_log_whole_spares_surviving_note_with_same_title(tmp_path: Path) -> None:
    store = WikiStore(tmp_path, actor="test")
    store.init()
    log_path = tmp_path / "log.md"
    # First line is intentionally shorter than PURGED marker to trigger `_scrub_log_whole`,
    # second line is a surviving note sharing the same title `[Shared](`!
    log_path.write_text(
        "# Log\n\n## 2026-01-01\n\n"
        "* **Created**: [X](z)\n"
        "* **Created**: [X](b.md) — surviving note with same title\n",
        encoding="utf-8",
    )
    changed = store.scrub_log(["[X](z)", "[X]("], spare={"b.md"})
    assert changed == 1
    assert store.log_rewrites == 1
    after = log_path.read_text(encoding="utf-8")
    assert "[X](z)" not in after
    assert "[X](b.md)" in after


def test_raw_item_and_raw_items_preserve_event_at_and_event_day(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm, classifier=classifier)
    wiki.init()
    at = datetime(2025, 3, 14, 9, 30, 0, tzinfo=UTC)
    origin = Origin("local", "", "dated-doc.md")
    raw = wiki.store.save_raw(
        "Dated event body.",
        title="Dated Event",
        resource="dated-doc.md",
        origin=origin,
        event_at=at.isoformat(),
        event_day="2025-03-14",
    )
    fm, text = wiki.store.read_raw(raw)
    item = _raw_item(fm, text)
    assert item.event_at == at.isoformat()
    assert item.event_day == "2025-03-14"

    # Also verify raw_items() + _source_of() carry event_at/event_day through to Source
    [rebuilt_item] = wiki.raw_items()
    assert rebuilt_item.event_at == at.isoformat()
    assert rebuilt_item.event_day == "2025-03-14"
    src = wiki._source_of(rebuilt_item)(wiki.librarian().ctx)
    assert src.event_at == at.isoformat()
    assert src.event_day == "2025-03-14"
    wiki.close()


def test_move_notes_rejects_duplicate_source_paths_before_writing(tmp_path: Path) -> None:
    store = WikiStore(tmp_path, actor="test")
    store.init()
    root = store.load()
    src_folder, _ = store.create_folder(root, "src", "Source folder")
    dst1, _ = store.create_folder(root, "dst1", "Dest 1")
    dst2, _ = store.create_folder(root, "dst2", "Dest 2")
    note = store.write_note(src_folder, title="Doc", summary="s", body="body", tags=[], source={"resource": "r"})
    before = note.path.read_text(encoding="utf-8")

    with pytest.raises(InputError, match="duplicate"):
        store.move_notes([(note.rel, dst1.rel), (f"/{note.rel}", dst2.rel)])

    # Nothing was moved or written on disk
    assert note.path.read_text(encoding="utf-8") == before
    assert list(dst1.path.glob("*.md")) == [dst1.path / "index.md"]
    assert list(dst2.path.glob("*.md")) == [dst2.path / "index.md"]
