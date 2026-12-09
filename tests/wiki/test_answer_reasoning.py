# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`answer_reasoning`: off by default, every answer prompt and the decision hash as they were; on, the answer's prompt ends with the
instruction to reason first (`researcher/answer_reason`), and nothing of the reasoning reaches the client (`reading.without_reasoning`).
Fake models only."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.agents import reading
from llmw2.agents.prompts import ANSWER_REASON, Prompts
from llmw2.agents.researcher import REASONING_ONLY
from llmw2.agents.steps import CROW, decision_hash
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_researcher_crow import ANSWER, QUESTION, make_wiki


def ask(wiki: Wiki, llm: FakeLLM, reply: str) -> tuple[str, object]:
    llm.add(ANSWER, reply)
    answer = wiki.ask(QUESTION)
    return next(msgs for op, msgs in llm.calls if op == ANSWER)[-1]["content"], answer


def plain(wiki: Wiki, answer: object, prompts: Prompts | None = None) -> str:
    """The answer's prompt as the library lays it out: the notes by path with the best one last, then the question."""
    notes = reading.stable_order([n for rel in answer.notes if (n := wiki.store.note_at(rel))])  # type: ignore[attr-defined]
    prompts = reading.QuestionLast(prompts or Prompts())
    return prompts.render(ANSWER, question=QUESTION, notes="\n\n".join(f"### {n.rel}\n\n{n.full_text()}" for n in notes))


def test_off_by_default_the_answer_prompt_is_the_one_of_before(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier, k=2, rerank=False)
    assert wiki.cfg.answer_reasoning is False
    text, answer = ask(wiki, llm, "<reasoning>kept as written</reasoning> Answer.")
    assert text == plain(wiki, answer)
    assert answer.text.startswith("<reasoning>")  # type: ignore[attr-defined]  # off, the reply is the answer as it is
    wiki.close()


def test_off_the_decision_hash_is_the_one_of_a_config_that_does_not_set_it(tmp_path: Path) -> None:
    def hash_of(**cfg: object) -> str:
        return decision_hash(CROW, WikiConfig(bundle=tmp_path, **cfg), Prompts())

    assert hash_of(answer_reasoning=False) == hash_of()
    assert hash_of(answer_reasoning=True) != hash_of()


def test_the_switch_is_read_from_the_environment(tmp_path: Path) -> None:
    env = {"OKF_BUNDLE": str(tmp_path / "wiki")}
    assert WikiConfig.from_env(env).answer_reasoning is False
    assert WikiConfig.from_env({**env, "OKF_ANSWER_REASONING": "1"}).answer_reasoning is True


def test_on_the_model_reasons_first_and_the_client_gets_only_the_answer(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    # ARRANGE
    wiki = make_wiki(bundle, llm, classifier, k=2, rerank=False)
    wiki.cfg.answer_reasoning = True
    reply = "<reasoning>The note [finance/revenue-policy.md] says it.</reasoning>\n\nRevenue is booked monthly [finance/revenue-policy.md]."

    # ACT
    text, answer = ask(wiki, llm, reply)

    # ASSERT: the prompt of the answer with the instruction after its notes, the question last; the reasoning is not given
    assert text == plain(wiki, answer, reading.ReasonFirst(Prompts()))
    assert Prompts().render(ANSWER_REASON) in text and text.endswith(f"Question: {QUESTION}")
    assert answer.text == "Revenue is booked monthly [finance/revenue-policy.md]."  # type: ignore[attr-defined]
    assert "reasoning" not in answer.text.lower()  # type: ignore[attr-defined]
    assert "what is missing" not in Prompts().render(ANSWER_REASON)  # no invitation to open with it
    wiki.close()


def test_a_reply_that_is_all_reasoning_gives_no_reasoning_and_is_traced(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier, k=2, rerank=False)
    wiki.cfg.answer_reasoning = True
    _, answer = ask(wiki, llm, "<reasoning>The notes say [finance/revenue-policy.md] and then the cap cut")
    assert answer.text == REASONING_ONLY and answer.citations == []  # type: ignore[attr-defined]
    assert [d.choice for d in answer.decisions if d.step == "answer_reasoning" and d.fallback]  # type: ignore[attr-defined]
    wiki.close()


def test_the_instruction_follows_an_override_and_the_question_last_layout(tmp_path: Path) -> None:
    (tmp_path / "researcher").mkdir()
    (tmp_path / "researcher" / "answer_reason.md").write_text("Think first.\n", encoding="utf-8")
    prompts = reading.ReasonFirst(Prompts(tmp_path))
    template = Prompts().load(ANSWER).rstrip()
    assert prompts.load(ANSWER) == f"{template}\n\nThink first.\n"
    laid = reading.QuestionLast(prompts).render(ANSWER, question="q?", notes="n.")
    assert laid.endswith("</notes>\n\nThink first.\n\nQuestion: q?")
    assert prompts.load("researcher/navigate") == Prompts().load("researcher/navigate")


@pytest.mark.parametrize(
    ("reply", "kept"),
    [
        ("<reasoning>a, b</reasoning>\nThe answer [a/b.md].", "The answer [a/b.md]."),
        ("<Reasoning>\nx\n</REASONING>The answer.", "The answer."),
        ("<reasoning>one</reasoning> <reasoning>two</reasoning> The answer.", "The answer."),  # the last section closed
        ("The answer.\n<reasoning>cut by the cap", "The answer."),  # never closed: nothing of it is given
        ("<reasoning>cut by the cap", ""),
        ("<reasoning>a</reasoning>\nThe answer.\n<reasoning>\nstill thinking", "The answer."),  # opened again after the last close
        ("<reasoning>a</reasoning>\n<reasoning>\nstill thinking", ""),
        ("The answer [a/b.md].\n<reasoning>why</reasoning>", "The answer [a/b.md]."),  # the answer before the reasoning
        ("<reasoning>a</think>\nThe answer.", "The answer."),  # closed with the tag of the model's own thinking
        ("<reasoning_answer>a</reasoning_answer>\nThe answer.", "The answer."),
        ("thinking aloud</reasoning>", ""),  # all reasoning, its opening tag left out
        ("The answer, with no reasoning.", "The answer, with no reasoning."),
        ("", ""),
    ],
)
def test_without_reasoning_keeps_only_the_answer(reply: str, kept: str) -> None:
    assert reading.without_reasoning(reply) == kept
