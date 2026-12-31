# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""With `answer_refute`, what is shown of a note (`conflicts.told`), the one request about the notes found (`conflicts.together`,
`ask/together`) and what the answer takes from it."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from llmw2.agents import steps_crow
from llmw2.agents.conflicts import (
    CONTRADICTED,
    RAW_MOST,
    REFUTED_HINT,
    SIDES_LEAD,
    STANDING,
    STANDINGS,
    TEXT_CHARS,
    TEXTS_CONFLICT,
    TEXTS_CONTRADICTED,
    TEXTS_STANDING,
    together,
    told,
    trial,
)
from llmw2.bundle.document import OKFDocument
from llmw2.bundle.store import body_hash
from llmw2.bundle.tree import PENDING, Note
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_conflict_hint import CONFLICT_OP, REFUTE_OP, TOGETHER_OP, down, hinted, make_note
from tests.wiki.test_refute import ASKED, RULES_OUT, STATED, external, heater_wiki
from tests.wiki.test_researcher_crow import ANSWER, answer_prompt, make_wiki

QUESTION = "Who bought the greenhouse heater?"


def generated(body: str, *sources: dict[str, Any], title: str = "N") -> Note:
    """A note whose body is the one that was generated, with these sources."""
    frontmatter = {"title": title, "sources": list(sources), "generated": {"body_hash": body_hash(body)}}
    return Note(path=Path(f"{title}.md"), rel=f"{title}.md", frontmatter=frontmatter, body=body)


def no_raw(resource: str) -> str | None:
    return None


# -- what is shown of a note ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "label"),
    [
        ({"event_day": "2025-03-02", "author": "Ann  Lee"}, "(2025-03-02, Ann Lee) "),
        ({"event_at": "2025-03-02T10:00:00Z"}, "(2025-03-02) "),
        ({"author": "Ann Lee"}, "(Ann Lee) "),
        ({}, ""),
    ],
)
def test_the_passage_of_a_note_of_one_source_says_when_and_who(source: dict[str, str], label: str) -> None:
    note = generated("Paint was ordered.\n\nThe greenhouse heater was bought.", {"resource": "/raw/a.md", **source})

    said = told(QUESTION, note, no_raw)

    assert said.text == f"{label}The greenhouse heater was bought."
    assert said.plain == "The greenhouse heater was bought."


def test_a_note_of_more_sources_gives_the_words_of_each_oldest_first() -> None:
    sources = [
        {"resource": f"/raw/{name}.md", **({"event_day": day} if day else {}), "author": name}
        for name, day in (("late", "2025-05-01"), ("undated", ""), ("early", "2025-01-01"), ("mid", "2025-02-01"), ("new", "2025-06-01"))
    ]
    raws = {s["resource"]: f"Nothing here.\n\nThe greenhouse heater, says {s['author']}." for s in sources}

    said = told(QUESTION, generated("The body.\n\nMore of it.", *sources), raws.get)

    assert said.text.split("\n\n") == [  # the latest four: the source with no day, the first by day, is left out
        "(2025-01-01, early) The greenhouse heater, says early.",
        "(2025-02-01, mid) The greenhouse heater, says mid.",
        "(2025-05-01, late) The greenhouse heater, says late.",
        "(2025-06-01, new) The greenhouse heater, says new.",
    ]
    assert said.plain.split("\n\n")[-1] == "The greenhouse heater, says new."


def test_long_words_share_the_room_and_the_latest_stays_in_what_is_quoted() -> None:
    sources = [{"resource": f"/raw/{i}.md", "event_day": f"2025-0{i}-01"} for i in range(1, 5)]
    raws = {s["resource"]: f"Source {i} " + "heater " * 200 for i, s in enumerate(sources)}

    said = told(QUESTION, generated("Body.", *sources), raws.get)

    assert len(said.text) <= 900 + 4 * len("(2025-01-01) ")
    assert len(said.plain) <= TEXT_CHARS and "Source 3" in said.plain


