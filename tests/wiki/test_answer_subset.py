# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`answer_sources`: the sources a question names as a set, by a date or as a single source (`subset.named`), get a passage each
before the passages ranked by their words. Fake models only."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from datetime import date
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.agents import reading, subset
from llmw2.bundle.tree import Note
from llmw2.config import CrowConfig
from llmw2.passageindex import PassageIndex
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_answer_sources import ANSWER, FILLER, raw_note


@pytest.mark.parametrize(
    ("question", "named"),
    [
        ("What was signed in 1998?", [(date(1998, 1, 1), date(1998, 12, 31))]),
        ("What was signed in March 2023?", [(date(2023, 3, 1), date(2023, 3, 31))]),
        ("What was signed in December 2023?", [(date(2023, 12, 1), date(2023, 12, 31))]),
        ("What was signed on 2023-05-18?", [(date(2023, 5, 18), date(2023, 5, 18))]),
        ("What was signed on 18 May, 2023?", [(date(2023, 5, 18), date(2023, 5, 18))]),
        ("What was signed on Sept. 3rd, 2023?", [(date(2023, 9, 3), date(2023, 9, 3))]),
        ("What was signed between March 3, 2023 and May 5, 2023?", [(date(2023, 3, 3), date(2023, 5, 5))]),
        ("What was signed from March to May 2023?", [(date(2023, 3, 1), date(2023, 5, 31))]),
        ("What was signed on February 30, 2023?", [(date(2023, 1, 1), date(2023, 12, 31))]),  # no such day: the year alone
        ("What was signed last week?", []),
    ],
)
def test_the_periods_a_question_names(question: str, named: list[tuple[date, date]]) -> None:
    assert subset.periods(question) == named


def test_the_fields_are_those_at_the_head_of_a_source() -> None:
    text = "---\ntitle: x\n---\nReport on the port\nSource: Harbour Gazette\nType: Annual report\nPublished: 2023-05-18\n\nBody: words."
    assert subset.fields(text) == {"source": "Harbour Gazette", "type": "Annual report"}  # a date is no field
    assert subset.fields("Title\nLink: https://example.org/a\nAuthor: " + "word " * 9) == {}  # an address, a sentence
    assert subset.fields("Plain text first.\nAnd more.\nAnd more.\nThen: a field too late") == {}  # past the head


def test_a_key_that_starts_many_lines_of_the_head_is_a_speaker_not_a_field() -> None:
    dialogue = "Talk of two friends.\nSam: Hi Evan!\nEvan: Hi Sam.\nSam: Any news?\nEvan: None."
    assert subset.fields(dialogue) == {}
    assert subset.fields("Tracker\nSource: Sporting News\n\nLive updates.\nSource: a team") == {"source": "Sporting News"}


def source(name: str, day: str = "", **fields: str) -> tuple[str, str, dict[str, str]]:
    return (name, day, fields)


def named(question: str, sources: list[tuple[str, str, dict[str, str]]], most: int = 20) -> list[str]:
    return [s[0] for s in subset.named(question, sources, lambda s: s[1], lambda s: s[2], most)]


def test_the_set_is_named_by_a_date_or_as_a_single_source() -> None:
    sources = [
        source("a", "2023-03-02", journal="Harbour Gazette"),
        source("b", "2023-03-20", journal="Port News"),
        source("c", "2022-01-05", journal="Harbour Gazette"),
        source("d", "2021-07-07", journal="Port News"),
        source("e", "2020-07-07", journal="Daily Times"),
    ]
    assert named("What happened in March 2023?", sources) == ["a", "b"]
    assert named("What did the Harbour Gazette write in March 2023?", sources) == ["a"]  # the most attributes
    assert named("What does the Daily Times say?", sources) == ["e"]  # a single source named
    assert named("What did the Harbour Gazette write?", sources) == []  # a set by a field alone: a question on what it says
    assert named("What happened in March 2023?", sources, most=1) == []  # too many to read whole
    assert named("What happened in 2023 or 2022 or 2021?", sources) == []  # more than half
    assert named("What happened?", sources) == []


