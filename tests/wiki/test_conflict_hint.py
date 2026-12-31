# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Blind from spec-conflict-hint-2026-10-09.md: the CROW answer gets a hint when the notes read may disagree."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.agents import reading
from llmw2.agents.conflicts import (
    CONFLICT,
    CONFLICT_MIN,
    CONTRADICTED,
    CONTRADICTED_MIN,
    EXCLUDED_HINT,
    MAX_NOTES,
    OPEN_HINT,
    OPEN_MARGIN,
    PASSAGE_CHARS,
    REFUTED_HINT,
    REFUTED_MIN,
    REFUTED_SURE,
    REFUTED_UNSURE_HINT,
    SIDES_LEAD,
    conflict_state,
    contrast,
    voices,
)
from llmw2.agents.prompts import ANSWER_REASON, ANSWER_WEIGH, Prompts
from llmw2.agents.reading import HINTS_LEAD
from llmw2.agents.researcher import REASONING_ONLY
from llmw2.agents.revisions import HISTORY_HINT
from llmw2.agents.steps import CLASSIC, CROW, decision_hash
from llmw2.bundle.origin import content_hash
from llmw2.bundle.tree import Note
from llmw2.errors import ModelError
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_researcher_crow import ANSWER, add_note, make_wiki
from tests.wiki.test_researcher_crow import answer_prompt as crow_answer_prompt
from tests.wiki.test_revisions_replace import HISTORY_OP, NOTE_TITLE, QUESTION, answer_prompt, priced_wiki, retrieval

CONFLICT_OP = "ask/conflict"
REFUTE_OP = "ask/refute"
TOGETHER_OP = "ask/together"
ASKED = "How is revenue booked?"
WEIGH = Prompts().load(ANSWER_WEIGH).strip()


def make_note(title: str, body: str) -> Note:
    return Note(path=Path(f"{title}.md"), rel=f"{title}.md", frontmatter={"title": title}, body=body)


def down(text: str) -> float:
    raise ModelError("down")


def constant(p: float) -> Callable[[str], float]:
    return lambda text: p


def both(disagree: float, contradicted: float) -> Callable[[str], float]:
    return lambda text: disagree if text == CONFLICT else contradicted


def hinted(text: str) -> bool:
    return any(hint in text for hint in (OPEN_HINT, REFUTED_HINT, REFUTED_UNSURE_HINT))


def refuting(score: float) -> Callable[[str], float]:
    """Every text set against the statement refutes it with `score`."""
    return lambda text: score if text.startswith("Text ") else 0.0


def two_notes(classifier: FakeClassifier, check: Callable[[str], float], score: float = 0.9) -> None:
    """The search finds Overview and Revenue policy; the conflict check answers with `check`, the refute question with `score`."""
    classifier.noul_scores[REFUTE_OP] = refuting(score)
    classifier.noul_scores["retrieve_note"] = {'note titled "Revenue policy"': 0.9}
    classifier.noul_scores[CONFLICT_OP] = check


# -- constants ----------------------------------------------------------------------------------------------------


def test_constants() -> None:
    assert CONFLICT == "The notes do not all agree on the answer to the question: at least one gives a value that another contradicts."
    assert CONFLICT_MIN == 0.4
    assert CONTRADICTED == (
        "One note, while speaking of another matter, tells something that makes the direct answer of another note impossible."
    )
    assert CONTRADICTED_MIN == 0.3
    assert OPEN_MARGIN == 0.35
    assert OPEN_HINT == (
        "(People or offices give different accounts of this, and no note settles it. Report every value or view, say "
        "who gives it, in which note, and which source is more recent, and do not declare one right, even if it is "
        "later or more precise. But if a later note tells that the thing itself has changed since, say what holds now "
        "and what it was before.)"
    )
    assert (REFUTED_MIN, REFUTED_SURE) == (0.06, 0.1)
    assert REFUTED_HINT.startswith("(Before answering, look at the two things set side by side after the notes,")
    assert REFUTED_UNSURE_HINT.startswith("(Two things from the notes are set side by side after them,")
    assert PASSAGE_CHARS == 900
    assert MAX_NOTES == 8


# -- conflict_state -----------------------------------------------------------------------------------------------


