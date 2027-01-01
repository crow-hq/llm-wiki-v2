# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""With `answer_refute`, a thing that changed with time is told from a refutation and from people who differ: the "changed" outcome
of `conflicts.contrast`, its hint, the list by day (`conflicts.by_day`) and the hints of a pair that weigh the time."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from llmw2 import Wiki
from llmw2.agents import conflicts
from llmw2.agents.prompts import ANSWER_WEIGH, Prompts
from llmw2.agents.researcher import Researcher
from llmw2.bundle.tree import AS_NOTES
from llmw2.config import PROMPT_ROOM
from llmw2.errors import PromptOverWindow, StepError
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_conflict_hint import both, refuting
from tests.wiki.test_researcher_crow import ANSWER, answer_prompt, make_wiki
from tests.wiki.test_together import generated

ASKED = "Where is the greenhouse heater kept?"
SHED = "The greenhouse heater is kept in the shed."
BARN = "The greenhouse heater was moved to the barn."
ATTIC = "The greenhouse heater went up to the attic."
CHANGED = {"agree": 0.05, "accounts": 0.05, "ruled_out": 0.05, "changed": 0.85}
RULED_OUT = {"agree": 0.05, "accounts": 0.05, "ruled_out": 0.85, "changed": 0.05}


def noted(wiki: Wiki, title: str, body: str, day: str = "", author: str = "") -> None:
    source = {"resource": "https://example.com", "title": title}
    source |= {k: v for k, v in (("event_day", day), ("author", author)) if v}
    wiki.store.write_note(wiki.store.load(), title=title, summary=f"About {title}.", body=body, tags=[], source=source)


def copied(wiki: Wiki, title: str, body: str, *copies: tuple[str, str, str, str | None]) -> None:
    """A note made of more sources, each (name, day, author, text of its raw copy, None for no copy)."""
    (wiki.cfg.bundle / "raw").mkdir(exist_ok=True)
    note = None
    for name, day, author, text in copies:
        if text is not None:
            (wiki.cfg.bundle / "raw" / f"{name}.md").write_text(f"{text}\n", encoding="utf-8")
        source = {"resource": f"/raw/{name}.md", "title": name, "event_day": day, "author": author}
        kept: dict[str, Any] = {"title": title, "summary": f"About {title}.", "body": body, "tags": [], "source": source}
        note = wiki.store.write_note(wiki.store.load(), **kept) if note is None else wiki.store.update_note(note, **kept)


def scripted(
    classifier: FakeClassifier, kind: dict[str, float], score: float = 0.9, disagree: float = 0.9, contradicted: float = 0.5
) -> None:
    classifier.noul_scores["ask/conflict"] = both(disagree, contradicted)
    classifier.noul_scores["ask/refute"] = refuting(score)
    for _ in range(8):
        classifier.add_choice("ask/conflict", max(kind, key=kind.__getitem__), kind, 0.9)


def heater(bundle: Path, llm: FakeLLM, classifier: FakeClassifier, **script: Any) -> Wiki:
    """A wiki where the heater is told to be in the shed, and later in the barn."""
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    noted(wiki, "Shed", SHED, "2025-01-10", "Ann")
    noted(wiki, "Barn", BARN, "2025-06-02", "Bob")
    scripted(classifier, **({"kind": CHANGED} | script))
    llm.add(ANSWER, "Answer.", "Answer.")
    return wiki


def listed(prompt: str) -> list[str]:
    """The lines of the list by day."""
    block = prompt[prompt.index(conflicts.BY_DAY_LEAD) :].split("\n")[1:]
    return [line for line in block[: next((i for i, x in enumerate(block) if not x.startswith("- ")), len(block))]]


def conflict_of(answer: Any) -> str:
    return next(d.choice for d in answer.decisions if d.step == "conflict")


def weigh() -> str:
    return Prompts().load(ANSWER_WEIGH).strip()


@pytest.mark.parametrize(
    ("disagree", "contradicted", "kind", "one_voice", "expected"),
    [
        (0.9, 0.5, CHANGED, False, "changed"),
        (0.9, 0.5, RULED_OUT, False, "excluded"),
        (0.0, 0.0, CHANGED, False, "none"),
        (0.99, 0.0, {"accounts": 0.3, "changed": 0.7}, True, "changed"),
        (0.99, 0.0, {"ruled_out": 0.7, "changed": 0.3}, True, "excluded"),
        (0.99, 0.0, {"accounts": 0.7, "changed": 0.3}, True, "open"),
    ],
)
def test_changed_is_a_part_of_what_is_not_open(
    disagree: float, contradicted: float, kind: dict[str, float], one_voice: bool, expected: str
) -> None:
    assert conflicts.contrast(disagree, contradicted, kind, one_voice=one_voice) == expected
    # open stays open, also with "changed" the likeliest; with no kind nothing is "changed"
    assert conflicts.contrast(0.99, 0.0, {"accounts": 0.45, "changed": 0.55}) == "open"
    assert conflicts.contrast(0.9, 0.6) == "excluded" and "changed" in conflicts.CHANGED_HINT


