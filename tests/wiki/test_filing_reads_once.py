# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What filing a memory does for every note of the wiki is done once a note, not once a memory: the path of a note file as a
load makes it, and the values its sources' titles hold."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from llmw2.agents import arcs
from llmw2.bundle.store import WikiStore
from llmw2.bundle.tree import Note
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_search_passages import make_wiki


def test_a_second_load_hands_out_the_paths_of_the_first(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki, team = make_wiki(bundle, llm, classifier)
    wiki.close()
    old = time.time() - 60  # a note written this moment is not kept
    for path in bundle.rglob("*.md"):
        os.utime(path, (old, old))
    store = WikiStore(bundle, actor="test")
    store.borrow_parsed(store)  # keeps what the first load parses, as a server's second session does

    first = {n.rel: n.path for n in store.load().all_notes()}
    second = {n.rel: n.path for n in store.load().all_notes()}

    assert team in first and all(second[rel] is path for rel, path in first.items())


def test_the_titles_of_a_note_are_read_again_only_when_they_change(monkeypatch: pytest.MonkeyPatch) -> None:
    read: list[str] = []
    monkeypatch.setattr(arcs, "_TITLE_VALUES", {})
    monkeypatch.setattr(arcs, "incoming_values", lambda text: read.append(text) or {text})
    sources = [[{"resource": f"/raw/{i}.md", "title": f"Order {i}"}] for i in range(6000)]
    notes = [Note(Path(f"n{i}.md"), f"n{i}.md", {"sources": s}, "") for i, s in enumerate(sources)]
    root = SimpleNamespace(all_notes=lambda: notes)
    arcs._named(root, {"nothing"}, None)  # type: ignore[arg-type]

    for i in range(20):  # memories filed in one note
        notes[0].frontmatter["sources"].append({"resource": f"/raw/more-{i}.md", "title": f"More {i}"})
        arcs._named(root, {"nothing"}, None)  # type: ignore[arg-type]

    assert len(read) == 6000 + 20
    assert len(arcs._TITLE_VALUES) == 6000  # what a note's titles were before is not kept
