# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`reading.stable_order(..., sources_last=True)` (with `answer_sources`): the passages of the sources come after the notes, the notes
read whole first, then those read in part, the best note last as it is; off, the order is the one it was. No model."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from llmw2.agents import reading
from llmw2.bundle.tree import Note

DATED = reading.PASSAGE_LABEL.format(day="2024-05-01")
UNDATED = reading.PASSAGE_UNDATED


def note(rel: str, body: str) -> Note:
    return Note(Path(rel), rel, {"title": rel.upper(), "description": f"about {rel}"}, body)


def read(notes: list[Note], passages: dict[str, list[str]], others: Sequence[Note] = ()) -> list[Note]:
    """`notes` with `passages` (note path -> blocks, each with its line) under them, as `with_passages` gives them; `others`: notes
    read only for their passages, after them."""
    by_rel = {n.rel: n for n in [*notes, *others]}
    taken = [(reading.Copy(f"/raw/{rel}", "", by_rel[rel]), i, block) for rel, blocks in passages.items() for i, block in enumerate(blocks)]
    return reading._with_blocks(list(notes), taken)


def notes() -> list[Note]:
    return read(
        [
            note("z/best.md", "Best text."),  # ranked first
            note("c/with.md", "C text.\n\nC more."),
            note("b/whole.md", "B text."),
            note("a/part.md", f"A start.\n\n{reading.CUT_MARK}\n\nA end."),
            note("e/part.md", f"E start.\n\n{reading.CUT_MARK}"),
        ],
        {
            "z/best.md": [f"{DATED}\n\nbest passage"],
            "c/with.md": [f"{DATED}\n\nc passage one", f"{UNDATED}\n\nc passage two"],
            "a/part.md": [f"{UNDATED}\n\na passage"],
            "d/only.md": [f"{DATED}\n\nd passage"],
        },
        [note("d/only.md", "D text, not read.")],
    )


def render(order: list[Note]) -> str:  # as the answer's template gets them (`steps_classic.answer`)
    return "\n\n".join(f"### {n.rel}\n\n{n.full_text()}" for n in order)


def old_order(given: list[Note]) -> list[Note]:
    first, *rest = given
    return [*sorted(rest, key=lambda n: n.rel), first]


def test_off_is_the_order_it_was_byte_for_byte():
    given = notes()
    assert render(reading.stable_order(given)) == render(old_order(given))
    assert render(reading.stable_order(given, sources_last=False)) == render(old_order(given))
    assert all(a is b for a, b in zip(reading.stable_order(given), old_order(given), strict=True))


def test_on_whole_then_in_part_then_passages_then_the_best():
    order = reading.stable_order(notes(), sources_last=True)
    heads = [(n.rel, type(n).__name__) for n in order]
    assert heads == [
        ("b/whole.md", "Note"), ("c/with.md", "Note"),  # read whole, by path
        ("a/part.md", "Note"), ("e/part.md", "Note"),  # read in part, by path
        ("a/part.md", "_Passages"), ("c/with.md", "_Passages"), ("d/only.md", "_WithPassages"),  # passages, by path
        ("z/best.md", "_WithPassages"),  # the best, as it was
    ]
    text = render(order)
    assert text.endswith(f"### z/best.md\n\nTitle: Z/BEST.MD\nSummary: about z/best.md\n\nBest text.\n\n{DATED}\n\nbest passage")
    assert f"### c/with.md\n\n{DATED}\n\nc passage one\n\n{UNDATED}\n\nc passage two" in text  # the passages under "### path" alone
    assert f"### d/only.md\n\nTitle: D/ONLY.MD\nSummary: about d/only.md\n\n{DATED}\n\nd passage" in text  # with its title
    assert text.index("C more.") < text.index("A start.") < text.index("c passage one")


def test_on_loses_and_repeats_nothing():
    given = notes()
    order = reading.stable_order(given, sources_last=True)
    paragraphs = lambda ns: Counter(p for n in ns for p in n.body.split("\n\n"))  # noqa: E731
    assert paragraphs(order) == paragraphs(given)
    titles = [line for line in render(order).splitlines() if line.startswith("Title: ")]
    assert sorted(titles) == sorted(f"Title: {n.title}" for n in given)  # each note's title and summary once
    assert {n.rel for n in order} == {n.rel for n in given}
    assert [n.body for n in given] == [n.body for n in notes()]  # the notes given are untouched


def test_on_without_passages_keeps_every_note_whole():
    given = [note("b.md", "B."), note("a.md", f"A.\n\n{reading.CUT_MARK}"), note("c.md", "C.")]
    order = reading.stable_order(given, sources_last=True)
    assert [n.rel for n in order] == ["c.md", "a.md", "b.md"]
    assert all(a is b for a, b in zip(order, [given[2], given[1], given[0]], strict=True))


def test_a_note_that_says_source_excerpt_itself_is_not_split():
    given = [note("b.md", "B."), note("a.md", f"A quotes a passage.\n\n{UNDATED}\n\nas its own text."), note("c.md", "C.")]
    order = reading.stable_order(given, sources_last=True)
    assert [n.rel for n in order] == ["a.md", "c.md", "b.md"] and order[0] is given[1]


def test_the_rows_of_a_sheet_after_the_passages_go_with_them():
    (given,) = read([note("a.md", "A text.")], {"a.md": [f"{UNDATED}\n\na passage"]})
    with_rows = replace(given, body=f"{given.body}\n\nRows: 1, 2")  # as `Researcher._with_rows` adds them
    first = note("z.md", "Z.")
    text, passages = reading.stable_order([first, with_rows], sources_last=True)[:2]
    assert text.body == "A text." and passages.full_text() == f"{UNDATED}\n\na passage\n\nRows: 1, 2"
