# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`answer_sources`: on by default, the answer reads passages of the sources of the wiki's notes too (`reading.with_passages`), under
the note that cites each, in no more characters than the notes alone; off, the notes alone, and the decision hash says it.
Fake models only."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from itertools import pairwise
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.agents import reading
from llmw2.agents.prompts import Prompts
from llmw2.agents.steps import CROW, decision_hash
from llmw2.bundle.tree import Note
from llmw2.config import CrowConfig
from tests.wiki.fakes import FakeClassifier, FakeLLM

ANSWER = "researcher/answer"
QUESTION = "Where did the zebra team meet?"
FILLER = " ".join(f"Item {i} of the widget plan was reviewed and kept as it was." for i in range(60))
PLACE = "The zebra team met in the harbour office in Lisbon, with the widget plan on the table."
DAY = "2022-01-24"


def raw_note(wiki: Wiki, title: str, body: str, raw_text: str, **dated: str) -> str:
    """A note at the root whose source is a raw copy; returns the note's path."""
    raw = wiki.store.save_raw(raw_text, title=f"{title} source", resource=None, **dated)
    note = wiki.store.write_note(
        wiki.store.load(), title=title, summary=f"About {title.lower()}.", body=body, tags=[], source={"resource": raw, "title": title}
    )
    return note.rel


def make_wiki(bundle: Path, llm: FakeLLM, classifier: FakeClassifier, place: str = PLACE, **cfg: object) -> tuple[Wiki, str, str]:
    """A CROW wiki that reads one note (`crow.k` 1): a long note on the zebra team, found first, and a launch log the search finds
    after it, whose source says where the team met."""
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=1, rerank=False), **cfg), llm=llm, classifier=classifier)
    wiki.init()
    team = raw_note(wiki, "Zebra team", "The zebra team runs the widget launch. " * 3 + FILLER, "The zebra team was set up. " + FILLER)
    log = raw_note(wiki, "Launch log", "The launch log of the zebra team.", f"{FILLER} {place} {FILLER}", event_day=DAY)
    return wiki, team, log


def ask(wiki: Wiki, llm: FakeLLM, reply: str = "Answer.") -> tuple[str, object]:
    llm.calls.clear()
    llm.add(ANSWER, reply)
    answer = wiki.ask(QUESTION)
    return next(msgs[-1]["content"] for op, msgs in llm.calls if op == ANSWER), answer


