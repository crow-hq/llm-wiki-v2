# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`answer_sources`: off by default, every answer prompt and the decision hash as they were; on, the answer reads passages of the
sources of the notes the search found too (`reading.with_passages`), under the note that cites each, in no more characters than the
notes alone. Fake models only."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from dataclasses import replace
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


def test_off_by_default_the_answer_reads_the_notes_alone(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki, team, _ = make_wiki(bundle, llm, classifier)
    assert wiki.cfg.answer_sources is False
    prompt, answer = ask(wiki, llm)
    note = wiki.store.note_at(team)
    assert note is not None
    assert prompt == reading.QuestionLast(Prompts()).render(ANSWER, question=QUESTION, notes=f"### {team}\n\n{note.full_text()}")
    assert answer.notes == [team]  # type: ignore[attr-defined]
    assert "answer_sources" not in [d.step for d in answer.decisions]  # type: ignore[attr-defined]
    wiki.close()


def test_off_the_decision_hash_is_the_one_of_a_config_that_does_not_set_it(tmp_path: Path) -> None:
    def hash_of(**cfg: object) -> str:
        return decision_hash(CROW, WikiConfig(bundle=tmp_path, **cfg), Prompts())

    assert hash_of(answer_sources=False) == hash_of()
    assert hash_of(answer_sources=True) != hash_of()


def test_the_switch_is_read_from_the_environment(tmp_path: Path) -> None:
    env = {"OKF_BUNDLE": str(tmp_path / "wiki")}
    assert WikiConfig.from_env(env).answer_sources is False
    assert WikiConfig.from_env({**env, "OKF_ANSWER_SOURCES": "1"}).answer_sources is True


def test_on_a_passage_of_a_source_of_a_note_found_is_read_in_no_more_characters(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    # ARRANGE: the same wiki, asked with the switch off and on
    off_wiki, team, log = make_wiki(bundle / "off", llm, classifier)
    off, _ = ask(off_wiki, llm)
    on_wiki, _, _ = make_wiki(bundle / "on", llm, classifier, answer_sources=True)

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


def test_best_passages_rank_by_words_and_by_the_rank_of_their_note() -> None:
    # ARRANGE: the passage that matches best by words is of the note found fourth; the second best, of the note found first
    best = "The plan was signed."
    good = "The plan was signed in the end, after a long meeting of the board in the hall of the town."
    texts = [good, "Nothing here.", "Nothing there.", best]
    copies = [reading.Copy(f"/raw/{i}.md", t, note(f"n{i}.md", "Other."), rank=i) for i, t in enumerate(texts)]
    question = "Where was the plan signed?"
    by_words = reading.best_passages(question, [replace(c, rank=0) for c in copies], 6_000)

    # ACT
    out = reading.best_passages(question, copies, 6_000)

    # ASSERT: by words alone the fourth comes first; with the rank of its note, the first
    assert [c.raw for c, _, _ in by_words] == ["/raw/3.md", "/raw/0.md"]
    assert [c.raw for c, _, _ in out] == ["/raw/0.md", "/raw/3.md"]


def test_best_passages_are_no_more_than_most_passages() -> None:
    copies = [reading.Copy(f"/raw/{i}.md", "The plan was signed.", note(f"n{i}.md", "Other."), rank=i) for i in range(50)]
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
