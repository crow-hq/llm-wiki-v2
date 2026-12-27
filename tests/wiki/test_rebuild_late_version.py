# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""An older version that arrives after the newer one: what is filed again is the newer one, as the note holds it."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import time
from datetime import UTC, datetime
from pathlib import Path

from llmw2 import Origin, Wiki
from tests.wiki.test_filer_aside import NEW, OLD, crow

FILE = Origin("test", "port", "manual")


def late(bundle: Path) -> Wiki:
    w = crow(bundle)
    w.classifier.same = "About port-"
    for text, month in ((NEW, 5), (OLD, 4)):
        w.ingest(text, origin=FILE, at=datetime(2026, month, 2, tzinfo=UTC))
        time.sleep(1.1)  # which arrived later is told by the second
    return w


def test_a_version_with_no_day_between_two_holds_when_filed_again(bundle: Path) -> None:
    w = crow(bundle)
    w.classifier.same = "About port-"
    last = NEW.replace("9090", "7070")
    for text, month in ((NEW, 5), (last, None), (OLD, 4)):
        w.ingest(text, origin=FILE, at=datetime(2026, month, 2, tzinfo=UTC) if month else None)
        time.sleep(1.1)
    [note] = w.store.load().all_notes()
    [item] = w.raw_items()
    assert "7070" in note.main_body() and item.text == last
    w.close()


def on_disk(bundle: Path) -> str:
    return "".join(p.read_text("utf-8") for p in bundle.rglob("*.md"))


def test_a_rebuild_files_the_version_of_the_latest_day(bundle: Path) -> None:
    w = late(bundle)
    [item] = w.raw_items()
    w.rebuild([item])
    assert item.text == NEW and "9090" in on_disk(bundle)
    w.close()


def test_the_purge_of_another_document_files_again_the_version_of_the_latest_day(bundle: Path) -> None:
    w = late(bundle)
    w.remember("topic: port-1\nThe door of the room is red.", key="door")
    w.drain(30)
    [note] = w.store.load().all_notes()
    assert "door" in note.main_body()
    w.purge(Origin("remember", "", "door").key)
    [note] = w.store.load().all_notes()
    assert "9090" in note.main_body() and "door" not in on_disk(bundle)
    w.close()
