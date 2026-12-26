# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A search looks at the raw folder once, however many hits carry passages: each look lists every raw copy of the wiki while the
folder changed lately, so a look per hit made a search cost the size of the wiki times its hits."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import os
from pathlib import Path

import pytest

from llmw2 import passageindex
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_search_passages import PLACE, QUERY, make_wiki


def test_a_search_lists_the_raw_folder_once(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki, _ = make_wiki(bundle, llm, classifier)
    wiki.search(QUERY)  # the indexes are made; the raw folder was written a moment ago, so every look lists it again
    looks: list[Path] = []
    real = passageindex._listing
    monkeypatch.setattr(passageindex, "_listing", lambda folder: looks.append(folder) or real(folder))
    os.utime(bundle / "raw")  # changed just now, however long the first search took: every look would list it

    hits = wiki.search(QUERY)

    assert len(hits) > 1 and any(PLACE in p for p in hits[0].passages)
    assert len(looks) == 1
    wiki.close()