def test_a_date_not_read_with_precision_names_no_set() -> None:
    sources = [
        source("a", "2023-03-02"),
        source("b", "2023-05-20"),
        source("c", "2023-11-05"),
        source("d", "2021-07-07"),
        source("e", "2020-07-07"),
    ]
    assert named("Cosa è successo a maggio 2023?", sources) == ["b"]  # a month of the other language the library reads
    assert named("Cosa è successo il 20 maggio 2023?", sources) == ["b"]
    # an interval the code does not read: "maggio 2023" alone would be a narrower set, the year a wider one; none is read
    assert named("Cosa è successo tra marzo e maggio 2023?", sources) == []
    assert named("What happened in 2023, in March?", sources) == []  # a month apart from the year
    assert named("What happened between March and May 2023?", sources) == ["a", "b"]  # read: the interval
    assert named("What may happen in 2023, as it did in 2021?", sources) == []  # "may" is no month: two years, more than half
    assert named("What did they march for in 2021?", sources) == ["d"]
    assert named("Which august body met in 2021?", sources) == ["d"]  # lower case, "august" is a word
    assert named("What happened in 2021, in August?", sources) == []


def test_a_month_not_read_takes_out_the_date_alone_not_a_field() -> None:
    sources = [source(str(i), f"2023-0{i % 9 + 1}-15", source="Reuters" if i == 3 else "AP") for i in range(10)]
    assert named("What did Reuters report in June?", sources) == ["3"]  # no date read: the field still names its source
    assert named("What did Reuters report?", sources) == ["3"]
    assert named("Cosa è successo tra marzo e maggio 2023?", sources) == []  # the date alone named a set: none


def test_the_index_keeps_the_day_and_the_fields_of_each_copy(bundle: Path, llm: FakeLLM) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm)
    wiki.init()
    raw = wiki.store.save_raw("Report\nSource: Harbour Gazette\n\nThe plan was signed.", title="R", resource=None, event_day="2023-03-02")
    index = PassageIndex(bundle)
    index.sync(wiki.store)

    assert index.attributes([raw])[raw] == (wiki.store.raw_day(raw), {"source": "Harbour Gazette"})
    copy = reading.Copy(raw, "", Note(path=Path("a.md"), rel="a.md", frontmatter={}, body=""))
    head = index.head(copy)
    assert head is not None and head[2].startswith("Report")
    index.close()
    wiki.close()


def test_the_sources_named_get_a_passage_each_first() -> None:
    def note(rel: str) -> Note:
        return Note(path=Path(rel), rel=rel, frontmatter={"title": rel, "description": "x"}, body="Other words. " * 300)

    match = [reading.Copy(f"/raw/m{i}.md", "The plan was signed in Lisbon. " * 60, note(f"m{i}.md")) for i in range(12)]
    named_copy = reading.Copy("/raw/n.md", "Minutes of board meeting, nothing more.", note("n.md"))
    copies = [*match, named_copy]

    notes = [c.note for c in copies]
    plain, _ = reading.with_passages("Where was the plan signed?", notes, 30_000, copies, lambda raw: None)
    first, count = reading.with_passages("Where was the plan signed?", notes, 30_000, copies, lambda raw: None, first=[named_copy])

    assert not any("Minutes of board" in n.body for n in plain)
    assert count and any("Minutes of board" in n.body for n in first)


def test_an_answer_reads_the_sources_of_the_period_it_names(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    # ARRANGE: twelve sources that match the question's words, and a quiet one of the month it names
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=1, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    signed = "Which plans were signed? The plans were signed. " * 12
    for i in range(12):
        raw_note(wiki, f"Signing {i}", f"The plans were signed {i}. {FILLER}", signed, event_day=f"2022-01-0{i % 9 + 1}")
    raw_note(wiki, "Board", f"The board. {FILLER}", "The board met and agreed on the harbour budget.", event_day="2023-03-14")

    # ACT
    llm.add(ANSWER, "Answer.")
    answer = wiki.ask("Which plans were signed in March 2023?")

    # ASSERT
    prompt = next(msgs[-1]["content"] for op, msgs in llm.calls if op == ANSWER)
    assert "harbour budget" in prompt
    assert "1 sources of the subset the question names read first" in [d.choice for d in answer.decisions if d.step == "answer_sources"]
    wiki.close()