def test_a_raw_copy_that_cannot_be_read_is_left_out_and_with_none_the_body_is_shown() -> None:
    body = "## One\n\nThe greenhouse heater was bought.\n\n## Two\n\nNobody came."
    note = generated(body, {"resource": "/raw/a.md", "event_day": "2025-01-01"}, {"resource": "/raw/b.md", "event_day": "2025-02-01"})

    assert told(QUESTION, note, {"/raw/b.md": "Heater, they say."}.get).text == "(2025-02-01) Heater, they say."
    assert told(QUESTION, note, no_raw).text == "The greenhouse heater was bought.\n\nNobody came."


def test_a_note_edited_by_hand_shows_its_body() -> None:
    note = generated("Old body.", {"resource": "/raw/a.md", "event_day": "2025-01-01"}, {"resource": "/raw/b.md"})
    edited = replace(note, body="The greenhouse heater was returned.")

    def unread(resource: str) -> str | None:
        raise AssertionError(resource)

    assert told(QUESTION, edited, unread).text == "The greenhouse heater was returned."


def test_the_raw_copies_are_read_inside_raw_only_redacted_and_once(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    raw = bundle / "raw"
    raw.mkdir(exist_ok=True)
    (raw / "a.md").write_text("The heater is SECRET.\n", encoding="utf-8")
    (raw / "big.md").write_text("x" * (RAW_MOST + 1), encoding="utf-8")
    (raw / "bin.md").write_bytes(b"\xff\xfe\x00")
    (bundle / "outside.md").write_text("Outside.", encoding="utf-8")
    researcher = wiki.researcher()
    researcher.redact = lambda text: text.replace("SECRET", "[x]")

    assert researcher._raw_text("/raw/a.md") == "The heater is [x].\n"
    (raw / "a.md").unlink()
    assert researcher._raw_text("/raw/a.md") == "The heater is [x].\n"  # read once an answer
    for resource in ("/raw/big.md", "/raw/bin.md", "/raw/gone.md", "/raw/../outside.md", "/outside.md", "https://x/a", ""):
        assert researcher._raw_text(resource) is None, resource


# -- the request ---------------------------------------------------------------------------------------------------


def test_the_texts_and_the_questions_of_the_one_request() -> None:
    old = make_note("Old", RULES_OUT)
    old = replace(old, frontmatter={"title": "Old", "changed_by": [{"note": "n.md", "type": "replaces", "title": "N", "on": "2025-02-01"}]})
    page = external("Page", RULES_OUT)
    head = make_note("Heater", f"{STATED} The roof was fine. The door was green. The bill was lost.\n\nThe bill never came.")
    lunch, more = make_note("Lunch", "Lunch is served at noon."), make_note("Marlow", f"Other words.\n\n{RULES_OUT}")
    found = [page, head, old, lunch]
    made = trial(ASKED, found, lambda words, k: [more])
    assert made is not None

    one = together(ASKED, found, made, no_raw)

    titles = [line.split(": ", 1)[1] for line in one.state.splitlines() if line.startswith("### Text ")]
    assert titles == ["Heater", "Page", "Old", "Lunch", "Marlow", "Heater (another part)"]
    assert one.state.startswith(f"Question: {ASKED}\n\nThe statement (from Text 1):\n- {STATED}\n")
    assert f"### Text 5: Marlow\n{RULES_OUT}" in one.state  # an added note: by the words of the statement
    assert one.helps == {"r0": "Heater.md", "r1": "Page.md", "r2": "Old.md", "r3": "Lunch.md"}
    assert list(one.nouls) == ["r0", "r1", "r2", "r3", "disagree", "contradicted", "a3", "b3", "a4", "b4", "a5", "b5"]
    assert one.nouls["r1"] == "Text 2 helps answer the question."
    assert (one.nouls["disagree"], one.nouls["contradicted"]) == (TEXTS_CONFLICT, TEXTS_CONTRADICTED)
    assert one.choices == {"kind": (TEXTS_STANDING, STANDINGS)}


def test_the_words_of_the_questions() -> None:
    assert TEXTS_CONFLICT == (
        "The texts do not all agree on the answer to the question: at least one gives a value that another contradicts."
    )
    assert CONTRADICTED.replace("One note", "One text").replace("another note", "another text") == TEXTS_CONTRADICTED
    assert TEXTS_CONTRADICTED.startswith("One text,") and "another text impossible" in TEXTS_CONTRADICTED
    assert TEXTS_STANDING == STANDING.replace("the notes", "the texts") != STANDING


def test_without_a_statement_nothing_is_set_against_it() -> None:
    one = together(ASKED, [make_note("A", "Heater."), make_note("B", "Bought.")], None, no_raw)

    assert "The statement" not in one.state and list(one.nouls) == ["r0", "r1", "disagree", "contradicted"]
    probabilities = dict.fromkeys(one.nouls, 0.5)
    assert one.judge(probabilities, {"agree": 1.0}) == (
        {"A.md": 0.5, "B.md": 0.5}, {"disagree": 0.5, "contradicted": 0.5, "kind_agree": 1.0}, None,
    )


@pytest.mark.parametrize("own", [False, True])
def test_the_text_that_refutes_is_quoted_as_shown_without_its_label(own: bool) -> None:
    head = make_note("Heater", f"{STATED} The roof was fine. The door was green.\n\n{RULES_OUT}")
    other = generated("Marlow is shut.", {"resource": "/raw/a.md", "event_day": "2025-01-01"}, title="Marlow")
    made = trial(ASKED, [head, other], None)
    assert made is not None
    one = together(ASKED, [head, other], made, no_raw)
    best = "a2" if own else "a1"

    _, _, refutation = one.judge({k: 0.9 if k == best else 0.0 for k in one.nouls}, {})

    assert refutation is not None and refutation.score == 0.9 and refutation.own == own
    assert refutation.by.rel == ("Heater.md" if own else "Marlow.md")
    assert refutation.text == (RULES_OUT if own else "Marlow is shut.")
    assert "(2025-01-01) Marlow is shut." in one.state


# -- in the answer -------------------------------------------------------------------------------------------------


def test_the_one_request_takes_the_place_of_three(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = heater_wiki(bundle, llm, classifier)
    classifier.noul_scores["retrieve_note"] = {'note titled "Marlow"': 0.99, 'note titled "Heater"': 0.5}
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert classifier.ops == [TOGETHER_OP]  # one sentence: nothing to pick from
    assert REFUTED_HINT in answer_prompt(llm) and SIDES_LEAD in answer_prompt(llm)
    (ranked,) = [d for d in answer.decisions if d.step == "retrieve_note"]
    assert ranked.choice.split(", ") == sorted(ranked.scores, key=lambda rel: -ranked.scores[rel])
    asked = [k for k in classifier.calls[0][2] if k.startswith("r")]
    assert ranked.scores["marlow.md"] == 0.99 and len(ranked.scores) == len(asked) - 1  # the first found stays first


def test_with_the_option_off_the_requests_are_those_of_before(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = heater_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = False
    llm.add(ANSWER, "Answer.")

    wiki.ask(ASKED)

    assert sorted(classifier.ops) == [CONFLICT_OP, "retrieve_note"]
    (state, questions) = next((s, q) for op, s, q in classifier.calls if op == CONFLICT_OP)
    assert list(questions) == ["disagree", "contradicted"] and "### Note: Heater\n" in state and "### Text" not in state


def test_an_error_of_the_one_request_keeps_the_order_and_asks_nothing_else(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = heater_wiki(bundle, llm, classifier)
    classifier.noul_scores[TOGETHER_OP] = down
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert answer.text == "Answer." and classifier.ops == [TOGETHER_OP]
    assert [(d.step, d.choice, d.fallback) for d in answer.decisions if d.step in ("retrieve_note", "conflict", "refute")] == [
        (step, "error", True) for step in ("retrieve_note", "conflict", "refute")
    ]
    assert not hinted(answer_prompt(llm)) and SIDES_LEAD not in answer_prompt(llm)


def test_a_request_over_the_size_limit_is_split_and_keeps_the_choice(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = heater_wiki(bundle, llm, classifier)
    classifier.most = 2
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    sent = [questions for op, _, questions in classifier.calls if op == TOGETHER_OP]
    assert len(sent) > 1 and sum("kind" in q for q in sent) == 1
    decision = next(d for d in answer.decisions if d.step == "conflict")
    assert decision.scores is not None and "kind_accounts" in decision.scores
    assert REFUTED_HINT in answer_prompt(llm)


@pytest.mark.parametrize("why", ["rerank_off", "client"])
def test_where_the_one_request_cannot_go_out_the_questions_are_asked_apart_with_the_notes_as_shown(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, why: str
) -> None:
    wiki = heater_wiki(bundle, llm, classifier)
    marlow = wiki.store.note_at("marlow.md")
    assert marlow is not None
    cited = marlow.frontmatter["sources"][0] | {"event_day": "2025-04-03", "author": "Ann"}
    marlow.path.write_text(OKFDocument(marlow.frontmatter | {"sources": [cited]}, marlow.body).serialize(), encoding="utf-8")
    if why == "rerank_off":
        wiki.cfg.crow.rerank = False
    else:
        classifier.ahead = False
    llm.add(ANSWER, "Answer.")

    wiki.ask(ASKED)

    assert TOGETHER_OP not in classifier.ops
    assert [op for op in classifier.ops if op.startswith("ask/")][:2] == [CONFLICT_OP, REFUTE_OP]
    state = next(state for op, state, _ in classifier.calls if op == CONFLICT_OP)
    assert f"### Note: Marlow\n(2025-04-03, Ann) {RULES_OUT}" in state


# -- one author, days, hashes --------------------------------------------------------------------------------------


def voiced(*notes: Note) -> bool:
    """Whether the one request on these notes, all of them helping, takes them for one author on more than one day."""
    one = together(ASKED, list(notes), None, no_raw)
    return "one_voice" in one.judge(dict.fromkeys(one.nouls, 0.9), {})[1]


def by(author: str, day: str, title: str) -> Note:
    return generated(f"{title} says the heater.", {"resource": "/raw/a.md", "author": author, "event_day": day}, title=title)


def test_one_author_on_two_days_is_one_voice() -> None:
    assert voiced(by("Ann", "2025-01-01", "A"), by("Ann", "2025-02-01", "B"))
    assert not voiced(by("Ann", "2025-01-01", "A"), by("Bob", "2025-02-01", "B"))


def test_a_helping_note_of_unknown_voice_keeps_one_voice_from_firing() -> None:
    two = by("Ann", "2025-01-01", "A"), by("Ann", "2025-02-01", "B")
    edited = replace(by("Ann", "2025-03-01", "C"), body="Rewritten by hand.")
    by_hand = replace(
        by("Ann", "2025-03-01", "D"),
        frontmatter={"title": "D", "sources": [{"resource": f"/raw/{i}.md", "author": "Ann"} for i in "ab"]},
    )

    for unknown in (make_note("None", "The heater."), edited, by_hand):
        assert not voiced(*two, unknown), unknown.rel


def test_a_source_with_no_day_is_not_another_day() -> None:
    assert not voiced(by("Ann", "2025-01-01", "A"), by("Ann", "", "B"))


def test_a_note_of_more_sources_with_no_hash_shows_its_body() -> None:
    sources = [{"resource": f"/raw/{i}.md", "event_day": "2025-01-01", "author": "Ann"} for i in "ab"]
    note = Note(path=Path("n.md"), rel="n.md", frontmatter={"title": "n", "sources": sources}, body="The heater was bought.")

    def unread(resource: str) -> str | None:
        raise AssertionError(resource)

    assert told(QUESTION, note, unread).text == "The heater was bought."


@pytest.mark.parametrize("rel", ["n.md", f"{PENDING}1"])
def test_a_note_of_one_source_with_no_hash_keeps_its_day_and_author(rel: str) -> None:
    source = {"resource": "/raw/a.md", "event_day": "2025-01-01", "author": "Ann"}
    note = Note(path=Path("n.md"), rel=rel, frontmatter={"title": "n", "sources": [source]}, body="The heater was bought.")

    assert told(QUESTION, note, no_raw).text == "(2025-01-01, Ann) The heater was bought."


def test_an_archived_version_after_the_notes_read_is_still_seen(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = heater_wiki(bundle, llm, classifier)
    wiki.cfg.revisions = "replace"
    wiki.cfg.crow.k = 2
    found = [make_note("A", STATED), make_note("B", RULES_OUT), make_note("C", STATED)]
    found[2].frontmatter["previous_version"] = "/archive/c.md"

    for refute in (False, True):
        wiki.cfg.answer_refute = refute
        researcher = wiki.researcher()
        researcher._shows = True
        assert researcher._conflict_ahead(found, 2) is None and researcher._ahead is None
    assert classifier.ops == []


@pytest.mark.parametrize("resource", ["/raw/a.md", "/raw//a.md", "/raw/a.md:s"])
def test_a_raw_copy_is_looked_at_only_when_it_is_of_the_bundle(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch, resource: str
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    (bundle / "raw").mkdir(exist_ok=True)
    (bundle / "raw" / "a.md").write_text("The heater.\n", encoding="utf-8")
    monkeypatch.setattr("llmw2.bundle.tree._WINDOWS", True)
    researcher = wiki.researcher()

    assert (researcher._raw_text(resource) is None) == (resource != "/raw/a.md")


def test_a_raw_copy_that_leads_outside_raw_is_not_read(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    (bundle / "raw").mkdir(exist_ok=True)
    (bundle / "raw" / "a.md").write_text("The heater.\n", encoding="utf-8")
    monkeypatch.setattr("llmw2.agents.researcher.inside", lambda root, path: False)  # a link: not every system lets a test make one

    assert wiki.researcher()._raw_text("/raw/a.md") is None


def test_an_error_of_the_redactor_is_not_swallowed(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    (bundle / "raw").mkdir(exist_ok=True)
    (bundle / "raw" / "a.md").write_text("The heater.\n", encoding="utf-8")
    researcher = wiki.researcher()

    def fails(text: str) -> str:
        raise ValueError("redactor")

    researcher.redact = fails

    with pytest.raises(ValueError, match="redactor"):
        researcher._raw_text("/raw/a.md")


def test_what_the_request_told_does_not_outlive_the_question(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = heater_wiki(bundle, llm, classifier)
    researcher = wiki.researcher()
    llm.add(ANSWER, "Answer.")

    researcher.ask(ASKED)

    assert researcher.ctx.helps is None


def test_without_the_one_request_two_notes_of_one_path_keep_each_its_score(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    ctx = wiki.researcher().ctx
    notes = [make_note("N", "First."), make_note("N", "Second.")]
    classifier.noul_scores["retrieve_note"] = lambda text: 0.9 if "Second." in text else 0.1

    assert [n.body for n in steps_crow._reordered(ctx, notes, "q")] == ["Second.", "First."]
    assert steps_crow._reordered(ctx, [], "q") == []
    assert (ctx.decisions[-1].choice, ctx.decisions[-1].fallback) == ("", False)


def test_the_one_request_shows_each_path_once_the_statement_first() -> None:
    head, other = make_note("Heater", STATED), make_note("Marlow", RULES_OUT)
    made = trial(ASKED, [head, other], None)

    one = together(ASKED, [other, head, other, head], made, no_raw)

    assert [line.split(": ", 1)[1] for line in one.state.splitlines() if line.startswith("### Text ")] == ["Heater", "Marlow"]
    assert one.helps == {"r0": "Heater.md", "r1": "Marlow.md"}


@pytest.mark.parametrize(
    "answered",
    [
        lambda answers: None,
        lambda answers: list(answers),
        lambda answers: {k: v for k, v in answers.items() if k != "kind"},
        lambda answers: {k: v for k, v in answers.items() if k != "r0"},
        lambda answers: dict.fromkeys(answers),
    ],
    ids=["none", "list", "no_kind", "no_key", "empty_answers"],
)
def test_a_malformed_answer_is_an_error_of_the_request(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch, answered: Any
) -> None:
    ask = classifier.ask
    monkeypatch.setattr(classifier, "ask", lambda state, questions, *, op="": answered(ask(state, questions, op=op)))
    wiki = heater_wiki(bundle, llm, classifier)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert answer.text == "Answer." and classifier.ops == [TOGETHER_OP]
    assert [d.choice for d in answer.decisions if d.step == "retrieve_note"] == ["error"]
    assert not hinted(answer_prompt(llm))


def test_a_request_too_large_is_not_sent_and_the_questions_are_asked_apart(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = heater_wiki(bundle, llm, classifier)
    classifier.request_chars = 100
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert TOGETHER_OP not in classifier.ops and {"retrieve_note", CONFLICT_OP, REFUTE_OP} <= set(classifier.ops)
    assert REFUTED_HINT in answer_prompt(llm) and SIDES_LEAD in answer_prompt(llm)
    assert not any(d.fallback for d in answer.decisions if d.step in ("retrieve_note", "conflict", "refute"))
