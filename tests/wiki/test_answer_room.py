# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The answer reads its notes within `read_chars`: whole, in the order they were found, while they fit; the ones left share the room
left and are read in part (title, summary, opening and the passages nearest to the question). With a provider's own budget
(100,000 characters on the hosted ones) every prompt stays as it was."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.agents import revisions, steps_classic
from llmw2.agents.reading import CUT_MARK, NOTE_LEAST, QuestionLast, excerpt, stable_order, within
from llmw2.agents.steps import StepContext
from llmw2.bundle.tree import Note
from llmw2.config import PROMPT_ROOM, LLMConfig
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_revisions_replace import NOTE_TITLE, priced_wiki, retrieval

NAVIGATE, ANSWER = "researcher/navigate", "researcher/answer"
QUESTION = "What do the notes say?"


def body(i: int, chars: int, inside: str = "") -> str:
    """About `chars` characters of paragraphs that name note `i`, with `inside` as a paragraph of its own in the middle."""
    out, j = [], 0
    while sum(len(s) + 2 for s in out) < chars:
        out.append(" ".join(f"Fact {i}.{j}.{k} of note {i} holds." for k in range(8)))
        j += 1
    if inside:
        out.insert(len(out) // 2, inside)
    return "\n\n".join(out)


def make_wiki(
    bundle: Path, llm: FakeLLM, sizes: list[int], read_chars: int | None = None, inside: dict[int, str] | None = None
) -> tuple[Wiki, list[Note]]:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", llm=LLMConfig(read_chars=read_chars)), llm=llm)
    wiki.init()
    root = wiki.store.load()
    source = {"resource": "https://example.com", "title": "x"}
    notes = [
        wiki.store.write_note(
            root, title=f"Note {i}", summary=f"What note {i} holds.", body=body(i, n, (inside or {}).get(i, "")), tags=[], source=source
        )
        for i, n in enumerate(sizes)
    ]
    llm.add(NAVIGATE, {"select": [n.rel for n in notes], "done": True}).add(ANSWER, "Answer.")
    return wiki, [wiki.store.read(n.rel) for n in notes]


def answer_prompt(llm: FakeLLM) -> list[dict[str, str]]:
    return next(msgs for op, msgs in llm.calls if op == ANSWER)


def digest(messages: list[dict[str, str]]) -> str:
    return hashlib.sha256(json.dumps(messages, ensure_ascii=False).encode()).hexdigest()


def chars(notes: list[Note]) -> int:
    return sum(len(f"### {n.rel}\n\n{n.full_text()}\n\n") for n in notes)


@pytest.mark.parametrize("sizes", [[4_000] * 8, [12_000, 11_000, 10_000, 9_000, 9_000, 8_000, 8_000, 8_000], [200, 30_000, 5_000]])
def test_with_the_cloud_budget_the_answer_prompt_is_the_one_of_all_the_notes(bundle: Path, llm: FakeLLM, sizes: list[int]) -> None:
    # ARRANGE: a hosted provider's own read_chars (100,000), notes that fit in it
    wiki, notes = make_wiki(bundle, llm, sizes)
    assert wiki.cfg.effective_read_chars == 100_000
    expected = FakeLLM(UsageTracker()).add(ANSWER, "Answer.")
    # the question after the notes, which keep one order (`QuestionLast`, `stable_order`)
    ctx = StepContext(expected, None, QuestionLast(wiki.prompts), wiki.cfg, system_prompt="researcher/system")
    steps_classic.answer(ctx, QUESTION, stable_order(notes))

    # ACT
    answer = wiki.ask(QUESTION)

    # ASSERT: byte for byte the prompt of every note, whole, and nothing traced
    assert digest(answer_prompt(llm)) == digest(expected.calls[0][1])
    assert answer.notes == [n.rel for n in notes]  # told in the order they were found
    assert all(d.step != "answer_room" for d in answer.decisions)


@pytest.mark.parametrize("sizes", [[3_000] * 8, [9_000] * 5, [40_000, 2_000], [500, 500, 15_000, 500], [2_000] * 6, [1_400] * 8])
@pytest.mark.parametrize("read_chars", [8_000, 16_000])
@pytest.mark.parametrize("question", [QUESTION, "And then? " * 120])  # a short question, and a long one (a chat's)
def test_with_a_small_budget_no_answer_prompt_is_over_read_chars(
    bundle: Path, llm: FakeLLM, sizes: list[int], read_chars: int, question: str
) -> None:
    # ARRANGE: the notes found take more than the prompt holds
    wiki, notes = make_wiki(bundle, llm, sizes, read_chars)
    assert chars(notes) > read_chars - PROMPT_ROOM - len(question)

    # ACT
    answer = wiki.ask(question)

    # ASSERT: the whole prompt, system message included, is within read_chars, and the first note is read
    assert sum(len(m["content"]) for m in answer_prompt(llm)) <= read_chars
    assert answer.notes[0] == notes[0].rel
    [said] = [d.choice for d in answer.decisions if d.step == "answer_room" and d.decider == "code"]
    assert said.endswith(" characters") and " of " in said


def test_the_notes_ranked_first_stay_whole_and_the_rest_are_read_near_the_question(bundle: Path, llm: FakeLLM) -> None:
    # ARRANGE: about 14,000 characters of room; three notes of 2,700 fit, the other two are long, one with the question's subject
    # in the middle of its body
    passage = "The zebra protocol requires two signatures before any transfer."
    wiki, notes = make_wiki(bundle, llm, [2_700, 2_700, 2_700, 9_000, 9_000], 20_000, inside={3: passage})

    # ACT
    answer = wiki.ask("What does the zebra protocol require?")

    # ASSERT: the first three whole; the fourth by its title, its summary, its opening and the passage; the fifth in part too
    prompt = answer_prompt(llm)[-1]["content"]
    assert all(n.full_text() in prompt for n in notes[:3])
    assert notes[3].full_text() not in prompt
    assert "Title: Note 3\nSummary: What note 3 holds." in prompt and "Fact 3.0.0 of note 3" in prompt and passage in prompt
    assert CUT_MARK in prompt
    assert answer.notes == [n.rel for n in notes]
    [said] = [d.choice for d in answer.decisions if d.step == "answer_room"]
    assert said.startswith("0 of 5 notes left out, 2 read in part: ")


def test_within_gives_the_same_notes_when_they_fit(bundle: Path, llm: FakeLLM) -> None:
    _, notes = make_wiki(bundle, llm, [1_000, 1_000, 6_000, 1_000])

    got = within(QUESTION, notes, chars(notes))

    assert all(a is b for a, b in zip(got, notes, strict=True))  # nothing copied when all fit


@pytest.mark.parametrize("room", [3_000, 5_000, 6_000, 7_500])
def test_within_never_goes_over_its_room_and_cuts_only_copies(bundle: Path, llm: FakeLLM, room: int) -> None:
    _, notes = make_wiki(bundle, llm, [1_000, 1_000, 6_000, 1_000, 9_000])

    got = within(QUESTION, notes, room)

    assert chars(got) <= room
    order = [[n.rel for n in notes].index(n.rel) for n in got]
    assert order == sorted(order)  # in the order they were found
    assert got[0] is notes[0]
    assert notes[2].main_body() == body(2, 6_000)  # the note itself is untouched


def test_a_note_whose_share_leaves_too_little_for_its_body_is_left_out(bundle: Path, llm: FakeLLM) -> None:
    _, notes = make_wiki(bundle, llm, [1_000, 6_000, 6_000])
    whole = chars(notes[:1])

    # room for the first note and just under one NOTE_LEAST more: the second gets no share worth reading
    assert within(QUESTION, notes, whole + NOTE_LEAST - 1) == notes[:1]
    got = within(QUESTION, notes, whole + 2 * NOTE_LEAST)
    assert [n.rel for n in got] == [n.rel for n in notes[:3]] and chars(got) <= whole + 2 * NOTE_LEAST


def test_within_reads_the_first_note_in_part_when_it_alone_is_over_the_room(bundle: Path, llm: FakeLLM) -> None:
    _, notes = make_wiki(bundle, llm, [20_000, 1_000])

    got = within(QUESTION, notes, 1_500)

    assert [n.rel for n in got] == [notes[0].rel]
    assert chars(got) <= 1_500 and got[0].main_body().startswith("Fact 0.0.0 of note 0")


def test_within_does_not_starve_first_note_behind_short_tail_notes(bundle: Path, llm: FakeLLM) -> None:
    _, notes = make_wiki(bundle, llm, [12_000] + [1_050] * 8)

    got = within(QUESTION, notes, 9_750)

    assert len(got) == len(notes)  # preserves 100% of tail notes
    assert chars(got) <= 9_750
    assert chars(got[:1]) > NOTE_LEAST * 2  # rank-0 gets real depth instead of equal-split shredding


def test_within_shares_surplus_with_second_note_for_multihop(bundle: Path, llm: FakeLLM) -> None:
    _, notes = make_wiki(bundle, llm, [10_000, 10_000] + [950] * 4)

    got = within(QUESTION, notes, 9_750)

    assert len(got) == len(notes)
    assert chars(got) <= 9_750
    assert chars(got[:1]) > NOTE_LEAST * 2
    assert chars(got[1:2]) > NOTE_LEAST * 2  # rank-1 is not starved to NOTE_LEAST by rank-0


def test_within_keeps_tail_note_with_long_frontmatter_when_room_allows(bundle: Path, llm: FakeLLM) -> None:
    _, notes = make_wiki(bundle, llm, [8_000, 1_400])
    # Give the second note a longer summary so bare + NOTE_LEAST // 2 > NOTE_LEAST
    tail = notes[1]
    tail_long_hdr = Note(
        path=tail.path,
        rel=tail.rel,
        frontmatter={**tail.frontmatter, "summary": "S " * 220},
        body=tail.body,
    )
    got = within(QUESTION, [notes[0], tail_long_hdr], 4_000)

    assert [n.rel for n in got] == [notes[0].rel, tail_long_hdr.rel]
    assert chars(got) <= 4_000


def test_within_excerpts_short_tail_note_to_give_rank_zero_more_depth(bundle: Path, llm: FakeLLM) -> None:
    # Explicit tradeoff: rank-1 (~1,500 chars) is read in part instead of whole so rank-0 gets extra depth
    _, notes = make_wiki(bundle, llm, [12_000, 1_400, 1_400])

    got = within(QUESTION, notes, 4_600)

    assert [n.rel for n in got] == [n.rel for n in notes]
    assert chars(got) <= 4_600
    assert chars(got[:1]) > NOTE_LEAST * 2  # rank-0 gets substantial depth above its floor
    assert NOTE_LEAST <= chars(got[1:2]) < chars(notes[1:2])  # rank-1 is excerpted, keeping its readable floor


def test_excerpt_keeps_the_opening_and_the_passage_nearest_to_the_question() -> None:
    text = body(0, 9_000, "The zebra protocol requires two signatures.")

    out = excerpt(text, "What does the zebra protocol require?", 2_000)

    assert len(out) <= 2_000 and out.startswith("Fact 0.0.0") and "zebra protocol" in out and CUT_MARK in out
    assert excerpt("short", "anything", 100) == "short"


def test_excerpt_joins_the_pieces_that_follow_each_other_and_cuts_no_word() -> None:
    words = " ".join(f"word{i:04d}" for i in range(2_000))  # one paragraph of 18,000 characters

    out = excerpt(words, "anything", 3_000)

    kept = [part for part in out.split(f"\n\n{CUT_MARK}") if part.strip()]
    assert len(out) <= 3_000 and all(p.strip("\n") in words for p in kept)  # each part as it is in the text
    assert all(w.startswith("word") and len(w) == 8 for p in kept for w in p.split())  # no word cut in two


def test_the_history_hint_goes_when_the_archived_version_is_left_out(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    # ARRANGE: a revised note too long for a small prompt: its archived version does not fit after it
    wiki, archived = priced_wiki(bundle, llm, classifier)
    wiki.cfg.llm.read_chars = 8_000
    note = wiki.store.read("finance/pricing-tiers.md")
    src = {"resource": "https://example.com", "title": NOTE_TITLE}
    long = "Price is 120 per unit.\n\n" + body(1, 4_000)
    wiki.store.update_note(note, title=NOTE_TITLE, summary="About pricing.", body=long, tags=[], source=src, previous_version=archived)
    retrieval(classifier, lambda text: 0.9)
    llm.add(ANSWER, "Answer.")

    # ACT
    answer = wiki.ask("What was the price per unit before the revision?")

    # ASSERT: the archive is not read, and the question does not say it is
    assert answer.notes == ["finance/pricing-tiers.md"]
    assert revisions.HISTORY_HINT not in answer_prompt(llm)[-1]["content"]


def test_excerpt_cuts_its_pieces_at_the_end_of_a_sentence() -> None:
    """A long paragraph read in part is cut after a sentence, not in the middle of one: what is shown says nothing it does not say whole."""
    sentence = "The supplier shall deliver the goods within thirty days, unless the buyer agrees otherwise in writing. "
    text = "Opening line.\n\n" + sentence * 30
    out = excerpt(text, "When shall the supplier deliver the goods?", 1_500)
    for piece in out.split(CUT_MARK):
        piece = piece.strip()
        if piece and piece != "Opening line.":
            assert piece.endswith("."), piece[-40:]
