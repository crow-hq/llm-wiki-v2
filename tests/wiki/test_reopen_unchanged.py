# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A wiki written before the defaults changed (`rrf` fusion, question-last layout, the guard of the answer's prompt, the passages of
the sources) is opened with the new ones and redoes nothing: the same documents give "unchanged" with no model call and no file changes.
None of those defaults enters the decision hash that goes in the notes' provenance (`answer_sources` only when off): with the answer's
prompt of before, it is the one the code before wrote (`29e2e36f` for CLASSIC, `cd2c922d` for CROW with the default configuration). The
text of every prompt enters it, the answer's too: its new point (combine, count, compute dates) gives the new values (`90022edf`,
`48174dcf`), which only the provenance records: a wiki written before is not filed again for it. CROW's `match` also asks about the
update arcs (`agents.arcs`): its code and those questions enter CROW's hash alone. The merge tells the writer when a text is older than
the note (`steps_classic.merge`): its code enters both, with the same effect, the provenance alone. With `answer_conflicts`, the instruction
an answer gets when the notes may disagree (`researcher/answer_weigh`) enters CROW's hash, again the provenance alone."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import hashlib
from pathlib import Path

import pytest

from llmw2 import Origin, Wiki, WikiConfig, config
from llmw2.agents.prompts import Prompts
from llmw2.agents.steps import CLASSIC, CROW, decision_hash
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import ContentLLM

DOCS = [(f"doc-{n}", f"topic: red-{n}\nline of document {n}.") for n in range(5)] + [("doc-x", "topic: red-1\nA second source on red-1.")]
# decision_hash of the default configuration before these defaults changed; CROW's two also with the size of a short source
HASH_BEFORE = {"classic": "29e2e36f", "crow": "45877117"}
HASH_NOW = {"classic": "90022edf", "crow": "a78d65a0"}  # and now, the answer's prompt with its new point (CROW: with the update arcs)
ANSWER = "researcher/answer"
NEW_POINT = "- Work out what follows from the notes: combine facts from several notes, count, and compute dates and durations;"


def files(bundle: Path) -> dict[str, str]:
    return {p.relative_to(bundle).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(bundle.rglob("*")) if p.is_file()}


def ingest_all(wiki: Wiki) -> list[str]:
    return [wiki.ingest(text, title=key, origin=Origin("test", "acct", key)).action for key, text in DOCS]


def test_the_decision_hash_of_the_default_is_the_one_the_code_before_wrote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "SHORT_SOURCE", 1_500)  # the library's, which `conftest.py` sets to 0
    # ARRANGE: the answer's prompt of before, without its new point
    now = Prompts().load(ANSWER)
    (tmp_path / "researcher").mkdir()
    old = "".join(line for line in now.splitlines(True) if not line.startswith(NEW_POINT))
    (tmp_path / "researcher" / "answer.md").write_text(old, encoding="utf-8")
    before = Prompts(tmp_path)

    # ASSERT: with it, the hash of before; with the new one, the new hash
    assert NEW_POINT in now and before.load(ANSWER) != now
    for mode, steps in (("classic", CLASSIC), ("crow", CROW)):
        assert decision_hash(steps, WikiConfig(bundle=tmp_path / "wiki", mode=mode), before) == HASH_BEFORE[mode]
        assert decision_hash(steps, WikiConfig(bundle=tmp_path / "wiki", mode=mode), Prompts()) == HASH_NOW[mode]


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