def test_state_format() -> None:
    notes = [make_note("Alpha", "Revenue is booked monthly."), make_note("Beta", "Revenue is booked weekly.")]

    state = conflict_state("How is revenue booked?", notes)

    assert (
        state
        == "Question: How is revenue booked?\n\n### Note: Alpha\nRevenue is booked monthly.\n\n### Note: Beta\nRevenue is booked weekly."
    )


def test_state_picks_the_paragraph_sharing_most_words() -> None:
    body = "Intro about nothing.\n\nThe widget price is 120 per unit.\n\nThe price of shipping is low."

    state = conflict_state("What is the widget price per unit?", [make_note("N", body)])

    assert state.endswith("### Note: N\nThe widget price is 120 per unit.")


def test_state_counts_only_words_of_three_or_more_chars_in_lowercase() -> None:
    # "is" and "of" are shorter than 3 characters and do not count; matching is lowercase
    body = "Is of is of is of.\n\nRevenue BOOKED here."

    state = conflict_state("Is it of revenue booked", [make_note("N", body)])

    assert state.endswith("### Note: N\nRevenue BOOKED here.")


def test_state_ties_go_to_the_first_paragraph() -> None:
    body = "First says price.\n\nSecond says price.\n\nThird says price."

    state = conflict_state("price?", [make_note("N", body)])

    assert state.endswith("### Note: N\nFirst says price.")


def test_state_with_no_shared_word_takes_the_first_paragraph() -> None:
    state = conflict_state("zzz qqq", [make_note("N", "First one.\n\nSecond one.")])

    assert state.endswith("### Note: N\nFirst one.")


def test_state_drops_empty_paragraphs() -> None:
    state = conflict_state("price", [make_note("N", "\n\n\n\nThe price is 5.\n\n\n\n")])

    assert state.endswith("### Note: N\nThe price is 5.")


def test_state_cuts_the_passage_at_passage_chars() -> None:
    long = "price " * 400

    state = conflict_state("price", [make_note("N", long)])

    passage = state.split("### Note: N\n")[1]
    assert len(passage) == PASSAGE_CHARS
    assert passage == long[:PASSAGE_CHARS]


def test_state_keeps_a_short_passage_whole() -> None:
    body = "x" * (PASSAGE_CHARS - 10)

    assert conflict_state("q", [make_note("N", body)]).endswith(body)


def test_state_has_at_most_max_notes_notes() -> None:
    notes = [make_note(f"Note{i}", f"Body {i}.") for i in range(MAX_NOTES + 3)]

    state = conflict_state("body", notes)

    assert state.count("### Note: ") == MAX_NOTES
    assert f"### Note: Note{MAX_NOTES - 1}\n" in state
    assert f"Note{MAX_NOTES}" not in state


def test_state_note_without_paragraph_has_an_empty_passage() -> None:
    state = conflict_state("price", [make_note("Empty", ""), make_note("Full", "The price.")])

    assert state == "Question: price\n\n### Note: Empty\n\n\n### Note: Full\nThe price."


def test_state_ignores_the_see_also_section() -> None:
    body = "Revenue is booked monthly.\n\n## See also\n\n- [Other](other.md)\n"

    state = conflict_state("see also other", [make_note("N", body)])

    assert "other.md" not in state


# -- a note made of more sources ----------------------------------------------------------------------------------


def of_sources(body: str, count: int = 2) -> Note:
    frontmatter = {"title": "N", "sources": [{"resource": f"https://example.com/{i}"} for i in range(count)]}
    return Note(path=Path("N.md"), rel="N.md", frontmatter=frontmatter, body=body)


def passage(question: str, note: Note) -> str:
    return conflict_state(question, [note]).split("### Note: N\n", 1)[1]


def test_a_note_of_two_sources_gives_a_paragraph_of_each_section() -> None:
    body = "## Spring\nThe greenhouse heater was bought.\n\nPaint was ordered.\n\n## Autumn\n\nNobody came all week."

    assert passage("Which heater?", of_sources(body)) == "The greenhouse heater was bought.\n\nNobody came all week."


