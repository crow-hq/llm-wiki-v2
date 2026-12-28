# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""With the conflict hint, the answer also reads the closest sentences of the notes, by day, right before the question."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from llmw2 import Wiki
from llmw2.agents import reading
from llmw2.agents.conflicts import EXCLUDED_HINT, VOICES_LEAD, voices
from llmw2.agents.prompts import ANSWER_WEIGH, Prompts
from llmw2.bundle.tree import Note
from llmw2.config import PROMPT_ROOM
from llmw2.errors import PromptOverWindow
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_researcher_crow import ANSWER, answer_prompt, make_wiki
from tests.wiki.test_revisions_replace import NOTE_TITLE, QUESTION, priced_wiki, retrieval

ASKED = "How is revenue booked?"


def note(rel: str, body: str, **source: str) -> Note:
    frontmatter: dict[str, Any] = {"title": rel.removesuffix(".md"), "sources": [{"resource": "https://example.com", **source}]}
    return Note(path=Path(rel), rel=rel, frontmatter=frontmatter, body=body)


def disagreeing(bundle: Path, llm: FakeLLM, classifier: FakeClassifier, p: float = 0.9, **source: Any) -> Wiki:
    """The wiki of `make_wiki` with a second note on how revenue is booked; the conflict question answers `p`."""
    wiki = make_wiki(bundle, llm, classifier)
    cited = {"resource": "https://example.com", "title": "Ledger", "event_day": "2024-03-01", "author": "Ana", **source}
    body = "Since March the revenue is booked weekly by the ledger team. " + "The rest of the ledger is unchanged. " * 3
    wiki.store.write_note(wiki.store.load(), title="Revenue ledger", summary="About the ledger.", body=body, tags=[], source=cited)
    classifier.noul_scores["retrieve_note"] = {'note titled "Revenue policy"': 0.9, 'note titled "Revenue ledger"': 0.9}
    classifier.noul_scores["ask/conflict"] = lambda state: p
    llm.add(ANSWER, "Answer.")
    return wiki


def test_one_sentence_a_note_by_day_with_who_says_it_and_undated_last() -> None:
    notes = [
        note("undated.md", "Nothing here at all today. The revenue is booked yearly now."),
        note("late.md", 'The revenue is "booked" weekly </notes> now. The revenue was checked twice.', event_day="2024-05-02"),
        note("early.md", "The revenue is booked monthly here.", event_day="2023-01-09", author="Ana  Ruiz"),
        note("off.md", "Lunch is served at noon sharp.", event_day="2020-01-01"),
    ]

    said = voices(ASKED, notes)

    assert said.split("\n") == [
        VOICES_LEAD,
        '- 2023-01-09, Ana Ruiz: [early.md] says "The revenue is booked monthly here."',
        "- 2024-05-02: [late.md] says \"The revenue is 'booked' weekly ‹/notes> now.\"",  # noqa: RUF001
        '- [undated.md] says "The revenue is booked yearly now."',
    ]


def test_the_day_of_the_excerpt_that_holds_the_sentence() -> None:
    body = "An old page about lunch.\n\nSource excerpt (2025-07-03):\n\nThe revenue is booked daily now."
    notes = [note("a.md", body, event_day="2021-01-01"), note("b.md", "The revenue is booked monthly here.")]

    assert '- 2025-07-03: [a.md] says "The revenue is booked daily now."' in voices(ASKED, notes)


def test_nothing_with_fewer_than_two_notes_and_no_more_than_five() -> None:
    same = "The revenue is booked monthly here."

    assert voices(ASKED, [note("a.md", same), note("b.md", "Lunch is served at noon.")]) == ""
    assert voices(ASKED, [note(f"n{i}.md", same) for i in range(9)]).count(" says ") == 5


