# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The filer goes on when what it leans on fails: a recovery that cannot run at startup, a journal that cannot be read for a moment; and
the age of an entry that is told from a time."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import logging
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2 import filer as F
from llmw2.bundle.store import WikiStore
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import ContentLLM

TEXT = "topic: robots-1\nThe robot left the dock at ten."


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(F, "IDLE_POLL", 0.01)


def make(bundle: Path) -> Wiki:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=ContentLLM(UsageTracker()))
    wiki.init()
    return wiki


def notes(bundle: Path) -> list[Path]:
    return sorted(p for p in bundle.rglob("*.md") if p.name not in ("index.md", "log.md") and "raw" not in p.relative_to(bundle).parts)


def test_the_age_of_an_entry_is_the_seconds_since_its_time_and_zero_for_what_is_not_a_time() -> None:
    an_hour_ago = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    tomorrow = (datetime.now(UTC) + timedelta(days=1)).isoformat()

    assert F.wall_age(an_hour_ago) >= 3600.0
    assert F.wall_age(tomorrow) == 0.0  # never negative
    assert F.wall_age("yesterday") == 0.0
    assert F.wall_age(None) == 0.0  # type: ignore[arg-type]


def test_a_filer_whose_recovery_fails_when_it_starts_says_so_and_files_on(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    wiki = make(bundle)

    real = WikiStore.recover
    calls = {"n": 0}

    def broken(self: WikiStore) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:  # the filer's own recovery, as it starts
            raise RuntimeError("the undo log cannot be read")
        return real(self)

    monkeypatch.setattr(WikiStore, "recover", broken)
    try:
        with caplog.at_level(logging.WARNING, logger="llmw2.filer"):
            wiki.remember(TEXT)
            wiki.drain(timeout=60)
    finally:
        wiki.close()

    assert len(notes(bundle)) == 1
    assert "filer recovery failed on startup: the undo log cannot be read" in caplog.text


def test_a_journal_that_cannot_be_read_for_a_moment_is_said_and_tried_again(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki = make(bundle)
    real = F.Hub.refresh
    failures = {"left": 2}

    def refresh(self: F.Hub) -> Any:
        if failures["left"] and threading.current_thread().name == "llmw2-filer":
            failures["left"] -= 1
            raise OSError("the journal is busy")
        return real(self)

    monkeypatch.setattr(F.Hub, "refresh", refresh)
    monkeypatch.setattr(F, "IDLE_POLL", 0.001)
    try:
        wiki.remember(TEXT)
        wiki.drain(timeout=60)
    finally:
        wiki.close()

    assert len(notes(bundle)) == 1 and failures["left"] == 0