def test_a_note_of_one_source_gives_its_closest_paragraph_as_before() -> None:
    body = "## Spring\n\nThe greenhouse heater was bought.\n\n## Autumn\n\nNobody came all week."

    assert passage("Which heater?", of_sources(body, 1)) == "The greenhouse heater was bought."


def test_a_note_of_two_sources_with_one_section_gives_its_two_closest_paragraphs() -> None:
    body = "Lunch at noon.\n\nThe heater works.\n\nThe heater was never bought."

    assert passage("Was the heater bought?", of_sources(body)) == "The heater was never bought.\n\nThe heater works."


def test_among_sections_that_tie_the_last_comes_first() -> None:
    body = "The heater.\n\n## One\n\nFirst other.\n\n## Two\n\nSecond other."

    assert passage("heater", of_sources(body)) == "The heater.\n\nSecond other.\n\nFirst other."


def test_a_long_paragraph_is_cut_and_leaves_the_short_one_of_another_section_whole() -> None:
    body = "heater " * 285 + "\n\n## Later\n\nNobody came all week."

    got = passage("heater", of_sources(body))

    assert len(got) == PASSAGE_CHARS and got.startswith("heater ") and got.endswith("\n\nNobody came all week.")


def test_at_most_four_sections_share_the_passage() -> None:
    body = "The heater." + "".join(f"\n\n## Part\n\nText {i}." for i in range(6))

    assert passage("heater", of_sources(body)) == "The heater.\n\nText 5.\n\nText 4.\n\nText 3."


@pytest.mark.parametrize(("count", "asked"), [(2, True), (1, False)])
def test_one_note_read_is_compared_only_when_made_of_more_sources(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, count: int, asked: bool
) -> None:
    wiki = make_wiki(bundle, llm, classifier, k=1)
    wiki.cfg.answer_refute = True
    store = wiki.store
    source = {"resource": "https://example.com/a", "title": "Heater"}
    body = "The heater was bought.\n\n## Later\n\nNobody came all week."
    note = store.write_note(store.load(), title="Heater", summary="About the heater.", body=body, tags=[], source=source)
    if count == 2:
        later = {"resource": "https://example.com/b", "title": "Week"}
        store.update_note(note, title="Heater", summary="About the heater.", body=body, tags=[], source=later)
    classifier.noul_scores["retrieve_note"] = {'note titled "Heater"': 0.95}
    classifier.noul_scores[CONFLICT_OP] = both(0.9, 0.0)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask("Was the heater bought?")

    assert answer.notes == ["heater.md"]
    assert (CONFLICT_OP in classifier.ops) == asked
    assert (OPEN_HINT in crow_answer_prompt(llm)) == asked


# -- the Researcher, CROW -----------------------------------------------------------------------------------------