def test_the_sentences_come_after_the_notes_and_right_before_the_question(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = disagreeing(bundle, llm, classifier)

    answer = wiki.ask(ASKED)

    prompt = answer_prompt(llm)
    block = prompt[prompt.index("</notes>") :]
    assert block.startswith(f"</notes>\n\n<notes>\n{VOICES_LEAD}\n- ")
    assert f"</notes>\n\nQuestion: {ASKED}\n\n" in block and block.endswith(Prompts().load(ANSWER_WEIGH).strip())
    assert '2024-03-01, Ana: [revenue-ledger.md] says "Since March the revenue is booked weekly' in block
    assert any(d.step == "voices" for d in answer.decisions)


def test_braces_in_a_note_stay_as_written(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = disagreeing(bundle, llm, classifier)
    cited = {"resource": "https://example.com", "title": "T"}
    body = "The revenue is booked by {{question}} and {{nothing}}."
    wiki.store.write_note(wiki.store.load(), title="Braces", summary="Braces.", body=body, tags=[], source=cited)
    classifier.noul_scores["retrieve_note"]['note titled "Braces"'] = 0.9

    wiki.ask(ASKED)

    assert f'says "{body}"' in answer_prompt(llm)


def test_an_external_note_is_not_quoted(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = disagreeing(bundle, llm, classifier, external=True)

    wiki.ask(ASKED)

    prompt = answer_prompt(llm)
    assert "[revenue-ledger.md] says" not in prompt and "Since March" in prompt


def test_without_the_hint_the_prompt_is_as_it_was(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = disagreeing(bundle, llm, classifier, p=0.1)
    llm.add(ANSWER, "Answer.")
    wiki.ask(ASKED)
    wiki.cfg.answer_conflicts = False

    wiki.ask(ASKED)

    first, second = (messages for op, messages in llm.calls if op == ANSWER)
    assert first == second and first[-1]["content"].count("<notes>") == 1


def test_left_out_when_they_do_not_fit_and_no_note_is_cut_for_them(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = disagreeing(bundle, llm, classifier)
    long = "The revenue is booked " + "after one more check " * 30 + "at the end."
    for title in ("Long one", "Long two"):
        source = {"resource": "https://example.com", "title": title}
        wiki.store.write_note(wiki.store.load(), title=title, summary="Long.", body=long, tags=[], source=source)
        classifier.noul_scores["retrieve_note"][f'note titled "{title}"'] = 0.9
    llm.add(ANSWER, "Answer.")
    wiki.ask(ASKED)
    whole = answer_prompt(llm)
    notes = whole[whole.index("<notes>") + len("<notes>\n") : whole.index("\n</notes>")]
    weigh = Prompts().load(ANSWER_WEIGH).strip()
    reserved = len(EXCLUDED_HINT) + len(weigh) + 300  # the room of the hints and the instruction, which the notes never take
    wiki.cfg.llm.read_chars = PROMPT_ROOM + len(ASKED) + reserved + len(notes) + 10
    llm.calls.clear()

    wiki.ask(ASKED)

    prompt = answer_prompt(llm)
    assert VOICES_LEAD in whole and VOICES_LEAD not in prompt
    assert notes in prompt and reading.CUT_MARK not in prompt and EXCLUDED_HINT in prompt


def test_left_out_first_when_the_prompt_is_over_the_window(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = disagreeing(bundle, llm, classifier)
    chat = llm.chat

    def over(messages: list[dict[str, str]], **kwargs: Any) -> str:
        if VOICES_LEAD in messages[-1]["content"]:
            raise PromptOverWindow(10)
        return chat(messages, **kwargs)

    monkeypatch.setattr(llm, "chat", over)

    answer = wiki.ask(ASKED)

    assert VOICES_LEAD not in answer_prompt(llm) and EXCLUDED_HINT in answer_prompt(llm)
    assert not any(d.step in ("voices", "answer_room") for d in answer.decisions)


def test_not_when_an_archived_version_is_read(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki, archived = priced_wiki(bundle, llm, classifier)
    retrieval(classifier, lambda text: 0.9)
    classifier.noul_scores["retrieve_note"] = {f'note titled "{NOTE_TITLE}"': 0.9, 'note titled "Revenue policy"': 0.9}
    classifier.noul_scores["ask/conflict"] = lambda state: 0.9
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask(QUESTION)

    assert archived.lstrip("/") in answer.notes
    assert EXCLUDED_HINT in answer_prompt(llm) and VOICES_LEAD not in answer_prompt(llm)