@pytest.mark.parametrize("ahead", [True, False])
def test_a_change_is_told_by_day_with_its_hint_and_no_weighing(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, ahead: bool
) -> None:
    classifier.ahead = ahead
    wiki = heater(bundle, llm, classifier)

    answer = wiki.ask(ASKED)

    prompt = answer_prompt(llm)
    assert conflict_of(answer) == "changed"
    assert conflicts.CHANGED_HINT in prompt and weigh() not in prompt and conflicts.SIDES_LEAD not in prompt
    assert conflicts.REFUTED_HINT not in prompt and conflicts.EXCLUDED_HINT not in prompt
    assert listed(prompt) == [f'- 2025-01-10, Ann: [shed.md] says "{SHED}"', f'- 2025-06-02, Bob: [barn.md] says "{BARN}"']
    assert [d.choice for d in answer.decisions if d.step == "voices"] == ["what the notes tell of it set out by day"]


def test_a_later_note_that_recalls_the_past_keeps_its_own_day_and_a_third_value_is_listed(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = heater(bundle, llm, classifier)
    recalls = "Back in January the greenhouse heater was in the attic."
    noted(wiki, "Attic", recalls, "2025-09-01")
    noted(wiki, "Cellar", "The greenhouse heater is in the cellar now.")

    wiki.ask(ASKED)

    lines = listed(answer_prompt(llm))
    assert len(lines) == 4  # the statement, the text that differs and two more
    assert f'- 2025-09-01: [attic.md] says "{recalls}"' in lines  # its own day, not the one it recalls
    assert lines == sorted(lines, key=lambda x: ("(no day)" in x, x))  # by day, the one with none last


def test_a_note_of_more_sources_gives_a_line_for_each_copy_with_its_day(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    copied(wiki, "Moves", f"{SHED}\n\n{BARN}", ("a", "2025-01-10", "Ann", SHED), ("b", "2025-06-02", "Bob", BARN))
    noted(wiki, "Attic", ATTIC, "2025-03-05", "Cat")
    scripted(classifier, CHANGED)
    llm.add(ANSWER, "Answer.")

    wiki.ask(ASKED)

    assert listed(answer_prompt(llm)) == [
        f'- 2025-01-10, Ann: [moves.md] says "{SHED}"',
        f'- 2025-03-05, Cat: [attic.md] says "{ATTIC}"',
        f'- 2025-06-02, Bob: [moves.md] says "{BARN}"',
    ]


def test_copies_that_cannot_be_read_are_left_out_and_the_paragraph_of_the_note_takes_their_place(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    copied(wiki, "Moves", SHED, ("a", "2025-01-10", "Ann", None), ("b", "2025-06-02", "Bob", BARN))
    note = wiki.store.note_at("moves.md")
    assert note is not None
    other = conflicts.Note(path=Path("x.md"), rel="x.md", frontmatter={}, body=ATTIC)
    made = conflicts.trial(ASKED, [note, other], None)
    assert made is not None
    refutation = made.judge({"a0": 0.9, "b0": 0.0})
    copies = {"/raw/b.md": BARN}

    some = conflicts.by_day(ASKED, refutation, [note, other], lambda raw: None, copies.get)
    none = conflicts.by_day(ASKED, refutation, [note, other], lambda raw: None, lambda raw: None)

    stated, told = f'- (no day): [moves.md] says "{SHED}"', f'- (no day): [x.md] says "{ATTIC}"'
    assert some.split("\n")[1:] == [f'- 2025-06-02, Bob: [moves.md] says "{BARN}"', stated, told]
    assert none.split("\n")[1:] == [stated, told]  # its own paragraph is of no one source: no day, no author


def test_with_no_text_above_the_minimum_the_notes_that_voices_takes_are_listed_by_day(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = heater(bundle, llm, classifier, score=0.0)

    answer = wiki.ask(ASKED)

    prompt = answer_prompt(llm)
    assert conflicts.CHANGED_HINT in prompt and conflicts.VOICES_LEAD not in prompt
    assert listed(prompt) == [f'- 2025-01-10, Ann: [shed.md] says "{SHED}"', f'- 2025-06-02, Bob: [barn.md] says "{BARN}"']
    assert conflict_of(answer) == "changed" and weigh() not in prompt


def test_a_list_with_no_room_is_dropped_and_the_hint_stays(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    for title, body, day in (("Shed", SHED, "2025-01-10"), ("Barn", BARN, "2025-06-02")):
        noted(wiki, title, f"{body[:-1]} {'and it stays there ' * 30}for now.", day)
    scripted(classifier, CHANGED)
    llm.add(ANSWER, "Answer.", "Answer.")
    wiki.ask(ASKED)
    whole = answer_prompt(llm)
    notes = whole[whole.index("<notes>") + len("<notes>\n") : whole.index("\n</notes>")]
    wiki.cfg.llm.read_chars = PROMPT_ROOM + len(ASKED) + len(conflicts.CHANGED_HINT) + len(notes) + 250
    llm.calls.clear()

    answer = wiki.ask(ASKED)

    prompt = answer_prompt(llm)
    assert conflicts.BY_DAY_LEAD in whole and conflicts.BY_DAY_LEAD not in prompt
    assert conflicts.CHANGED_HINT in prompt and conflict_of(answer) == "changed"


PIECE = "how the same thing was at different times (how it was before, how it is from a day on), each holds for its own"
SURE = "look at the two things set side by side after the notes"
UNSURE = "often they have nothing to do with each other"


@pytest.mark.parametrize(("disagree", "contradicted", "choice"), [(0.0, 0.0, "excluded"), (0.9, 0.6, "excluded")])
@pytest.mark.parametrize(("score", "firmness"), [(0.9, SURE), (0.08, UNSURE)])
def test_a_pair_shown_weighs_the_time_only_when_changed_is_likelier_than_ruled_out(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, score: float, firmness: str,
    disagree: float, contradicted: float, choice: str,
) -> None:
    # with no contrast seen ("none") and with one ("excluded"), a text rules the statement out all the same
    likelier = {"agree": 0.8, "accounts": 0.0, "ruled_out": 0.05, "changed": 0.15}
    seen = {"disagree": disagree, "contradicted": contradicted}
    wiki = heater(bundle, llm, classifier, kind=likelier, score=score, **seen)

    first = wiki.ask(ASKED)
    timed = answer_prompt(llm)
    llm.calls.clear()
    classifier.choices.clear()
    scripted(classifier, RULED_OUT, score=score, **seen)
    wiki.ask(ASKED)
    plain = answer_prompt(llm)

    assert conflict_of(first) == choice
    assert firmness in timed and PIECE in timed and conflicts.SIDES_LEAD in timed
    assert firmness in plain and PIECE not in plain
    assert weigh() in timed and weigh() in plain
    assert "or different times" not in timed
    if firmness == UNSURE:
        assert timed.index(PIECE) < timed.index("If both can be true, or they are about different things, answer")


def test_the_hint_of_a_change_covers_a_question_that_asks_about_a_time() -> None:
    hint = conflicts.CHANGED_HINT
    assert "asks about a time of its own (a day, a period, before, at first)" in hint
    assert "A change announced for later holds from its day on: say which day, and if that day has already come" in hint
    assert "by someone else" in hint and "Who corrects their own words is to be believed.)" in hint


def test_a_change_asks_the_same_requests_as_a_refutation(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = heater(bundle, llm, classifier)
    wiki.ask(ASKED)
    changed, answers = list(classifier.ops), len(llm.calls)
    classifier.calls.clear()
    classifier.choices.clear()
    llm.calls.clear()
    scripted(classifier, RULED_OUT)

    assert conflict_of(wiki.ask(ASKED)) == "excluded"
    assert classifier.ops == changed and len(llm.calls) == answers


def test_a_window_too_small_for_the_list_leaves_the_hint(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = heater(bundle, llm, classifier)
    chat, sent = llm.chat, []

    def over(messages: Any, **kw: Any) -> Any:
        sent.append(messages[-1]["content"])
        if conflicts.BY_DAY_LEAD in sent[-1]:
            raise PromptOverWindow(10)
        return chat(messages, **kw)

    monkeypatch.setattr(llm, "chat", over)

    answer = wiki.ask(ASKED)

    assert answer.text == "Answer." and conflict_of(answer) == "changed"
    assert conflicts.BY_DAY_LEAD in sent[0] and conflicts.BY_DAY_LEAD not in sent[-1]
    assert conflicts.CHANGED_HINT in sent[-1]


# -- the list by day -----------------------------------------------------------------------------------------------


def src(name: str, day: str = "", author: str = "", **more: Any) -> dict[str, Any]:
    known = {k: v for k, v in (("event_day", day), ("author", author)) if v}
    return {"resource": f"/raw/{name}.md", **known, **more}


def listing(
    note: conflicts.Note,
    text: str,
    copies: dict[str, str] | None = None,
    others: tuple[tuple[conflicts.Note, str], ...] = (),
    read: set[str] | None = None,
    raw_day: dict[str, str] | None = None,
    statement: str = "",
) -> list[str]:
    """The lines that `by_day` of a refutation of `note` by `text` of the same note (or `statement` against it) gives of the notes,
    with these raw copies; a note of one line is added to the texts that differ, and left out here, when none is given."""
    filler = generated("Zed stands elsewhere.", title="zed")
    others = others or ((filler, "Zed stands elsewhere."),)
    refutation = conflicts.Refutation(0.9, note, [statement or text], note, text, True, {}, others)
    raws = {f"/raw/{name}.md": body for name, body in (copies or {}).items()}
    days = {f"/raw/{name}.md": day for name, day in (raw_day or {}).items()}
    read = read if read is not None else {note.rel, *(n.rel for n, _ in others)}
    notes = [n for n in (note, *(n for n, _ in others)) if n.rel in read]
    said = conflicts.by_day(ASKED, refutation, notes, days.get, raws.get)
    return [line for line in said.split("\n")[1:] if "[zed.md]" not in line]


def test_a_day_and_an_author_are_given_only_of_the_text_they_are_of() -> None:
    source = src("a", "2025-01-10", "Ann")
    faithful = generated(SHED, source)
    edited = generated(SHED, source)
    edited.body = BARN  # no longer what its source says
    many = generated(SHED, source, src("b", "2025-06-02", "Bob"))

    assert listing(faithful, SHED) == [f'- 2025-01-10, Ann: [N.md] says "{SHED}"']
    assert listing(edited, BARN) == [f'- (no day): [N.md] says "{BARN}"']
    assert listing(edited, BARN, {"a": SHED}) == [f'- (no day): [N.md] says "{BARN}"']
    assert listing(many, SHED) == [f'- (no day): [N.md] says "{SHED}"']  # no copy to read: a line of no one source
    many.body = BARN  # ... and copies that no longer say what it says are not read
    assert listing(many, BARN, {"a": SHED, "b": ATTIC}) == [f'- (no day): [N.md] says "{BARN}"']


def test_the_text_that_was_judged_is_never_lost() -> None:
    door = "The door of the greenhouse was painted green."
    note = generated(SHED, src("a", "2025-01-10", "Ann"), src("b", "2025-06-02", "Bob"))
    copies = {"a": f"{SHED}\n\n{door}", "b": BARN}

    # the paragraph of a copy closest to the question and to the judged text, not to the question alone
    assert listing(note, door, copies) == [f'- 2025-01-10, Ann: [N.md] says "{door}"', f'- 2025-06-02, Bob: [N.md] says "{BARN}"']
    # held by two lines between them, spacing aside: not said again
    # held by none: a line of the note, with no day
    lost = "The key hangs by the window."
    assert listing(note, lost, copies)[-1] == f'- (no day): [N.md] says "{lost}"'
    assert len(listing(note, f"{BARN}\n\n{lost}", copies)) == 3


def test_of_each_origin_only_the_latest_copy_and_of_these_the_latest_days() -> None:
    sheet = {"origin": {"source": "folder", "id": "p.md"}}
    last = {**sheet, "steps": {"name": AS_NOTES}}  # the note is this very text: still a copy with its day
    note = generated(SHED, src("v1", "2025-01-01", **sheet), src("m", "2025-02-01"), src("v2", "2025-03-01", **last))
    copies = {"v1": f"{SHED} Old.", "m": SHED, "v2": BARN}

    assert listing(note, BARN, copies) == [f'- 2025-02-01: [N.md] says "{SHED}"', f'- 2025-03-01: [N.md] says "{BARN}"']

    days = [f"2025-0{i}-01" for i in (6, 1, 5, 2, 4, 3)]
    note = generated(SHED, *(src(f"c{i}", day) for i, day in enumerate(days)))
    lines = listing(note, SHED, {f"c{i}": SHED for i in range(len(days))})
    assert [line[2:12] for line in lines] == sorted(days)[-conflicts.PASSAGES :]


def test_a_copy_with_no_day_takes_that_of_its_file_and_a_line_with_none_is_last() -> None:
    note = generated(SHED, src("a", author="Ann"), src("b", "2025-06-02", "Bob"), src("c"))
    copies = {"a": SHED, "b": BARN, "c": ATTIC}

    assert listing(note, SHED, copies, raw_day={"a": "2025-09-09"}) == [
        f'- 2025-06-02, Bob: [N.md] says "{BARN}"',
        f'- 2025-09-09, Ann: [N.md] says "{SHED}"',
        f'- (no day): [N.md] says "{ATTIC}"',
    ]


def said(lines: list[str]) -> list[str]:
    return [line.split(' says "')[1][:-1] for line in lines]


@pytest.mark.parametrize("count", [2, 4])
def test_the_whole_list_shares_four_times_the_characters_of_a_text(count: int) -> None:
    long = "The greenhouse heater " + "stays where it is " * 200
    notes = [generated(f"{SHED} {i}", *(src(f"{i}{j}", f"2025-0{i + 1}-0{j + 1}") for j in range(count)), title=f"n{i}") for i in range(2)]
    copies = {f"/raw/{i}{j}.md": long for i in range(2) for j in range(count)}

    block = conflicts.by_day(ASKED, None, notes, lambda raw: None, copies.get) if count == 0 else conflicts.by_day(
        ASKED, conflicts.Refutation(0.9, notes[0], [SHED], notes[1], SHED, False, {}), notes, lambda raw: None, copies.get
    )

    sizes = [len(x) for x in said(block.split("\n")[1:])]
    assert len(sizes) == 2 * count and set(sizes) == {4 * conflicts.TEXT_CHARS // len(sizes)}


def test_a_paragraph_longer_than_its_share_is_cut_around_its_closest_line() -> None:
    log = "\n".join(f"Item {i}: talked over the order of seeds and pots with the office." for i in range(60))
    note = generated(SHED, src("a", "2025-01-10"), src("b", "2025-06-02"))

    lines = said(listing(note, BARN, {"a": f"{log}\n{SHED}", "b": f"{log}\n{BARN}\n{log}"}))

    assert SHED in lines[0] and BARN in lines[1]
    assert all(len(x) <= 4 * conflicts.TEXT_CHARS // 2 for x in lines)


def test_the_words_of_the_statement_do_not_choose_the_paragraph_of_a_copy() -> None:
    bench = "The long wooden benches beside the tomatoes were painted."
    new = "The heater is now in the barn."
    stated = "The greenhouse heater is kept on long wooden benches beside the tomatoes."
    note = generated(SHED, src("a", "2025-01-10"), src("b", "2025-06-02"))
    other = generated(ATTIC, src("c", "2025-03-05"), title="attic")
    refutation = conflicts.Refutation(0.9, note, [stated], other, ATTIC, False, {})
    copies = {"/raw/a.md": stated, "/raw/b.md": f"{new}\n\n{bench}"}

    block = conflicts.by_day(ASKED, refutation, [note, other], lambda raw: None, copies.get)

    assert f'2025-06-02: [N.md] says "{new}"' in block and bench not in block


def test_a_piece_that_was_cut_or_rewritten_adds_the_paragraph_that_holds_it() -> None:
    door = "The door of the greenhouse was painted green by Eve."
    note = generated(SHED, src("a", "2025-01-10", "Ann"), src("b", "2025-06-02", "Bob"))
    copies = {"a": f"{SHED}\n\n{door}", "b": f"{BARN}\n\n{door}"}

    # cut, and rewritten: half of its words are enough; the latest of equals, and once
    for piece in (door[:30], "Eve painted the greenhouse door green."):
        lines = listing(note, BARN, copies, statement=piece)
        assert not any("(no day)" in x for x in lines) and f'- 2025-06-02, Bob: [N.md] says "{door}"' in lines
        assert len(lines) == 3
    # the paragraph already listed adds no line
    assert len(listing(note, BARN, copies, statement=SHED[:25])) == 2
    # held by no copy: a line with no day, sentence by sentence
    lost = "The key hangs by the window."
    assert listing(note, BARN, copies, statement=lost)[-1] == f'- (no day): [N.md] says "{lost}"'


def test_the_sentences_the_sifting_picked_are_looked_for_one_by_one() -> None:
    note = generated(SHED, src("a", "2025-01-10", "Ann"), src("b", "2025-06-02", "Bob"))
    lost = "The key hangs by the window."
    asked = conflicts.Refutation(0.9, note, [SHED], note, f"{BARN} {lost}", True, {})
    copies = {"/raw/a.md": SHED, "/raw/b.md": BARN}
    text = f"{BARN} {lost}"
    sifted = conflicts.sifting(ASKED, asked)
    assert sifted is not None
    picked = sifted.judge({"s0": 0.9, "s1": 0.9})

    assert picked.text == text and picked.pieces == (BARN, lost)
    block = conflicts.by_day(ASKED, picked, [note], lambda raw: None, copies.get)
    assert block.split("\n")[1:] == [
        f'- 2025-01-10, Ann: [N.md] says "{SHED}"', f'- 2025-06-02, Bob: [N.md] says "{BARN}"', f'- (no day): [N.md] says "{lost}"'
    ]


def test_a_copy_that_cannot_be_read_adds_the_paragraph_of_the_note_and_with_one_note_read_there_is_no_list() -> None:
    note = generated(f"{SHED}\n\n{BARN}", src("a", "2025-01-10"), src("c", "2025-03-05"), src("b", "2025-06-02"))
    other = generated(ATTIC, src("d", "2025-04-01"), title="attic")
    copies = {"/raw/a.md": SHED, "/raw/c.md": ATTIC}

    both = conflicts.by_day("Was it moved to the barn?", None, [note, other], lambda raw: None, copies.get)
    one = conflicts.by_day("Was it moved to the barn?", None, [note], lambda raw: None, copies.get)

    assert f'- (no day): [N.md] says "{BARN}"' in both and one == ""


def test_an_external_note_is_not_listed() -> None:
    notes = [generated(SHED, src("a", "2025-01-10"), title="a"), generated(BARN, src("b", "2025-02-10"), title="b")]
    web = generated(ATTIC, src("w", "2025-03-10", external=True), title="web")

    block = conflicts.by_day(ASKED, None, [*notes, web], lambda raw: None, lambda raw: None)

    assert web.external and "[a.md]" in block and "[b.md]" in block and "[web.md]" not in block


def test_a_note_read_for_its_passage_alone_is_not_one_of_the_notes_read(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    # two notes are found, the second has no room among those read; it comes in again with the passages of the sources
    wiki = make_wiki(bundle, llm, classifier, k=2)
    wiki.cfg.answer_refute = True
    for note in wiki.store.load().all_notes():
        note.path.unlink()
    copied(wiki, "Moves", f"{SHED}\n\n{BARN}", ("a", "2025-01-10", "Ann", SHED), ("b", "2025-06-02", "Bob", BARN))
    long = "The greenhouse heater was painted green. " + "Hay is stacked on the left side of it, in rows. " * 120
    noted(wiki, "Long", long, "2025-04-04", "Eve")
    classifier.noul_scores["retrieve_note"] = {'note titled "Long"': 0.5, 'note titled "Moves"': 0.9}
    wiki.cfg.llm.read_chars = 8000
    monkeypatch.setattr(Researcher, "_with_sources", lambda self, question, found, *rest: [replace(n, body=n.body[:60]) for n in found])
    scripted(classifier, CHANGED, score=0.0)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert answer.notes == ["moves.md", "long.md"]
    assert [line.split("]")[0].split("[")[1] for line in listed(answer_prompt(llm))] == ["moves.md", "moves.md"]


def test_of_each_origin_the_classifier_is_shown_the_latest_copy() -> None:
    sheet = {"origin": {"source": "folder", "id": "p.md"}}
    web = {"resource": "https://example.com", "title": "w"}
    note = generated(SHED, src("v1", "2025-01-01", **sheet), src("v2", "2025-03-01", **sheet))
    copies = {"/raw/v1.md": "OLD text of the heater.", "/raw/v2.md": BARN}

    assert "OLD" not in conflicts.told(ASKED, note, copies.get).text
    # with no origin the text is what it was: every source counts, also one that is no copy
    plain = generated(SHED, src("v1", "2025-01-01"), src("v2", "2025-03-01"), web)
    assert conflicts.told(ASKED, plain, copies.get).text == f"(2025-01-01) OLD text of the heater.\n\n(2025-03-01) {BARN}"


@pytest.mark.parametrize(
    ("scores", "kept"),
    [([0.9, 0.5, 0.44, 0.46], [1, 3]), ([0.12, 0.11, 0.1, 0.09], [1]), ([0.3, 0.14, 0.16, 0.29], [3, 2])],
)
def test_the_other_texts_that_differ_are_above_both_thresholds(scores: list[float], kept: list[int]) -> None:
    head = generated(SHED, title="head")
    notes = [generated(f"{BARN} {i}", title=f"t{i}") for i in range(4)]
    made = conflicts.trial(ASKED, [head, *notes[:3]], lambda words, k: notes[3:])
    assert made is not None

    refutation = made.judge({f"a{i}": p for i, p in enumerate(scores)} | {f"b{i}": 0.0 for i in range(4)})

    assert [n.rel for n, _ in refutation.others] == [f"t{i}.md" for i in kept]


def test_the_other_texts_listed_are_the_first_two_of_the_notes_read() -> None:
    head = generated(SHED, src("a", "2025-01-10"), title="head")
    others = tuple((generated(f"Text {x}.", src(x, f"2025-02-0{i}"), title=x), f"Text {x}.") for i, x in enumerate("pqrs", 1))

    lines = listing(head, SHED, others=others, read={"head.md", "q.md", "r.md", "s.md"})

    assert [line.split("[")[1].split("]")[0] for line in lines] == ["head.md", "q.md", "r.md"]


def test_the_copies_pass_through_the_redaction(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = only(bundle, llm, classifier, ("a", "2025-01-10", "Ann", f"{SHED} PIN1234"), ("b", "2025-06-02", "Bob", BARN))
    wiki.redact = lambda text: text.replace("PIN1234", "[hidden]")

    wiki.ask(ASKED)

    prompt = answer_prompt(llm)
    assert conflicts.BY_DAY_LEAD in prompt and "[hidden]" in prompt and "PIN1234" not in prompt


# -- one note read -------------------------------------------------------------------------------------------------


def only(bundle: Path, llm: FakeLLM, classifier: FakeClassifier, *copies: tuple[str, str, str, str | None]) -> Wiki:
    """A wiki of one note made of these sources."""
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    for note in wiki.store.load().all_notes():
        note.path.unlink()
    copied(wiki, "Moves", f"{SHED}\n\n{BARN}", *copies)
    scripted(classifier, CHANGED, score=0.0)
    llm.add(ANSWER, "Answer.")
    return wiki


def test_one_note_of_one_source_read_has_not_changed(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    # two notes are found and asked about together, and the second ranked has no room among those read
    wiki = make_wiki(bundle, llm, classifier, k=2)
    wiki.cfg.answer_refute = True
    for note in wiki.store.load().all_notes():
        note.path.unlink()
    noted(wiki, "Shed", SHED, "2025-01-10", "Ann")
    noted(wiki, "Barn", BARN, "2025-06-02", "Bob")
    noted(wiki, "Long", "A greenhouse. " + "Hay is stacked on the left side of it, in rows. " * 120, "2025-07-02", "Bob")
    classifier.noul_scores["retrieve_note"] = {'note titled "Long"': 0.9}
    wiki.cfg.llm.read_chars = 6800
    scripted(classifier, CHANGED, score=0.0)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert answer.notes == ["shed.md"] and "ask/together" in classifier.ops and conflict_of(answer) == "none"
    assert conflicts.CHANGED_HINT not in answer_prompt(llm) and conflicts.BY_DAY_LEAD not in answer_prompt(llm)


@pytest.mark.parametrize("case", ["listed", "unreadable", "no room", "own answer step", "one line"])
def test_one_note_of_more_sources_has_changed_only_with_its_list(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, case: str
) -> None:
    pad = " Rows of tomatoes grow beside the door." * 8
    first = {"unreadable": None, "one line": ""}.get(case, SHED + pad)
    wiki = only(bundle, llm, classifier, ("a", "2025-01-10", "Ann", first), ("b", "2025-06-02", "Bob", BARN + pad))
    wiki.cfg.answer_sources = False
    given: list[str] = []
    if case == "own answer step":
        wiki.steps = replace(wiki.steps, answer=lambda ctx, question, notes: (given.append(question), "Answer.")[1])

    answer = wiki.ask(ASKED)
    if case == "no room":
        whole = answer_prompt(llm)
        body = whole[whole.index("<notes>") + len("<notes>\n") : whole.index("\n</notes>")]
        wiki.cfg.llm.read_chars = PROMPT_ROOM + len(ASKED) + len(conflicts.CHANGED_HINT) + len(body) + 100
        classifier.choices.clear()
        scripted(classifier, CHANGED, score=0.0)
        llm.calls.clear()
        llm.add(ANSWER, "Answer.")
        answer = wiki.ask(ASKED)

    prompt = given[-1] if given else answer_prompt(llm)
    assert answer.notes == ["moves.md"] and conflict_of(answer) == ("changed" if case == "listed" else "none")
    assert (conflicts.CHANGED_HINT in prompt) == (case == "listed") == (conflicts.BY_DAY_LEAD in prompt)


def test_a_window_that_leaves_one_note_and_no_list_has_not_changed(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = only(bundle, llm, classifier, ("a", "2025-01-10", "Ann", SHED), ("b", "2025-06-02", "Bob", BARN))
    chat, sent = llm.chat, []

    def over(messages: Any, **kw: Any) -> Any:
        sent.append(messages[-1]["content"])
        if conflicts.BY_DAY_LEAD in sent[-1]:
            raise PromptOverWindow(10)
        return chat(messages, **kw)

    monkeypatch.setattr(llm, "chat", over)

    answer = wiki.ask(ASKED)

    assert answer.text == "Answer." and conflict_of(answer) == "none"
    assert conflicts.CHANGED_HINT in sent[0] and conflicts.CHANGED_HINT not in sent[-1]


def test_the_passages_of_other_notes_are_not_notes_read(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    for note in wiki.store.load().all_notes():
        note.path.unlink()
    pad = "\n\n".join(f"Paragraph {i} tells of rows of tomatoes that grow beside a door." for i in range(60))
    body = f"{SHED}\n\n{BARN}\n\n{pad}"
    copied(wiki, "Greenhouse heater kept", body, ("a", "2025-01-10", "Ann", SHED), ("b", "2025-06-02", "Bob", BARN))
    asked = "Eve asked again about that greenhouse heater, kept dry, and nobody said a word."
    copied(wiki, "Keys", "Keys hang by a hook.", ("c", "2025-04-04", "Eve", asked))
    scripted(classifier, CHANGED, score=0.0)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert conflict_of(answer) == "changed" and len(answer.notes) == 2  # the second only for its passage
    assert listed(answer_prompt(llm)) == [
        f'- 2025-01-10, Ann: [greenhouse-heater-kept.md] says "{SHED}"',
        f'- 2025-06-02, Bob: [greenhouse-heater-kept.md] says "{BARN}"',
    ]


def test_one_note_of_more_sources_gets_the_list_of_its_copies_by_the_words_of_the_search(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    a, b = f"Weekly log of the garden.\n\n{SHED}", f"Minutes of the June meeting.\n\n{BARN}"
    wiki = only(bundle, llm, classifier, ("a", "2025-01-10", "Ann", a), ("b", "2025-06-02", "Bob", b))

    answer = wiki.ask("Dove si tiene la stufa della serra?", translation=ASKED)

    assert listed(answer_prompt(llm)) == [f'- 2025-01-10, Ann: [moves.md] says "{SHED}"', f'- 2025-06-02, Bob: [moves.md] says "{BARN}"']
    assert [d.choice for d in answer.decisions if d.step == "voices"] == ["what the notes tell of it set out by day"]


def test_a_question_on_the_past_gets_the_hint_and_the_history_with_no_list(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    from tests.wiki.test_revisions_replace import NOTE_TITLE, QUESTION, priced_wiki, retrieval

    wiki, archived = priced_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    retrieval(classifier, lambda text: 0.9)
    classifier.noul_scores["retrieve_note"] = {f'note titled "{NOTE_TITLE}"': 0.9, 'note titled "Revenue policy"': 0.9}
    scripted(classifier, CHANGED)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(QUESTION)

    prompt = answer_prompt(llm)
    assert archived.lstrip("/") in answer.notes and conflict_of(answer) == "changed"
    assert conflicts.CHANGED_HINT in prompt and conflicts.BY_DAY_LEAD not in prompt and weigh() not in prompt
    assert conflicts.VOICES_LEAD not in prompt


@pytest.mark.parametrize("refute", [False, True])
def test_an_answer_step_that_gives_nothing_is_called_once(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, refute: bool
) -> None:
    wiki = heater(bundle, llm, classifier)
    wiki.cfg.answer_refute = refute
    calls: list[str] = []

    def answer(ctx: Any, question: str, notes: Any) -> Any:
        calls.append(question)
        assert len(calls) == 1  # not asked again for ever

    wiki.steps = replace(wiki.steps, answer=answer)

    with pytest.raises(StepError):
        wiki.ask(ASKED)
    assert len(calls) == 1


@pytest.mark.parametrize("case", ["window", "unreadable"])
def test_one_note_read_stays_one_when_the_passages_bring_another(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    wiki = make_wiki(bundle, llm, classifier)
    wiki.cfg.answer_refute = True
    for note in wiki.store.load().all_notes():
        note.path.unlink()
    pad = "\n\n".join(f"Paragraph {i} tells of rows of tomatoes that grow beside a door." for i in range(60))
    second = None if case == "unreadable" else BARN
    copies = (("a", "2025-01-10", "Ann", SHED), ("b", "2025-06-02", "Bob", second))
    copied(wiki, "Greenhouse heater kept", f"{SHED}\n\n{BARN}\n\n{pad}", *copies)
    told = "Eve asked again about that greenhouse heater, kept dry, and nobody said a word."
    copied(wiki, "Keys", "Keys hang by a hook.", ("c", "2025-04-04", "Eve", told))
    chat = llm.chat

    def over(messages: Any, **kw: Any) -> Any:
        if conflicts.BY_DAY_LEAD in messages[-1]["content"]:
            raise PromptOverWindow(10)
        return chat(messages, **kw)

    monkeypatch.setattr(llm, "chat", over)
    scripted(classifier, CHANGED, score=0.0)
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(ASKED)

    assert len(answer.notes) == 2 and conflict_of(answer) == "none"  # the second only for its passage
    assert conflicts.CHANGED_HINT not in answer_prompt(llm)


def test_a_lost_copy_is_made_up_with_what_no_other_copy_holds() -> None:
    note = generated(f"{SHED}\n\n{BARN}", src("a", "2025-01-10"), src("b", "2025-06-02"))
    other = generated(ATTIC, src("d", "2025-04-01"), title="attic")

    def block(copy: str) -> str:
        return conflicts.by_day(ASKED, None, [note, other], lambda raw: None, {"/raw/a.md": copy}.get)

    assert f'- (no day): [N.md] says "{BARN}"' in block(SHED)
    assert f'- (no day): [N.md] says "{SHED}"' in block(f"{SHED}\n\n{BARN}")  # the whole body held: the closest of all of it


@pytest.mark.parametrize(("count", "share"), [(2, 4 * conflicts.TEXT_CHARS // 8), (5, conflicts.VOICE_CHARS)])
def test_many_lines_keep_a_length_that_holds_a_value(count: int, share: int) -> None:
    long = "The greenhouse heater " + "stays where it is " * 200
    notes = [generated(f"{SHED} {i}", *(src(f"{i}{j}", f"2025-0{i + 1}-0{j + 1}") for j in range(4)), title=f"n{i}") for i in range(count)]
    copies = {f"/raw/{i}{j}.md": long for i in range(count) for j in range(4)}

    lines = said(conflicts.by_day(ASKED, None, notes, lambda raw: None, copies.get).split("\n")[1:])

    assert [len(x) for x in lines] == [share] * (4 * count)
