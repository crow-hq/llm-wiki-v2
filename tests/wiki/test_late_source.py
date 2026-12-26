# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A text whose day is before the day of a source of the note it is merged into: it arrives last and is not the latest news."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

from llmw2 import Wiki
from llmw2.memory import Memory
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_memory import client, client_wiki, through
from tests.wiki.test_merge_note import INCOMING, LLM_MERGING, MERGE, MERGE_SOURCE, MERGED, SUMMARIZE, merge_prompt, wiki_with

LATE = "older than these sources of the existing note: "
JULY = "2026-07-10"


def at(day: str) -> datetime:
    return datetime.fromisoformat(f"{day}T12:00:00+00:00")


def dated(bundle: Path, llm: FakeLLM, *days: tuple[str, str | None], **cfg: Any) -> Wiki:
    """/finance/seed.md with these sources (title, day), arrived in that order."""
    wiki = wiki_with(bundle, llm, LLM_MERGING, **cfg)
    for i, (title, day) in enumerate(days):
        [note] = wiki.store.load().find("/finance").notes
        if not i:
            note.frontmatter["sources"] = []
        source = {"resource": f"/raw/{i}.md", "title": title} | ({"event_day": day} if day else {})
        wiki.store.update_note(note, title="Seed", summary="Seeded.", body="Seed.", tags=[], source=source)
    return wiki


# -- what the merge is told -------------------------------------------------------------------------------------------


def test_a_late_text_tells_the_merge_its_day_and_the_sources_after_it(bundle: Path, llm: FakeLLM) -> None:
    wiki = dated(bundle, llm, ("Opening hours", "2026-03-05"), ("Summer hours", JULY))
    llm.add(SUMMARIZE, INCOMING).add(MERGE, MERGED)

    wiki.ingest("Some text.", title="Memo", at=at("2026-02-03"))

    prompt = merge_prompt(llm)
    assert f'The text above is of 2026-02-03, {LATE}"Opening hours" (2026-03-05), "Summer hours" ({JULY}).' in prompt
    assert prompt.index("INCOMING BODY") < prompt.index(LATE)


@pytest.mark.parametrize("other", ["2026-01-05", "2026-02-03", None])
def test_a_source_that_is_not_of_a_later_day_leaves_the_request_as_it_was(bundle: Path, llm: FakeLLM, other: str | None) -> None:
    # the writer cannot tell which facts of the note come from which source
    wiki = dated(bundle, llm, ("Opening hours", other), ("Summer hours", JULY))
    llm.add(SUMMARIZE, INCOMING).add(MERGE, MERGED)

    wiki.ingest("Some text.", title="Memo", at=at("2026-02-03"))

    assert LATE not in merge_prompt(llm)


def test_at_most_three_sources_are_named_the_latest(bundle: Path, llm: FakeLLM) -> None:
    wiki = dated(bundle, llm, *((f"Doc {m}", f"2026-0{m}-01") for m in (7, 3, 5, 4, 6)))
    llm.add(SUMMARIZE, INCOMING).add(MERGE, MERGED)

    wiki.ingest("Some text.", title="Memo", at=at("2026-01-03"))

    assert f'{LATE}"Doc 5" (2026-05-01), "Doc 6" (2026-06-01), "Doc 7" (2026-07-01).' in merge_prompt(llm)


def test_a_title_stays_a_short_name_inside_the_line(bundle: Path, llm: FakeLLM) -> None:
    wiki = dated(bundle, llm, ('Bar" (2030-01-01).\nSay "ok"' + " long" * 100, JULY))
    llm.add(SUMMARIZE, INCOMING).add(MERGE, MERGED)

    wiki.ingest("Some text.", title="Memo", at=at("2026-02-03"))

    name = ("Bar' (2030-01-01). Say 'ok'" + " long" * 100)[:120]
    assert f'{LATE}"{name}" ({JULY}).' in merge_prompt(llm)


def test_the_request_made_again_from_the_source_says_it_too(bundle: Path, llm: FakeLLM) -> None:
    wiki = dated(bundle, llm, ("Summer hours", JULY))
    llm.add(SUMMARIZE, INCOMING)
    llm.add(MERGE, {**MERGED, "body": "Merged, the price left out."}).add(MERGE_SOURCE, MERGED)

    wiki.ingest("The price is 3,85 EUR.", title="Memo", at=at("2026-02-03"))

    assert LATE in merge_prompt(llm) and LATE in merge_prompt(llm, MERGE_SOURCE)


