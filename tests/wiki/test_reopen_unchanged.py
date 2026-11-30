# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A wiki written before the defaults changed (`rrf` fusion, question-last layout, the guard of the answer's prompt) is opened with the
new ones and redoes nothing: the same documents give "unchanged" with no model call, no file changes, and the decision hash that goes
in the notes' provenance is the one the code before wrote (`9b05b570` for CLASSIC, `765a6df0` for CROW with the default configuration).
None of those defaults enters the decision hash, which is why."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import hashlib
from pathlib import Path

from llmw2 import Origin, Wiki, WikiConfig
from llmw2.agents.prompts import Prompts
from llmw2.agents.steps import CLASSIC, CROW, decision_hash
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import ContentLLM

DOCS = [(f"doc-{n}", f"topic: red-{n}\nline of document {n}.") for n in range(5)] + [("doc-x", "topic: red-1\nA second source on red-1.")]
HASH_BEFORE = {"classic": "9b05b570", "crow": "765a6df0"}  # decision_hash of the default configuration before these defaults changed


def files(bundle: Path) -> dict[str, str]:
    return {p.relative_to(bundle).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(bundle.rglob("*")) if p.is_file()}


def ingest_all(wiki: Wiki) -> list[str]:
    return [wiki.ingest(text, title=key, origin=Origin("test", "acct", key)).action for key, text in DOCS]


def test_the_decision_hash_of_the_default_is_the_one_the_code_before_wrote(tmp_path: Path) -> None:
    assert decision_hash(CLASSIC, WikiConfig(bundle=tmp_path, mode="classic"), Prompts()) == HASH_BEFORE["classic"]
    assert decision_hash(CROW, WikiConfig(bundle=tmp_path, mode="crow"), Prompts()) == HASH_BEFORE["crow"]


def test_a_wiki_opened_again_redoes_nothing(tmp_path: Path) -> None:
    # ARRANGE: a wiki filed with the default configuration, then closed
    bundle = tmp_path / "wiki"
    first = Wiki(WikiConfig(bundle=bundle, mode="classic", concurrency=1), llm=ContentLLM(UsageTracker()))
    first.init()
    assert ingest_all(first) == ["created"] * 5 + ["merged"]
    first.close()
    before = files(bundle)

    # ACT: opened again, the same documents given
    llm = ContentLLM(UsageTracker())
    second = Wiki(WikiConfig(bundle=bundle, mode="classic", concurrency=1), llm=llm)
    actions = ingest_all(second)
    second.close()

    # ASSERT: none filed again, no model called, no file changed
    assert actions == ["unchanged"] * 6 and llm.calls == []
    assert files(bundle) == before
