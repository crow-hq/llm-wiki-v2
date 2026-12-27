# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A text that ends with a line break, or has those of Windows, filed again by `rebuild` from its raw copy: it is the text that was
ingested, so the same document seen again is known. Before, the raw copy was read without its last line break (and with those of Windows
turned into "\\n") and the document was filed a second time."""

from __future__ import annotations

from pathlib import Path

import pytest

from llmw2 import Wiki
from llmw2.bundle.origin import Origin, content_hash
from llmw2.config import WikiConfig
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import ContentLLM

TEXT = "topic: a-1\nThe first line.\nThe second line."
TEXTS = [TEXT, f"{TEXT}\n", f"{TEXT}\n\n", f"\n{TEXT}\n\n\n"]
TEXTS += [t.replace("\n", "\r\n") for t in TEXTS]


@pytest.fixture
def llm() -> ContentLLM:
    return ContentLLM(UsageTracker())


@pytest.fixture
def wiki(bundle: Path, llm: ContentLLM) -> Wiki:
    return Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm)


def raws(wiki: Wiki) -> list[str]:
    return sorted(p.name for p in (wiki.store.root / "raw").glob("*.md"))


@pytest.mark.parametrize("text", TEXTS, ids=ascii)
def test_a_document_seen_again_after_a_rebuild_is_not_filed_twice(wiki: Wiki, llm: ContentLLM, text: str) -> None:
    origin = Origin("local", "", "a.md")
    wiki.ingest(text, title="a", origin=origin)
    wiki.rebuild(wiki.raw_items())
    calls = len(llm.calls)

    again = wiki.ingest(text, title="a", origin=origin)

    assert again.action == "unchanged" and len(llm.calls) == calls
    assert len(raws(wiki)) == 1


@pytest.mark.parametrize("text", TEXTS, ids=ascii)
def test_the_items_of_a_rebuild_hold_the_texts_as_they_were_ingested(wiki: Wiki, text: str) -> None:
    wiki.ingest(text, title="a")

    assert [item.text for item in wiki.raw_items()] == [text]


def test_two_texts_that_differ_by_their_last_line_break_are_both_filed_again(wiki: Wiki) -> None:
    wiki.ingest(TEXT, title="a")
    wiki.ingest(f"{TEXT}\n", title="b")

    assert sorted(str(item.text) for item in wiki.raw_items()) == [TEXT, f"{TEXT}\n"]


def test_a_copy_edited_by_hand_is_filed_as_it_is(wiki: Wiki) -> None:
    wiki.ingest(TEXT + "\n", title="a")
    path = wiki.store.root / "raw" / raws(wiki)[0]
    path.write_text(path.read_text(encoding="utf-8").replace("second", "last"), encoding="utf-8")

    assert [item.text for item in wiki.raw_items()] == [TEXT.replace("second", "last")]


def test_a_purge_files_the_other_document_of_the_note_as_it_was_ingested(wiki: Wiki) -> None:
    gone, stays = Origin("local", "", "a.md"), Origin("local", "", "b.md")
    wiki.ingest(TEXT + "\n", title="a", origin=gone)
    other = TEXT + "\nA third line.\n"
    assert wiki.ingest(other, title="b", origin=stays).action == "merged"

    wiki.purge(gone.key)

    (copy,) = wiki.store.raw_copies()
    assert copy[0]["hash"] == content_hash(other)
