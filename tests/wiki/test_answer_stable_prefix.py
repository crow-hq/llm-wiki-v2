# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The answer's layout: the same notes and words, the notes by path with the best one last, then the question, so that the start of
the prompt stays the same from one question to the next on the same wiki. A custom answer step gets the notes as they were ranked."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from dataclasses import replace
from pathlib import Path

from llmw2 import Wiki, WikiConfig
from llmw2.agents.prompts import Prompts
from llmw2.agents.reading import HINTS_LEAD, QuestionLast, question_last, stable_order
from llmw2.agents.steps import CLASSIC, StepContext
from llmw2.bundle.tree import Note
from tests.wiki.fakes import FakeLLM

NAVIGATE, ANSWER = "researcher/navigate", "researcher/answer"
TITLES = ("Zeta rules", "Alpha rules", "Mid rules", "Beta rules")  # ranked in this order, not the order of their paths
FIRST, SECOND = "What do the rules say?", "Which rule came last?"


def make_wiki(bundle: Path, llm: FakeLLM, **cfg: object) -> tuple[Wiki, list[Note]]:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", **cfg), llm=llm)
    wiki.init()
    root = wiki.store.load()
    source = {"resource": "https://example.com", "title": "x"}
    notes = [
        wiki.store.write_note(root, title=t, summary=f"What {t} holds.", body=f"{t} hold {i}.", tags=[], source=source)
        for i, t in enumerate(TITLES)
    ]
    return wiki, [wiki.store.read(n.rel) for n in notes]


def ask(wiki: Wiki, llm: FakeLLM, question: str, ranked: list[Note]) -> tuple[str, list[str]]:
    """The user message of the answer prompt of `question`, the navigation selecting `ranked` in that order, and the notes read."""
    llm.add(NAVIGATE, {"select": [n.rel for n in ranked], "done": True}).add(ANSWER, "Answer.")
    answer = wiki.ask(question)
    prompts = [msgs for op, msgs in llm.calls if op == ANSWER]
    return next(m["content"] for m in prompts[-1] if m["role"] == "user"), answer.notes


def blocks(notes: list[Note]) -> list[str]:
    return [f"### {n.rel}\n\n{n.full_text()}" for n in notes]


def common(a: str, b: str) -> int:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return n


def test_the_same_notes_and_words_in_another_order_with_the_question_last(bundle: Path, llm: FakeLLM) -> None:
    # ARRANGE
    wiki, notes = make_wiki(bundle, llm)

    # ACT
    prompt, read = ask(wiki, llm, FIRST, notes)

    # ASSERT: the instructions as the template has them, the notes by path with the first ranked last, then the question
    ranked = blocks(notes)
    ordered = blocks(sorted(notes[1:], key=lambda n: n.rel) + notes[:1])
    assert ordered != ranked
    assert prompt.endswith(f"</notes>\n\nQuestion: {FIRST}")
    assert prompt.split("<notes>")[0] == Prompts().load(ANSWER).split("Question: ")[0]
    assert prompt.split("<notes>\n", 1)[1].split("\n</notes>")[0] == "\n\n".join(ordered)
    assert read == [n.rel for n in notes]  # the notes read are told in the order they were ranked


def test_the_start_of_the_prompt_stays_the_same_across_questions(bundle: Path, llm: FakeLLM) -> None:
    # ARRANGE: two questions that find the same notes, the same one first and the others in another order
    wiki, notes = make_wiki(bundle, llm)

    # ACT
    first, _ = ask(wiki, llm, FIRST, notes)
    second, _ = ask(wiki, llm, SECOND, [notes[0], *reversed(notes[1:])])

    # ASSERT: everything before the question is shared
    assert common(first, second) >= first.index("\n\nQuestion: ") + len("\n\nQuestion: ")


def test_a_custom_answer_step_gets_the_notes_in_the_order_they_were_ranked(bundle: Path, llm: FakeLLM) -> None:
    seen: list[list[str]] = []

    def mine(ctx: StepContext, question: str, notes: list[Note]) -> str:
        seen.append([n.rel for n in notes])
        return "Answer."

    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm, steps=replace(CLASSIC, answer=mine))
    wiki.init()
    root = wiki.store.load()
    source = {"resource": "https://example.com", "title": "x"}
    notes = [wiki.store.write_note(root, title=t, summary="s", body=f"{t} body.", tags=[], source=source) for t in TITLES]
    ranked = [n.rel for n in notes]
    llm.add(NAVIGATE, {"select": ranked, "done": True})

    wiki.ask(FIRST)

    assert seen == [ranked]  # the order of the search, not the one of the paths


def test_stable_order_sorts_by_path_and_puts_the_first_last() -> None:
    class N:
        def __init__(self, rel: str) -> None:
            self.rel = rel

    a, b, c = N("b/x.md"), N("a/y.md"), N("c/z.md")
    assert [n.rel for n in stable_order([a, b, c])] == ["a/y.md", "c/z.md", "b/x.md"]  # type: ignore[list-item]
    assert stable_order([a]) == [a]  # type: ignore[list-item]
    assert stable_order([]) == []


def test_question_last_moves_only_a_question_paragraph_before_the_notes() -> None:
    template = "Do this.\n\nQuestion: {{question}}\n\n<notes>\n{{notes}}\n</notes>\n"
    assert question_last(template) == "Do this.\n\n<notes>\n{{notes}}\n</notes>\n\nQuestion: {{question}}"
    already = "Do this.\n\n<notes>\n{{notes}}\n</notes>\n\nQuestion: {{question}}"
    assert question_last(already) == already
    together = "Answer {{question}} from {{notes}}."
    assert question_last(together) == together


def test_question_last_puts_the_hints_before_the_notes_after_the_instructions() -> None:
    template = "Do this.\n\nQuestion: {{question}}\n\n<notes>\n{{notes}}\n</notes>\n"
    assert question_last(template, ("(Hint one.)", "(Hint two.)")) == (
        f"Do this.\n\n{HINTS_LEAD} (Hint one.) (Hint two.)\n\n<notes>\n{{{{notes}}}}\n</notes>\n\nQuestion: {{{{question}}}}"
    )
    assert question_last(template, ()) == question_last(template)
    together = "Answer {{question}} from {{notes}}."
    assert question_last(together, ("(Hint.)",)) == together  # not moved: the researcher keeps the hints with the question
    assert QuestionLast(Prompts()).moves_question()


def test_question_last_follows_an_override_of_the_answer_prompt_and_leaves_the_others(tmp_path: Path) -> None:
    (tmp_path / "researcher").mkdir()
    (tmp_path / "researcher" / "answer.md").write_text("Mine.\n\nQ: {{question}}\n\n{{notes}}\n", encoding="utf-8")
    prompts = QuestionLast(Prompts(tmp_path))

    assert prompts.render(ANSWER, question="q?", notes="n.") == "Mine.\n\nn.\n\nQ: q?"
    assert prompts.load(NAVIGATE) == Prompts().load(NAVIGATE)
