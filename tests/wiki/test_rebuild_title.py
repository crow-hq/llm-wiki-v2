# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A document filed again from its raw copy (`rebuild`, or a `purge` of another document of its note) keeps the title it was given."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from pathlib import Path

import pytest

from llmw2 import Wiki
from tests.wiki.test_remember import make


def titles(w: Wiki) -> list[str]:
    return sorted(s["title"] for n in w.store.load().all_notes() for s in n.frontmatter["sources"])


@pytest.mark.parametrize("title", ["Decision M-04, north pier", "SA-2041 rev_2", "Press 3/4", "2026-12-03", "Plain title"])
def test_a_rebuild_keeps_the_title_a_document_was_given(bundle: Path, title: str) -> None:
    w, _ = make(bundle)
    w.remember("topic: pier-1\nThe pier closes at ten.", title=title).wait(30)
    assert titles(w) == [title]

    w.rebuild(w.raw_items())

    assert titles(w) == [title]
    w.close()


def test_a_purge_keeps_the_title_of_the_document_it_files_again(bundle: Path) -> None:
    w, _ = make(bundle)
    w.remember("topic: pier-1\nThe pier closes at ten.", title="Decision M-04").wait(30)
    w.remember("topic: pier-1\nThe pier has a new lamp.", title="Note N-07", key="lamp").wait(30)
    assert titles(w) == ["Decision M-04", "Note N-07"] and len(list(w.store.load().all_notes())) == 1

    w.purge("lamp")

    assert titles(w) == ["Decision M-04"]
    w.close()
