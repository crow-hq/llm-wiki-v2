# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A wiki opened on a relative path reads its search index file as one on an absolute path does."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.searchindex import SearchIndex
from tests.wiki.fakes import FakeLLM


def test_status_and_note_count_on_a_relative_wiki_path(
    tmp_path: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    wiki = Wiki(WikiConfig(bundle=Path("w"), mode="classic"), llm=llm)
    wiki.store.init()
    wiki.store.write_note(
        wiki.store.load(), title="Alpha", summary="alpha", body="alpha", tags=[], source={"resource": "/raw/a.md", "title": "a"}
    )
    wiki.search("alpha")
    index = wiki._search.index.path
    assert index is not None and not index.is_absolute() and index.exists()

    assert not any("search index" in s for s in wiki.status()["warnings"])
    assert SearchIndex(index).notes() == 1
