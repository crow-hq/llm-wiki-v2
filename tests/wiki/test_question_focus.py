# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The passages of the sources an answer reads are ranked on what its question asks (`reading.focus`): the lines that ask, without
the instructions around them and a short lead before a colon; a message that asks nothing with a question mark is taken whole. The
model reads the message whole. Fake models only."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from pathlib import Path

import pytest

from llmw2.agents import reading
from llmw2.bundle.tree import Note
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_answer_sources import ANSWER, QUESTION
from tests.wiki.test_answer_sources_wiki import make_wiki


@pytest.mark.parametrize(
    ("message", "asked"),
    [
        ("Where did the zebra team meet?", "Where did the zebra team meet?"),
        ("Where did the zebra team meet? Answer in one word.", "Where did the zebra team meet?"),
        ("Where did the zebra team meet?\nReply on one line as ANSWER.", "Where did the zebra team meet?"),
        ("Answer only with a name.\nWho signed the plan?", "Who signed the plan?"),
        ("Who signed?\nWhen did they sign?\nAnswer briefly.", "Who signed? When did they sign?"),  # every line that asks
        ("Question: where did the zebra team meet?", "where did the zebra team meet?"),
        ("According to the knowledge base: who signed the plan?", "who signed the plan?"),
        ("Q1: who signed the plan?", "Q1: who signed the plan?"),  # a lead with a digit stays
        ("Note: who signed?", "Note: who signed?"),  # too short after the colon
        ("List the plans signed in Lisbon", "List the plans signed in Lisbon"),  # asks with no question mark: whole
        ("The ratio was 3:1 in 2020?", "The ratio was 3:1 in 2020?"),
        ("Was it the 'red plan'? Say yes or no.", "Was it the 'red plan'?"),
        ("Wo hat sich das Team getroffen? Antworte kurz.", "Wo hat sich das Team getroffen?"),
        ("¿Dónde se reunió el equipo? Responde en una línea.", "¿Dónde se reunió el equipo?"),
        ("团队在哪里开会？\n只回答地点。", "团队在哪里开会？"),  # noqa: RUF001
        ("أين اجتمع الفريق؟\nأجب باختصار.", "أين اجتمع الفريق؟"),
        ("Πού συναντήθηκε η ομάδα; Απάντησε σύντομα.", "Πού συναντήθηκε η ομάδα;"),  # noqa: RUF001
        ("Read the plan; list who signed it", "Read the plan; list who signed it"),  # a semicolon does not ask
        ("", ""),
    ],
)
def test_focus_keeps_what_a_message_asks(message: str, asked: str) -> None:
    assert reading.focus(message) == asked


def note(rel: str) -> Note:
    return Note(path=Path(rel), rel=rel, frontmatter={"title": rel[:-3], "description": "x"}, body="Other words.")


def test_the_passages_are_ranked_on_what_is_asked() -> None:
    # ARRANGE: a source that repeats the words of the instructions, and one that answers the question
    message = "Where was the plan signed?\nReply on one line, the answer only, as the format says."
    noise = reading.Copy("/raw/a.md", "Reply on one line: the answer only, as the format says, one line. " * 3, note("a.md"))
    place = reading.Copy("/raw/b.md", "The plan was signed in Lisbon.", note("b.md"))

    # ACT: room for one passage
    whole = reading.best_passages(message, [noise, place], 200)
    asked = reading.best_passages(reading.focus(message), [noise, place], 200)

    # ASSERT: on the whole message the instructions' source comes first; on what is asked, the answer's
    assert [c.raw for c, _, _ in whole] == ["/raw/a.md"]
    assert [c.raw for c, _, _ in asked] == ["/raw/b.md"]


def test_the_answer_ranks_on_the_focus_and_the_model_reads_the_message_whole(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki, _ = make_wiki(bundle, llm, classifier)
    message = f"{QUESTION}\nReply on one line as ANSWER."
    focused: list[str] = []
    real = reading.focus
    monkeypatch.setattr(reading, "focus", lambda q: focused.append(q) or real(q))

    llm.add(ANSWER, "Answer.")
    wiki.ask(message)

    prompt = next(msgs[-1]["content"] for op, msgs in llm.calls if op == ANSWER)
    assert focused and focused[-1] == message
    assert "Reply on one line as ANSWER." in prompt
    wiki.close()