def test_off_the_answer_reads_the_notes_alone(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki, team, _ = make_wiki(bundle, llm, classifier, answer_sources=False)
    prompt, answer = ask(wiki, llm)
    note = wiki.store.note_at(team)
    assert note is not None
    assert prompt == reading.QuestionLast(Prompts()).render(ANSWER, question=QUESTION, notes=f"### {team}\n\n{note.full_text()}")
    assert answer.notes == [team]  # type: ignore[attr-defined]
    assert "answer_sources" not in [d.step for d in answer.decisions]  # type: ignore[attr-defined]
    wiki.close()


def test_on_by_default_the_decision_hash_is_the_one_of_a_config_that_does_not_set_it(tmp_path: Path) -> None:
    def hash_of(**cfg: object) -> str:
        return decision_hash(CROW, WikiConfig(bundle=tmp_path, **cfg), Prompts())

    assert WikiConfig(bundle=tmp_path).answer_sources is True
    assert hash_of(answer_sources=True) == hash_of()
    assert hash_of(answer_sources=False) != hash_of()


@pytest.mark.parametrize("value", ["0", "false", "no", "off"])
def test_the_switch_is_turned_off_from_the_environment(tmp_path: Path, value: str) -> None:
    env = {"OKF_BUNDLE": str(tmp_path / "wiki")}
    assert WikiConfig.from_env(env).answer_sources is True
    assert WikiConfig.from_env({**env, "OKF_ANSWER_SOURCES": value}).answer_sources is False
    assert WikiConfig.from_env({**env, "OKF_ANSWER_SOURCES": "1"}).answer_sources is True


def test_on_a_passage_of_a_source_of_a_note_found_is_read_in_no_more_characters(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    # ARRANGE: the same wiki, asked with the switch off and on (the default)
    off_wiki, team, log = make_wiki(bundle / "off", llm, classifier, answer_sources=False)
    off, _ = ask(off_wiki, llm)
    on_wiki, _, _ = make_wiki(bundle / "on", llm, classifier)

    # ACT: the reply cites the note the passage is read under
    on, answer = ask(on_wiki, llm, f"In the harbour office in Lisbon [{log}].")

    # ASSERT: the passage, under the title and summary of the note that cites its source, in no more characters than the note alone
    assert PLACE not in off and PLACE in on
    head = f"### {log}\n\nTitle: Launch log\nSummary: About launch log.\n\n{reading.PASSAGE_LABEL.format(day=DAY)}\n\n"
    assert head in on
    assert len(on) <= len(off)
    assert answer.notes == [team, log] and answer.citations == [log]  # type: ignore[attr-defined]
    assert "answer_sources" in [d.step for d in answer.decisions]  # type: ignore[attr-defined]
    off_wiki.close()
    on_wiki.close()


def test_the_words_a_note_says_are_not_lost_for_another_passage(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    # ARRANGE: two short notes, both read; the first says its source word for word, so no passage of that source is read
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    code = "The gate of the north garden opens with the code 8052."
    days = "The gate of the north garden opens with the code 4169 on working days. The garden closes at dusk; the keeper lives next door."
    raw_note(wiki, "Gate of the north garden", f"# Overview\n\n{code}", code)
    text = "# Overview\n\nOn working days the code of the north garden gate is 4169.\n\n# Details\n\nThe garden closes at dusk."
    raw_note(wiki, "Gate on working days", text, days)
    llm.add(ANSWER, "Answer.")

    # ACT
    answer = wiki.ask("With which code does the gate of the north garden open?")

    # ASSERT: the answer reads both notes, and the code of each
    prompt = next(msgs[-1]["content"] for op, msgs in llm.calls if op == ANSWER)
    assert len(answer.notes) == 2 and "4169" in prompt
    assert "8052" in prompt
    wiki.close()


def test_a_passage_of_a_source_with_no_day_says_none() -> None:
    near = note("a.md", " ".join(f"Fact {j} of the plan." for j in range(400)))
    copy = reading.Copy("/raw/a.md", f"{FILLER} The plan was signed in Lisbon last Friday. {FILLER}", near)
    given, count = reading.with_passages("Where was the plan signed?", [near], 30_000, [copy], lambda raw: None)
    text = given[0].full_text()
    assert count > 0 and f"{reading.PASSAGE_UNDATED}\n\n" in text and "Source excerpt (" not in text
    assert "last Friday (" not in text  # with no day, no date is written


# -- reading.with_passages ----------------------------------------------------------------------------------------------------------


def note(rel: str, body: str) -> Note:
    return Note(path=Path(rel), rel=rel, frontmatter={"title": rel[:-3], "description": f"About {rel}."}, body=body)


def test_windows_are_whole_lines_and_cover_the_text() -> None:
    lines = [f"Speaker {i % 2}: line {i} of the talk, with a few more words." for i in range(60)]
    text = "\n".join(lines) + "\n"
    out = reading.windows(text)
    assert all(len(p) <= reading.PASSAGE and set(p.split("\n")) <= set(lines) for _, p in out)  # whole lines, line breaks kept
    assert out[0][1].startswith(lines[0]) and out[-1][1].endswith(lines[-1])
    assert all(any(line in p.split("\n") for _, p in out) for line in lines)  # every line is in a passage
    assert all(b - a <= reading.PASSAGE_STEP + len(lines[0]) for (a, _), (b, _) in pairwise(out))
    assert reading.windows("short text") == [(0, "short text")] and reading.windows("") == []


def test_a_long_line_is_split_at_the_end_of_a_sentence() -> None:
    sentence = "The harbour office opened at nine and closed at five. "
    out = reading.windows(sentence * 30)
    assert all(len(p) <= reading.PASSAGE for _, p in out)
    assert all(p.endswith(".") for _, p in out)  # each part ends where a sentence does
    assert " ".join(" ".join(p for _, p in out).split()).count("The harbour office") >= 30


def test_best_passages_leave_out_overlaps_and_what_the_note_says() -> None:
    said = "The harbour office is in Lisbon."
    near = note("a.md", said)
    copy = reading.Copy("/raw/a.md", f"{said} {FILLER} The harbour opens at nine. {FILLER}", near)
    out = reading.best_passages("When does the harbour open?", [copy], 6_000)
    spans = [(s, s + len(t)) for _, s, t in out]
    assert out and all(b[0] >= a[1] or a[0] >= b[1] for i, a in enumerate(spans) for b in spans[i + 1 :])  # none overlap
    assert any("The harbour opens at nine." in t for _, _, t in out) and sum(len(t) for _, _, t in out) <= 6_000
    alone = reading.Copy("/raw/b.md", said, note("b.md", said))
    assert reading.best_passages("harbour", [alone], 6_000) == []  # the note says it word for word
    assert reading.best_passages("nothing in common", [copy], 6_000) == []


def test_best_passages_rank_by_words_alone() -> None:
    # ARRANGE: the passage that matches best by words is of the fourth copy; the second best, of the first
    best = "The plan was signed."
    good = "The plan was signed in the end, after a long meeting of the board in the hall of the town."
    texts = [good, "Nothing here.", "Nothing there.", best]
    copies = [reading.Copy(f"/raw/{i}.md", t, note(f"n{i}.md", "Other.")) for i, t in enumerate(texts)]

    # ACT
    out = reading.best_passages("Where was the plan signed?", copies, 6_000)

    # ASSERT: the order of the copies (that of the notes found, then of the wiki) does not lift a passage over a better one
    assert [c.raw for c, _, _ in out] == ["/raw/3.md", "/raw/0.md"]


def test_best_passages_are_no_more_than_most_passages() -> None:
    copies = [reading.Copy(f"/raw/{i}.md", "The plan was signed.", note(f"n{i}.md", "Other.")) for i in range(50)]
    assert len(reading.best_passages("Where was the plan signed?", copies, 100_000)) == reading.MOST_PASSAGES


@pytest.mark.parametrize("sizes", [[4_000] * 8, [300, 300], [20_000], [1_000, 9_000, 2_000]])
@pytest.mark.parametrize("room", [14_000, 30_000, 100_000])
def test_with_passages_is_never_longer_than_the_notes_alone(sizes: list[int], room: int) -> None:
    notes = [note(f"n{i}.md", " ".join(f"Fact {i}.{j} of the plan." for j in range(size // 20))) for i, size in enumerate(sizes)]
    copies = [reading.Copy(f"/raw/{i}.md", f"{FILLER} The plan was signed in Lisbon. {FILLER}", n) for i, n in enumerate(notes)]
    alone = reading.within(QUESTION, notes, room)
    given, count = reading.with_passages("Where was the plan signed?", notes, room, copies, lambda raw: None)
    assert sum(reading.room_of(n) for n in given) <= sum(reading.room_of(n) for n in alone)
    if count:  # nor more pieces, about the tokens: a source's raw text takes more a character than a note
        assert sum(reading.pieces_of(n) for n in given) <= sum(reading.pieces_of(n) for n in alone)
    assert count <= reading.PASSAGES
    if room == 100_000 and sum(sizes) > 5_000:  # the notes all fit: the passages take the place of the end of the last ones
        assert count > 0
    if count:
        assert "The plan was signed in Lisbon." in "\n".join(n.full_text() for n in given)
    plain, none = reading.with_passages(QUESTION, notes, room, [], lambda raw: None)
    assert none == 0 and [n.full_text() for n in plain] == [n.full_text() for n in alone]


@pytest.mark.parametrize("size", [40, 400, 4_000])
@pytest.mark.parametrize("at", [0, 0.5, 1])
def test_a_note_keeps_the_words_a_passage_was_left_out_for(size: int, at: float) -> None:
    # ARRANGE: six notes, the last of which says a passage of its source word for word; the sources of the others say more than they do
    said = "The plan was signed in Lisbon by the zebra team."
    parts = [f"Item {j} of the widget list was kept." for j in range(size // 40)]
    parts.insert(int(at * len(parts)), said)
    notes = [note(f"n{i}.md", " ".join(f"Fact {i}.{j} of the plan." for j in range(size // 20))) for i in range(5)]
    notes.append(note("said.md", "\n\n".join(parts)))
    copies = [reading.Copy(f"/raw/{i}.md", f"{FILLER} The plan was signed on day {i}. {FILLER}", n) for i, n in enumerate(notes[:5])]
    copies.append(reading.Copy("/raw/said.md", said, notes[5]))

    # ACT
    given, count = reading.with_passages("Where was the plan signed?", notes, 60_000, copies, lambda raw: None)

    # ASSERT: its words are there, in no more characters than the notes alone; on notes long enough passages of the others are read too
    assert said in "\n".join(n.full_text() for n in given)
    assert sum(reading.room_of(n) for n in given) <= sum(reading.room_of(n) for n in reading.within(QUESTION, notes, 60_000))
    assert count > 0 or size < 4_000


def test_pieces_are_words_and_marks() -> None:
    assert reading.pieces("") == 0
    assert reading.pieces("The plan, signed (2023-07-15)!") == 17  # The plan , signed ( : 6 words and marks; 8 digits; - - ) ! : 3
    assert reading.pieces("2023") == 4 and reading.pieces("abc123") == 4 and reading.pieces("e-mail_x") == 3
    assert reading.pieces_of(note("a/b-c.md", "Body.")) == reading.pieces("### a/b-c.md\n\n" + note("a/b-c.md", "Body.").full_text())


@pytest.mark.parametrize("instructions", [0, 120, 400])
def test_the_instructions_added_are_paid_by_the_passages(instructions: int) -> None:
    # ARRANGE: notes, and the instructions an option adds to the answer's prompt elsewhere
    notes = [note(f"n{i}.md", " ".join(f"Fact {i}.{j} of the plan, agreed last Friday." for j in range(200))) for i in range(6)]
    copies = [reading.Copy(f"/raw/{i}.md", f"{FILLER} The plan was signed in Lisbon. {FILLER}", n) for i, n in enumerate(notes)]
    room = 30_000

    # ACT
    question = "Where was the plan signed?"
    given, count = reading.with_passages(question, notes, room, copies, lambda raw: None, instructions=instructions)

    # ASSERT: passages are read, in no more pieces than the notes as they were less the instructions added
    assert count > 0
    as_found = sum(reading.pieces_of(n) for n in reading.within(QUESTION, notes, room))
    assert sum(reading.pieces_of(n) for n in given) <= as_found - instructions
    assert sum(reading.room_of(n) for n in given) <= sum(reading.room_of(n) for n in reading.within(QUESTION, notes, room))


# -- the first note found, read without its latest source ------------------------------------------------------------------------------

ASKS = "How quickly must the lift be attended?"
EARLIER = "The lift must be attended within four hours."
NOW = "The response time is now one hour."
ELSEWHERE = "Clause 5 is deleted and replaced."  # the latest source, with no word of the question


def cited(n: Note, *raws: str) -> Note:
    n.frontmatter["sources"] = [{"resource": raw} for raw in raws]
    return n


def first_and_others(sources: int = 2, others: int = 2, latest: str = ELSEWHERE) -> tuple[list[Note], list[reading.Copy]]:
    """A first note, the longest, that says NOW near its end and cites `sources` raw copies (/raw/0.md the earliest), and others."""
    items = [f"Item {j} of the contract stands." for j in range(160)]
    body = " ".join([*items[:130], NOW, *items[130:]])
    first = cited(note("first.md", body), *(f"/raw/{i}.md" for i in range(sources)))
    rest = [note(f"n{i}.md", " ".join(f"Fact {i}.{j} of the plan." for j in range(100))) for i in range(others)]
    copies = [reading.Copy("/raw/0.md", f"{FILLER}\n{EARLIER}\n{FILLER}", first)]
    copies += [reading.Copy(f"/raw/{i}.md", latest, first) for i in range(1, sources)]
    for i, n in enumerate(rest):
        n.frontmatter["sources"] = [{"resource": f"/raw/n{i}.md"}]
        copies.append(reading.Copy(f"/raw/n{i}.md", f"{FILLER} The lift in block {i} was painted. {FILLER}", n))
    return [first, *rest], copies


def composed(notes: list[Note], copies: list[reading.Copy], days: dict[str, str] | None = None, room: int = 60_000) -> list[str]:
    given, _ = reading.with_passages(ASKS, notes, room, copies, (days or {}).get)
    return [n.full_text() for n in given]


def as_before(notes: list[Note], copies: list[reading.Copy], days: dict[str, str] | None = None, room: int = 60_000) -> list[str]:
    """What is composed when the notes cite no sources, so that nothing tells which is the latest."""
    kept = [n.frontmatter.pop("sources", None) for n in notes]
    try:
        return composed(notes, copies, days, room)
    finally:
        for n, sources in zip(notes, kept, strict=True):
            n.frontmatter["sources"] = sources or []


@pytest.mark.parametrize(
    ("sources", "latest", "days"),
    [
        (2, ELSEWHERE, {}),  # the latest source shares no word with the question
        (2, NOW, {}),  # the latest source's words are in the note, so no passage of it is taken
        (3, ELSEWHERE, {"/raw/0.md": "2026-01-01", "/raw/1.md": "2026-02-01", "/raw/2.md": "2026-03-01"}),
        (2, ELSEWHERE, {"/raw/0.md": "2026-01-01"}),  # a day is missing: the order cited
    ],
)
def test_the_first_note_found_is_read_whole_when_only_an_earlier_source_of_it_is_quoted(
    sources: int, latest: str, days: dict[str, str]
) -> None:
    notes, copies = first_and_others(sources, latest=latest)

    given = composed(notes, copies, days)

    assert NOW in given[0] and EARLIER in given[0]  # the note whole, the passage of the earlier source still there
    assert NOW not in as_before(notes, copies, days)[0]
    alone = reading.within(ASKS, notes, 60_000)
    assert sum(len(f"### {n.rel}\n\n{text}\n\n") for n, text in zip(notes, given, strict=False)) <= sum(map(reading.room_of, alone))


@pytest.mark.parametrize(
    "case", ["the day says the first cited is the latest", "not first", "does not fit", "many sources", "latest read", "whole"]
)
def test_the_first_note_rule_changes_nothing_elsewhere(case: str) -> None:
    notes, copies = first_and_others(20 if case == "many sources" else 2, others=0 if case in ("does not fit", "many sources") else 2)
    days, room = {}, 60_000
    if case.startswith("the day"):
        days = {"/raw/0.md": "2026-03-01", "/raw/1.md": "2026-01-01"}
    elif case == "not first":
        notes = [*notes[1:], notes[0]]
    elif case == "latest read":
        copies[1].text = "The lift is attended at once."
    elif case == "whole":
        notes, copies = first_and_others(others=0)
        notes.append(note("long.md", " ".join(f"Fact {j} of the plan." for j in range(1_000))))

    assert composed(notes, copies, days, room) == as_before(notes, copies, days, room)
