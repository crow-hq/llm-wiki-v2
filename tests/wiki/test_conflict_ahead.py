# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The conflict question asked beside CROW's reordering (`Researcher._conflict_ahead`), on the notes the search found, at about the
characters it took after the reordering (`conflicts.ahead_chars`); after the reordering with the MCP client's classifier."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from llmw2.agents import steps_crow
from llmw2.agents.conflicts import MAX_NOTES, ahead_chars, conflict_state
from llmw2.bundle.tree import Note
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_conflict_hint import ASKED, CONFLICT_OP, constant, down, make_note, two_notes
from tests.wiki.test_researcher_crow import ANSWER, make_wiki

RERANK_OP = "retrieve_note"


class TimedClassifier(FakeClassifier):
    """A FakeClassifier that keeps when each call started and ended, and can hold `RERANK_OP` until an ahead op starts."""

    def __init__(self, *args: Any, wait_for: str | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.wait_for = wait_for
        self.ahead_started = threading.Event()
        self.started_during_rerank = False
        self.times: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def ask(self, state: str, questions: dict[str, dict[str, Any]], *, op: str = "") -> dict[str, dict[str, Any]]:
        if op == self.wait_for:
            self.ahead_started.set()
        elif op == RERANK_OP and self.wait_for is not None:
            self.started_during_rerank = self.ahead_started.wait(timeout=30)
        start = time.monotonic()
        with self._lock:
            out = super().ask(state, questions, op=op)
        with self._lock:
            self.times[op] = (start, time.monotonic())
        return out


@pytest.fixture
def timed(classifier: FakeClassifier) -> TimedClassifier:
    return TimedClassifier(classifier.usage)


def state_of(classifier: FakeClassifier, op: str) -> str:
    return next(state for called, state, _ in classifier.calls if called == op)


# -- the state's characters ---------------------------------------------------------------------------------------


def test_with_no_most_the_state_is_as_before() -> None:
    notes = [make_note("A", "price " * 200), make_note("B", "Price is 5.")]

    assert conflict_state("price", notes, None) == conflict_state("price", notes)
    assert conflict_state("price", notes, 10**6) == conflict_state("price", notes)


def test_past_most_the_longest_passages_are_cut_to_one_length() -> None:
    short, middle, long = "Price is 5.", "price " * 60, "price " * 150
    notes = [make_note("A", short), make_note("B", middle), make_note("C", long)]
    whole = conflict_state("price", notes)

    state = conflict_state("price", notes, len(whole) - 700)

    assert len(whole) - 700 - 2 <= len(state) <= len(whole) - 700
    passages = [block.split("\n", 1)[1] for block in state.split("\n\n### Note: ")[1:]]
    assert state.split("\n\n### Note: ")[1].startswith("A\n" + short)  # the short one whole
    assert passages[0] == short
    assert len(passages[1]) == len(passages[2]) < len(middle.strip()) and middle.startswith(passages[1]) and long.startswith(passages[2])


def test_ahead_chars_is_the_first_block_and_the_mean_of_the_others() -> None:
    found = [make_note("First", "x" * 100)] + [make_note(f"N{i}", "y" * (10 * i)) for i in range(1, 11)]
    blocks = [len(f"### Note: {n.title}\n{n.body}") for n in found]
    mean = sum(blocks[1:]) // len(blocks[1:])

    got = ahead_chars("q", found, MAX_NOTES)

    assert got == len("Question: q\n\n") + blocks[0] + (MAX_NOTES - 1) * mean + 2 * (MAX_NOTES - 1)
    assert ahead_chars("q", found[:1], MAX_NOTES) == len("Question: q\n\n") + blocks[0]


# -- the Researcher ------------------------------------------------------------------------------------------------


def test_the_conflict_question_goes_out_beside_the_reordering(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    gated = TimedClassifier(classifier.usage, wait_for=CONFLICT_OP)
    wiki = make_wiki(bundle, llm, gated)
    two_notes(gated, constant(0.9))
    llm.add(ANSWER, "Answer.")

    try:
        wiki.ask(ASKED)
    finally:
        gated.ahead_started.set()

    assert gated.started_during_rerank  # asked while the reordering was still out
    assert gated.ops.count(CONFLICT_OP) == 1


def test_the_refute_question_goes_out_beside_the_reordering_too(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    gated = TimedClassifier(classifier.usage, wait_for="ask/refute")
    wiki = make_wiki(bundle, llm, gated)
    wiki.cfg.answer_refute = True
    two_notes(gated, constant(0.9))
    llm.add(ANSWER, "Answer.")

    try:
        wiki.ask(ASKED)
    finally:
        gated.ahead_started.set()

    assert gated.started_during_rerank
    assert gated.ops.count("ask/refute") == 1


def test_the_state_is_on_the_notes_found_in_the_search_order(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    two_notes(classifier, constant(0.9))
    llm.add(ANSWER, "Answer.")

    wiki.ask(ASKED)

    # the reordering's request holds the notes after the first in the search's order; the state has the first, then those
    state = state_of(classifier, CONFLICT_OP)
    titles = [line.removeprefix("### Note: ") for line in state.splitlines() if line.startswith("### Note: ")]
    _, _, questions = next(call for call in classifier.calls if call[0] == RERANK_OP)
    others = [q["instructions"].split('titled "', 1)[1].split('"', 1)[0] for q in questions.values()]
    assert len(titles) >= 2 and titles[1:] == others[: len(titles) - 1]


def test_an_error_of_the_question_asked_ahead_gives_no_hint_as_before(bundle: Path, llm: FakeLLM, timed: TimedClassifier) -> None:
    threads: list[str] = []

    def fails(text: str) -> float:
        threads.append(threading.current_thread().name)
        return down(text)

    wiki = make_wiki(bundle, llm, timed)
    two_notes(timed, fails)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert [(d.choice, d.fallback) for d in answer.decisions if d.step == "conflict"] == [("error", True)]
    assert len(threads) == 1 and threads[0].startswith("llmw2-conflict")  # it was the question asked ahead that failed
    assert "rules out" not in str(llm.calls[-1][1]) and "the two things" not in str(llm.calls[-1][1])


def test_with_the_client_s_classifier_it_is_asked_after_the_reordering(bundle: Path, llm: FakeLLM, timed: TimedClassifier) -> None:
    timed.ahead = False  # as the MCP client's (`models.relay.RelayClassifier`): no request that may not be needed
    wiki = make_wiki(bundle, llm, timed)
    two_notes(timed, constant(0.9))
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert timed.times[CONFLICT_OP][0] >= timed.times[RERANK_OP][1]
    titles = [line.removeprefix("### Note: ") for line in state_of(timed, CONFLICT_OP).splitlines() if line.startswith("### Note: ")]
    assert len(titles) == len(answer.notes)


def test_on_a_model_whose_window_is_known_it_is_asked_after_the_reordering_on_the_notes_read(
    bundle: Path, llm: FakeLLM, timed: TimedClassifier
) -> None:
    wiki = make_wiki(bundle, llm, timed)
    wiki.cfg._window_tokens = (wiki.cfg.llm.provider, wiki.cfg.llm.model, 1_000_000)  # as Wiki sets it from Ollama's num_ctx
    two_notes(timed, constant(0.9))
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert timed.times[CONFLICT_OP][0] >= timed.times[RERANK_OP][1]
    titles = [line.removeprefix("### Note: ") for line in state_of(timed, CONFLICT_OP).splitlines() if line.startswith("### Note: ")]
    assert len(titles) == len(answer.notes)


def test_the_relay_classifier_sends_nothing_ahead() -> None:
    from llmw2.models.classifier import Classifier
    from llmw2.models.relay import RelayClassifier

    assert Classifier.ahead and not RelayClassifier.ahead


@pytest.mark.parametrize("fails", [False, True])
def test_the_hook_is_gone_after_the_question(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    contexts: list[Any] = []
    reordered = steps_crow._reordered

    def spy(ctx: Any, notes: list[Note], question: str) -> list[Note]:
        contexts.append(ctx)
        if fails:
            raise RuntimeError("the reordering failed")
        return reordered(ctx, notes, question)

    monkeypatch.setattr(steps_crow, "_reordered", spy)
    wiki = make_wiki(bundle, llm, classifier)
    two_notes(classifier, constant(0.9))
    llm.add(ANSWER, "Answer.")

    if fails:
        with pytest.raises(RuntimeError):
            wiki.ask(ASKED)
    else:
        wiki.ask(ASKED)

    assert contexts and contexts[0].found_hook is None