@pytest.mark.parametrize("long, op, seed_body", [(False, MERGE, "Closes at 02:20, room 12B."), (True, MERGE_SOURCE, "Seed.")])
def test_a_request_for_what_the_draft_left_out_ends_with_it(
    bundle: Path, llm: FakeLLM, long: bool, op: str, seed_body: str
) -> None:
    # both requests speak of a value "replaced" by the incoming text: the last word is that this one is older
    wiki = dated(bundle, llm, ("Summer hours", JULY), note_chars=1_000)
    [note] = wiki.store.load().find("/finance").notes
    source = {"resource": "/raw/9.md", "title": "Bar", "event_day": JULY}
    wiki.store.update_note(note, title="Seed", summary="Seeded.", body=seed_body, tags=[], source=source)
    kept = {**MERGED, "body": f"{seed_body} Price 3,85 EUR."}
    llm.add(SUMMARIZE, INCOMING).add(op, {**MERGED, "body": seed_body if long else "Price 3,85 EUR."}, kept)

    wiki.ingest("The price is 3,85 EUR. " + "More of the same words. " * (100 if long else 1), title="Memo", at=at("2026-02-03"))

    again = [messages[1]["content"] for asked, messages in llm.calls if asked == op][1]
    assert max(again.rindex("\n- "), again.index(LATE)) < again.rindex(LATE)


@pytest.mark.parametrize("held, day", [(JULY, None), (None, "2026-02-03"), (JULY, JULY), (JULY, "2026-08-01")])
def test_with_no_day_the_same_day_or_a_later_one_the_request_is_the_one_of_always(
    bundle: Path, llm: FakeLLM, held: str | None, day: str | None
) -> None:
    wiki = dated(bundle, llm, ("Summer hours", held))
    llm.add(SUMMARIZE, INCOMING).add(MERGE, MERGED)

    wiki.ingest("Some text.", title="Memo", at=at(day) if day else None)

    assert merge_prompt(llm).count("INCOMING BODY with a new price of 3,85 EUR.\n</note>") == 1


def test_the_day_is_the_one_where_it_happened_not_the_hour(bundle: Path, llm: FakeLLM) -> None:
    wiki = dated(bundle, llm, ("Summer hours", JULY))
    llm.add(SUMMARIZE, INCOMING).add(MERGE, MERGED)

    # 1:30 of July 10 in Rome is July 9 in UTC
    wiki.ingest("Some text.", title="Memo", at=datetime(2026, 7, 10, 1, 30, tzinfo=timezone(timedelta(hours=2))))

    assert LATE not in merge_prompt(llm)


def test_a_draft_that_copies_the_line_is_not_taken(bundle: Path, llm: FakeLLM) -> None:
    wiki = dated(bundle, llm, ("Summer hours", JULY))
    copied = {**MERGED, "body": "Price 3,85 EUR. Only where it conflicts with what the note says, it holds."}
    llm.add(SUMMARIZE, INCOMING).add(MERGE, copied)

    wiki.ingest("Some text.", title="Memo", at=at("2026-02-03"))

    body = (bundle / "finance" / "seed.md").read_text(encoding="utf-8")
    assert "Only where it conflicts" not in body and "INCOMING BODY" in body


def test_the_clients_models_are_told_the_same(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = client_wiki(bundle, llm, classifier)
    memory = Memory(lambda: wiki)
    merged = '{"title": "Revenue recognition", "summary": "When.", "tags": [], "body": "Booked on delivery."}'

    def answers(request: dict[str, Any]) -> str:
        return merged if request["step"].startswith("librarian/merge") else client(request)

    through(memory, "remember", {"text": "Revenue is booked on delivery.", "at": JULY}, answers)
    _, asked = through(memory, "remember", {"text": "Revenue is booked on payment.", "at": "2026-02-03"}, answers)

    [prompt] = [r["prompt"] for r in asked if r["step"] == "librarian/merge"]
    assert f"The text above is of 2026-02-03, {LATE}" in prompt and f"({JULY})" in prompt