def test_the_hint_goes_before_the_notes_when_the_notes_may_disagree(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    two_notes(classifier, constant(0.9))
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    prompt = crow_answer_prompt(llm)
    assert len(answer.notes) == 2
    assert prompt.count(REFUTED_HINT) == 1 and f"{HINTS_LEAD} {REFUTED_HINT}" in prompt
    assert prompt.endswith(f"Question: {ASKED}\n\n{WEIGH}")
    assert prompt.index("clearer.") < prompt.index(REFUTED_HINT) < prompt.index("<notes>")  # after the instructions, before the notes


@pytest.mark.parametrize("reasoning", [False, True])
@pytest.mark.parametrize("sources", [False, True])
def test_the_answer_options_wrap_in_one_order_whatever_is_on(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, reasoning: bool, sources: bool
) -> None:
    # ARRANGE: the 4 combinations of the answer's options, the notes disagreeing, one of them with a raw copy of a day
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    filler = " ".join(f"Line {i} of the ledger was checked." for i in range(80))
    text = f"{filler} Revenue is booked at the end of each month. {filler}"
    raw = wiki.store.save_raw(text, title="Ledger", resource=None, event_day="2022-01-24")
    body = "The revenue ledger. " + " ".join(f"Fact {i} of the ledger." for i in range(300))
    source = {"resource": raw, "title": "Ledger"}
    wiki.store.write_note(wiki.store.load(), title="Ledger", summary="About the ledger.", body=body, tags=[], source=source)
    wiki.cfg.answer_reasoning, wiki.cfg.answer_sources = reasoning, sources
    two_notes(classifier, constant(0.9))
    classifier.noul_scores["retrieve_note"]['note titled "Ledger"'] = 0.9  # read too: its passages take the room of its end
    llm.add(ANSWER, "Answer.")

    # ACT
    answer = wiki.ask(ASKED)

    # ASSERT: one hint before the notes, the question and then the instruction to weigh the notes (in place of that of
    # `answer_reasoning`), the passages under a note read
    prompt = crow_answer_prompt(llm)
    assert prompt.count(REFUTED_HINT) == 1
    assert Prompts().load(ANSWER_REASON).strip() not in prompt
    assert prompt.endswith(f"Question: {ASKED}\n\n{WEIGH}") and prompt.index(f"{HINTS_LEAD} {REFUTED_HINT}") < prompt.index("<notes>")
    label = "Source excerpt (2022-01-24):"
    assert (label in prompt) == sources
    if sources:
        under = prompt[: prompt.index(label)].rsplit("\n### ", 1)[1].split("\n", 1)[0]
        assert prompt.index("<notes>") < prompt.index(label) < prompt.index("</notes>") and under in answer.notes


def test_one_call_with_the_op_the_statement_and_the_state(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    two_notes(classifier, constant(0.9))
    llm.add(ANSWER, "Answer.")

    wiki.ask(ASKED)

    calls = [c for c in classifier.calls if c[0] == CONFLICT_OP]
    assert len(calls) == 1
    _, state, questions = calls[0]
    assert state.startswith(f"Question: {ASKED}\n\n### Note: ")
    assert state.count("### Note: ") == 2
    assert [q["instructions"] for q in questions.values()] == [CONFLICT, CONTRADICTED]


@pytest.mark.parametrize(
    ("score", "hint"),
    [
        (0.9, REFUTED_HINT),
        (REFUTED_SURE + 0.01, REFUTED_HINT),
        (REFUTED_SURE, REFUTED_UNSURE_HINT),
        (REFUTED_MIN + 0.01, REFUTED_UNSURE_HINT),
    ],
)
def test_the_hint_follows_the_score(bundle: Path, llm: FakeLLM, classifier: FakeClassifier, score: float, hint: str) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    two_notes(classifier, constant(0.0), score)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    prompt = crow_answer_prompt(llm)
    assert [h for h in (OPEN_HINT, REFUTED_HINT, REFUTED_UNSURE_HINT) if h in prompt] == [hint]
    assert prompt.count(SIDES_LEAD) == 1 and prompt.endswith(f"Question: {ASKED}\n\n{WEIGH}")
    assert next(d for d in answer.decisions if d.step == "conflict").choice == "excluded"
    refute = next(d for d in answer.decisions if d.step == "refute")
    assert refute.decider == "classifier" and refute.confidence == score and refute.scores[refute.choice] == score


@pytest.mark.parametrize("score", [REFUTED_MIN, 0.03, 0.0])
def test_under_the_threshold_the_prompt_is_that_of_the_option_off(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, score: float
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    two_notes(classifier, constant(0.9), score)  # the conflict question alone rules nothing out
    llm.add(ANSWER, "Answer.", "Answer.")

    answer = wiki.ask(ASKED)
    wiki.cfg.answer_refute = False
    wiki.ask(ASKED)

    on, off = answer_prompts(llm)
    assert on == off and EXCLUDED_HINT in on and SIDES_LEAD not in on
    assert next(d for d in answer.decisions if d.step == "conflict").choice == "excluded"


def test_conflict_decision_is_recorded_with_the_probability(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    two_notes(classifier, constant(0.8))
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    decisions = [d for d in answer.decisions if d.step == "conflict"]
    assert len(decisions) == 1
    assert decisions[0].decider == "classifier"
    assert decisions[0].choice == "excluded"
    assert decisions[0].confidence == 0.8
    assert not decisions[0].fallback


def test_hint_absent_with_one_note_read(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier, k=1)
    classifier.noul_scores[CONFLICT_OP] = constant(0.9)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert len(answer.notes) == 1
    assert CONFLICT_OP not in classifier.ops
    assert not hinted(crow_answer_prompt(llm))
    assert not any(d.step == "conflict" for d in answer.decisions)


def test_hint_absent_when_the_classifier_fails(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    two_notes(classifier, down)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    prompt = crow_answer_prompt(llm)
    assert not hinted(prompt)
    assert ASKED in prompt
    decision = next(d for d in answer.decisions if d.step == "conflict")
    assert decision.decider == "classifier"
    assert decision.choice == "error"
    assert decision.fallback


def test_the_question_is_unchanged_outside_the_answer_step(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    two_notes(classifier, constant(0.9))
    llm.add(ANSWER, "Answer.")

    wiki.ask(ASKED)

    assert all(not hinted(state) for op, state, _ in classifier.calls if op.startswith("retrieve"))
    assert all(not hinted(m["content"]) for op, msgs in llm.calls if op != ANSWER for m in msgs)


def test_hint_goes_after_the_history_hint_when_both_apply(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki, archived = priced_wiki(bundle, llm, classifier)
    retrieval(classifier, constant(0.9))
    classifier.noul_scores["retrieve_note"] = {f'note titled "{NOTE_TITLE}"': 0.9, 'note titled "Revenue policy"': 0.9}
    classifier.noul_scores[CONFLICT_OP] = both(0.9, 0.0)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(QUESTION)

    assert archived.lstrip("/") in answer.notes
    assert HISTORY_OP in classifier.ops
    prompt = answer_prompt(llm)
    assert f"{HINTS_LEAD} {HISTORY_HINT} {OPEN_HINT}" in prompt and prompt.endswith(f"Question: {QUESTION}")


def test_with_an_archived_version_read_no_two_texts_are_set_side_by_side(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki, _ = priced_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    retrieval(classifier, constant(0.9))
    classifier.noul_scores["retrieve_note"] = {f'note titled "{NOTE_TITLE}"': 0.9, 'note titled "Revenue policy"': 0.9}
    classifier.noul_scores[CONFLICT_OP] = constant(0.0)
    classifier.noul_scores[REFUTE_OP] = refuting(0.9)
    llm.add(ANSWER, "Answer.")

    wiki.ask(QUESTION)

    prompt = answer_prompt(llm)
    assert f"{HINTS_LEAD} {HISTORY_HINT}\n\n" in prompt and prompt.endswith(f"Question: {QUESTION}")
    assert not hinted(prompt) and SIDES_LEAD not in prompt


def test_history_hint_alone_when_there_is_no_conflict(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki, _ = priced_wiki(bundle, llm, classifier)
    retrieval(classifier, constant(0.9))
    classifier.noul_scores["retrieve_note"] = {f'note titled "{NOTE_TITLE}"': 0.9, 'note titled "Revenue policy"': 0.9}
    classifier.noul_scores[CONFLICT_OP] = constant(0.1)
    llm.add(ANSWER, "Answer.")

    wiki.ask(QUESTION)

    prompt = answer_prompt(llm)
    assert f"{HINTS_LEAD} {HISTORY_HINT}\n\n" in prompt and prompt.endswith(f"Question: {QUESTION}")
    assert not hinted(prompt)


# -- the two questions, and weighing before the answer ------------------------------------------------------------

REASONED = "<reasoning>One says monthly, one weekly: open.</reasoning>\n\nIt is open."


def answer_prompts(llm: FakeLLM) -> list[str]:
    return [messages[-1]["content"] for op, messages in llm.calls if op == ANSWER]


@pytest.mark.parametrize(
    ("disagree", "contradicted", "expected"),
    [
        (CONFLICT_MIN, CONTRADICTED_MIN, "none"),
        (0.41, 0.0, "open"),
        (0.9, 0.5, "open"),
        (0.45, 0.1, "excluded"),  # the difference is the margin, not above it
        (0.41, CONTRADICTED_MIN, "excluded"),
        (0.0, 0.36, "excluded"),
        (0.2, 0.9, "excluded"),
    ],
)
def test_the_contrast_of_two_probabilities(disagree: float, contradicted: float, expected: str) -> None:
    assert contrast(disagree, contradicted) == expected


@pytest.mark.parametrize(
    ("disagree", "contradicted", "kind", "expected"),
    [
        (0.5, 0.2, {"accounts": 0.8}, "open"),
        (0.5, 0.2, {"accounts": 0.2}, "excluded"),
        (0.5, 0.2, {"accounts": 0.8, "agree": 0.9}, "excluded"),
        (0.5, 0.2, {"accounts": 0.55, "ruled_out": 0.9, "changed": 0.9}, "open"),
        (0.5, 0.2, {"accounts": 0.55}, "excluded"),
        (0.9, 0.0, {}, "open"),  # a probability of 0 or 1 is taken as 0.01 or 0.99
        (1.0, 1.0, {}, "excluded"),
        (0.5, 0.5, {}, "excluded"),  # an answer that is missing counts nothing
        (CONFLICT_MIN, CONTRADICTED_MIN, {"accounts": 1.0}, "none"),  # how the notes stand opens nothing where none is seen
    ],
)
def test_the_contrast_with_how_the_notes_stand(
    disagree: float, contradicted: float, kind: dict[str, float], expected: str
) -> None:
    assert contrast(disagree, contradicted, kind) == expected


@pytest.mark.parametrize(
    ("kind", "one_voice", "expected"),
    [
        ({"accounts": 0.3, "changed": 0.7}, True, "excluded"),
        ({"accounts": 0.7, "changed": 0.3}, True, "open"),
        ({"accounts": 0.3, "changed": 0.7}, False, "open"),
        ({}, True, "open"),  # no answer on how they stand: as with more voices
    ],
)
def test_one_voice_on_more_days_is_a_change_unless_people_differ(
    kind: dict[str, float], one_voice: bool, expected: str
) -> None:
    assert contrast(0.99, 0.0, kind, one_voice=one_voice) == expected


def stands(classifier: FakeClassifier, **probabilities: float) -> None:
    classifier.add_choice(CONFLICT_OP, max(probabilities, key=probabilities.__getitem__), probabilities, 0.9)


@pytest.mark.parametrize("ahead", [True, False])
def test_with_answer_refute_one_request_also_asks_how_the_notes_stand(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, ahead: bool
) -> None:
    classifier.ahead = ahead  # False: asked after the notes are read
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    two_notes(classifier, both(0.5, 0.2), 0.9)  # by the difference alone "excluded"
    stands(classifier, agree=0.1, accounts=0.8, ruled_out=0.1, changed=0.0)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    op_sent = TOGETHER_OP if ahead else CONFLICT_OP
    (sent,) = [questions for op, _, questions in classifier.calls if op == op_sent]
    assert [k for k in sent if k in ("disagree", "contradicted", "kind")] == ["disagree", "contradicted", "kind"]
    assert (CONFLICT_OP in classifier.ops) != ahead
    decision = next(d for d in answer.decisions if d.step == "conflict")
    assert decision.choice == "open" and decision.confidence == 0.5
    assert decision.scores == {
        "disagree": 0.5, "contradicted": 0.2,
        "kind_agree": 0.1, "kind_accounts": 0.8, "kind_ruled_out": 0.1, "kind_changed": 0.0,
    }
    prompt = crow_answer_prompt(llm)
    assert OPEN_HINT in prompt and SIDES_LEAD not in prompt


@pytest.mark.parametrize("ahead", [True, False])
def test_an_unanswered_choice_is_an_error_and_the_answer_goes_on(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch, ahead: bool
) -> None:
    ask = classifier.ask

    def skips(state: str, questions: dict, *, op: str = "") -> dict:
        return {key: answer for key, answer in ask(state, questions, op=op).items() if key != "kind"}

    monkeypatch.setattr(classifier, "ask", skips)
    classifier.ahead = ahead
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    two_notes(classifier, constant(0.9), 0.9)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert answer.text == "Answer."
    assert [(d.choice, d.fallback) for d in answer.decisions if d.step == "conflict"] == [("error", True)]
    assert not hinted(crow_answer_prompt(llm))


def test_with_no_accounts_a_contrast_is_not_open(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    two_notes(classifier, both(0.9, 0.2))  # by the difference alone "open"
    stands(classifier, agree=0.1, accounts=0.0, ruled_out=0.9, changed=0.0)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert next(d for d in answer.decisions if d.step == "conflict").choice == "excluded"
    assert OPEN_HINT not in crow_answer_prompt(llm)


def test_without_answer_refute_the_request_has_the_two_questions(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    two_notes(classifier, both(0.5, 0.2))
    llm.add(ANSWER, "Answer.")

    wiki.ask(ASKED)

    assert [list(questions) for op, _, questions in classifier.calls if op == CONFLICT_OP] == [["disagree", "contradicted"]]


@pytest.mark.parametrize(
    ("disagree", "contradicted", "score", "choice", "hint"),
    [
        (0.9, 0.0, 0.9, "open", OPEN_HINT),
        (0.9, 0.0, 0.0, "open", OPEN_HINT),
        (0.0, 0.0, 0.9, "excluded", REFUTED_HINT),
        (0.2, 0.9, 0.0, "excluded", EXCLUDED_HINT),
        (0.0, 0.0, 0.0, "none", ""),
    ],
)
def test_one_request_gives_the_hint_of_the_case(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, disagree: float, contradicted: float,
    score: float, choice: str, hint: str,
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    two_notes(classifier, both(disagree, contradicted), score)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    prompt = crow_answer_prompt(llm)
    assert [h for h in (OPEN_HINT, EXCLUDED_HINT, REFUTED_HINT, REFUTED_UNSURE_HINT) if h in prompt] == ([hint] if hint else [])
    assert (SIDES_LEAD in prompt) == (hint == REFUTED_HINT)
    assert (WEIGH in prompt) == (choice == "excluded")
    assert classifier.ops.count(TOGETHER_OP) == 1
    assert not {CONFLICT_OP, REFUTE_OP, "retrieve_note"} & set(classifier.ops)
    decision = next(d for d in answer.decisions if d.step == "conflict")
    assert decision.choice == choice and decision.confidence == disagree
    even = {f"kind_{name}": 0.25 for name in ("agree", "accounts", "ruled_out", "changed")}
    assert decision.scores == {"disagree": disagree, "contradicted": contradicted, **even}


@pytest.mark.parametrize("reasoning", [False, True])
def test_an_open_contrast_is_answered_without_the_instruction(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, reasoning: bool
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_reasoning = reasoning
    two_notes(classifier, both(0.9, 0.0))
    llm.add(ANSWER, REASONED)

    answer = wiki.ask(ASKED)

    (prompt,) = answer_prompts(llm)
    assert WEIGH not in prompt
    assert (Prompts().load(ANSWER_REASON).strip() in prompt) == reasoning
    if not reasoning:  # as with no hint: the question ends the prompt and the reply is not cut
        assert prompt.endswith(f"Question: {ASKED}") and answer.text == REASONED
    else:
        assert answer.text == "It is open."


def test_without_a_hint_the_prompt_is_that_of_no_question(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    two_notes(classifier, constant(0.0), 0.0)
    llm.add(ANSWER, "Answer.", "Answer.")

    wiki.ask(ASKED)
    wiki.cfg.answer_conflicts = False
    wiki.ask(ASKED)

    asked, not_asked = answer_prompts(llm)
    assert asked == not_asked


def test_with_the_hint_the_reasoning_is_not_given(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    two_notes(classifier, constant(0.9))
    llm.add(ANSWER, REASONED)

    answer = wiki.ask(ASKED)

    assert answer.text == "It is open."
    assert crow_answer_prompt(llm).endswith(f"\n\n{WEIGH}")
    assert not any(d.step == "answer_reasoning" for d in answer.decisions)


def test_a_reply_that_is_all_reasoning_is_asked_again_without_the_instruction(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    two_notes(classifier, constant(0.9))
    llm.add(ANSWER, "<reasoning>cut before it closed", "Monthly or weekly.")

    answer = wiki.ask(ASKED)

    first, second = answer_prompts(llm)
    assert first == f"{second}\n\n{WEIGH}" and REFUTED_HINT in second
    assert answer.text == "Monthly or weekly."
    assert [d.fallback for d in answer.decisions if d.step == "answer_reasoning"] == [True]


def test_with_answer_reasoning_the_instruction_takes_its_place_and_is_not_asked_again(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    wiki.cfg.answer_reasoning = True
    two_notes(classifier, constant(0.9))
    llm.add(ANSWER, "<reasoning>cut before it closed")

    answer = wiki.ask(ASKED)

    (prompt,) = answer_prompts(llm)
    assert prompt.endswith(f"\n\n{WEIGH}") and Prompts().load(ANSWER_REASON).strip() not in prompt
    assert answer.text == REASONING_ONLY


def test_a_custom_answer_step_gets_no_hint_about_two_texts_it_is_not_shown(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    asked: list[str] = []
    wiki.steps = replace(wiki.steps, answer=lambda ctx, question, notes: asked.append(question) or "<reasoning>mine")
    two_notes(classifier, constant(0.9))

    answer = wiki.ask(ASKED)

    assert asked == [f"{ASKED}\n\n{EXCLUDED_HINT}"] and answer.text == "<reasoning>mine"


def test_the_instruction_enters_the_hash_of_crow_with_the_hints_on(tmp_path: Path) -> None:
    (tmp_path / "researcher").mkdir()
    (tmp_path / "researcher" / "answer_weigh.md").write_text("Weigh.\n", encoding="utf-8")

    def changes(mode: str, **cfg: object) -> bool:
        config = WikiConfig(bundle=tmp_path / "wiki", mode=mode, **cfg)
        steps = CROW if mode == "crow" else CLASSIC
        return decision_hash(steps, config, Prompts(tmp_path)) != decision_hash(steps, config, Prompts())

    assert changes("crow")
    assert not changes("classic") and not changes("crow", answer_conflicts=False)


def test_a_note_that_is_its_only_source_names_its_author_and_drops_a_summary_it_says() -> None:
    text = "Revenue is booked weekly."
    source = {"resource": "/raw/a.md", "hash": content_hash(text), "author": 'Dr. A. "Ann"  <Ruiz>'}
    frontmatter = {"title": "A", "description": "Revenue is  booked weekly.", "sources": [source]}
    said = Note(path=Path("a.md"), rel="a.md", frontmatter=frontmatter, body=text)
    other = replace(said, frontmatter={**frontmatter, "description": "About revenue."})

    read = reading.dated(said, lambda raw: "2024-03-01")
    (short, kept) = reading.unrepeated([read, reading.dated(other, lambda raw: "2024-03-01")])

    label = "Source excerpt (2024-03-01, Dr. A. 'Ann' ‹Ruiz>):"  # noqa: RUF001
    assert short.full_text() == f"Title: A\n\n{label}\n\n{text}"
    assert kept.full_text() == f"Title: A\nSummary: About revenue.\n\n{label}\n\n{text}"
    assert said.full_text() == f"Title: A\nSummary: Revenue is  booked weekly.\n\n{text}"  # the note is untouched
    longer = replace(said, body="Revenue is booked weekly, as agreed.")  # the full stop of the summary does not count
    assert "Summary:" not in reading.unrepeated([longer])[0].full_text()
    two = [read, make_note("B", "Revenue is booked monthly.")]
    assert f"- 2024-03-01, Dr. A. 'Ann' ‹Ruiz>: [a.md] says \"{text}\"" in voices("How is revenue booked?", two)  # noqa: RUF001


# -- classic ------------------------------------------------------------------------------------------------------


def test_classic_mode_makes_no_call_and_adds_no_hint(bundle: Path, llm: FakeLLM) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm)
    wiki.init()
    top, _ = wiki.store.create_folder(wiki.store.load(), "finance", "Everything about finance.")
    add_note(wiki, top, "Revenue policy", "Revenue is booked monthly.")
    add_note(wiki, top, "Revenue rules", "Revenue is booked weekly.")
    llm.add(
        "researcher/navigate",
        {"open": ["finance"]},
        {"select": ["finance/revenue-policy.md", "finance/revenue-rules.md"], "done": True},
    ).add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert len(answer.notes) == 2
    prompt = crow_answer_prompt(llm)
    assert not hinted(prompt) and "<reasoning>" not in prompt
    assert ASKED in prompt
    assert not any(d.step == "conflict" for d in answer.decisions)
