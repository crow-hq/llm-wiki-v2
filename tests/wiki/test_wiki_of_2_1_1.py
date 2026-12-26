# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A wiki used with 2.1.1, opened by this one. `data/wiki_2_1_1_cut.json` has the files 2.1.1 wrote, with both forms of its undo log: six
notes filed, two noted in `conflicts` (changed by hand after a filing that died), three texts in the queue, and a process that died while
it merged a text into a note. Each file is its size and its bytes compressed, without the zeros at the end; `before` holds the hashes of
the wiki's files when that merge began."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import base64
import hashlib
import json
import zlib
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.bundle import txn
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import ContentLLM
from tests.wiki.problems import errors

OLD = json.loads((Path(__file__).parent / "data/wiki_2_1_1_cut.json").read_text(encoding="utf-8"))
QUEUED = [f"queued text <{i}>" for i in range(3)]


def lay_out(root: Path, form: str) -> dict[str, str]:
    """The wiki as 2.1.1 left it at `root`; the hashes of its files before the merge that died."""
    for rel, (size, packed) in OLD[form]["files"].items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(zlib.decompress(base64.b64decode(packed)).ljust(size, b"\0"))
    return OLD[form]["before"]


def hashes(root: Path) -> dict[str, str | None]:
    files = [p for p in root.rglob("*") if p.is_file() and ".llmw2" not in p.parts]
    return {p.relative_to(root).as_posix(): txn.digest(p.read_bytes()) for p in files}


@pytest.mark.parametrize("form", ["line", "segment"])
def test_the_merge_cut_short_is_undone_and_the_queue_is_filed_once_across_a_rename(tmp_path: Path, form: str) -> None:
    before = lay_out(tmp_path / "wiki", form)
    assert hashes(tmp_path / "wiki") != before
    wiki = Wiki(WikiConfig(bundle=tmp_path / "wiki", mode="classic"), llm=ContentLLM(UsageTracker()))

    with wiki.store.lock():  # the first section of this version
        assert hashes(wiki.store.root) == before
        assert [rel for rel, _ in txn.conflicts(wiki.store.root)] == ["a/note-1.md", "a/note-2.md"]
    assert wiki.status()["queue"] == 3

    wiki.rename_root("a", "b")
    wiki.drain(60)

    notes = wiki.store.load().all_notes()
    assert wiki.status()["queue"] == 0
    assert [sum(text in n.body for n in notes) for text in QUEUED] == [1, 1, 1]
    assert sorted(n.rel for n in notes if n.rel.startswith("b/")) == [f"b/note-{i}.md" for i in range(1, 7)]
    assert "A line added by hand." in (wiki.store.root / "b/note-1.md").read_text(encoding="utf-8")
    # the two notes changed by hand kept a link to the note of the filing that died: it was so before this version
    assert [(p.path, p.message) for p in errors(wiki.check())] == [(f"b/note-{i}.md", "broken link to new.md") for i in (1, 2)]
    wiki.close()


def test_a_purge_takes_its_note_out_of_the_conflicts_2_1_1_noted_and_leaves_the_others(tmp_path: Path) -> None:
    lay_out(tmp_path / "wiki", "line")
    wiki = Wiki(WikiConfig(bundle=tmp_path / "wiki", mode="classic"), llm=ContentLLM(UsageTracker()))
    noted = wiki.store.root / txn.CONFLICTS_FILE
    wiki.drain(60)
    lines = noted.read_bytes().splitlines(keepends=True)

    report = wiki.purge("text:" + hashlib.sha256(b"Text of note 1.").hexdigest())

    assert report is not None and not (wiki.store.root / "a/note-1.md").exists()
    assert noted.read_bytes() == b"".join(line for line in lines if b"note-1.md" not in line) != b""
    wiki.close()
