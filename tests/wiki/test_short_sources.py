# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""In CROW mode a short source with a title of its own is filed as it is, with no call to the writer; an answer reads the day of
such a note on the line a passage of a source has."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from datetime import UTC, datetime
from pathlib import Path

import pytest

from llmw2 import Origin, Source, Wiki, WikiConfig, config
from llmw2.agents import reading, steps_classic
from llmw2.agents.conflicts import voices
from llmw2.agents.prompts import Prompts
from llmw2.agents.steps import CROW, decision_hash
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_librarian_crow import MERGE, MODIFY, SUMMARIZE, add_folder, add_note, draft, to_fruit
from tests.wiki.test_librarian_crow import make_wiki as levels_wiki

SHORT = "# Shipping\n\nThe crates go by rail now. We ship on Friday.\n"
NAME = "librarian/name_folder"
AT = datetime(2026, 3, 4, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def short_source_of_the_library(monkeypatch: pytest.MonkeyPatch) -> None:
    """The size `conftest.py` sets to 0 for the rest of the suite."""
    monkeypatch.setattr(config, "SHORT_SOURCE", 1_500)


def prepare(wiki: Wiki, llm: FakeLLM, source: Source):
    llm.calls.clear()
    llm.replies[SUMMARIZE] = [draft("Written")]
    return wiki.librarian().prepare(source)


@pytest.mark.parametrize(
    ("source", "title"),
    [
        (Source(SHORT, "Shipping"), "Shipping"),
        (Source(SHORT, "2026 shipping"), "2026 shipping"),
        (Source(SHORT, "report_v2_final.pdf"), "Shipping"),  # a file name: the heading of the text
        (Source(SHORT, "26 new hire", file_name="26-new-hire.md"), "Shipping"),
        (Source("plain words. " * 3, "report_v2_final.pdf"), "Written"),  # no heading to take its place
        (Source(SHORT), "Written"),
        (Source("word " * 301, "Shipping"), "Written"),
    ],
)
def test_only_a_short_source_with_a_title_of_its_own_is_not_written(
    crow_wiki: Wiki, llm: FakeLLM, source: Source, title: str
) -> None:
    prepared = prepare(crow_wiki, llm, source)

    assert prepared.candidate.title == title
    assert llm.ops == ([SUMMARIZE] if title == "Written" else [])
    if title != "Written":
        assert prepared.candidate.body == source.text.strip()
        assert prepared.candidate.tags == []
        assert [(d.step, d.decider) for d in prepared.decisions] == [("summarize", "code")]


def test_the_summary_is_the_first_whole_sentences_and_a_long_title_is_cut_at_a_word(crow_wiki: Wiki, llm: FakeLLM) -> None:
    sentence = "The crates of the harbour go by rail from this week on."
    listed = prepare(crow_wiki, llm, Source(f"# Shipping\n\n{sentence} " * 1 + f"{sentence} " * 5, "Shipping")).candidate
    endless = prepare(crow_wiki, llm, Source("crate " * 100, "harbour " * 20)).candidate

    assert listed.summary == " ".join([sentence] * 3)
    assert endless.summary.endswith("crate…") and len(endless.summary) <= 200
    assert endless.title == " ".join(["harbour"] * 15)


@pytest.mark.parametrize("cfg", [{"mode": "classic"}, {"mode": "crow", "summarize": False}, {"mode": "crow", "short_source": 0}])
def test_classic_summarize_off_and_short_source_0_are_as_they_were(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, cfg: dict
) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, **cfg), llm=llm, classifier=classifier)

    prepared = prepare(wiki, llm, Source(SHORT, "Shipping"))

    assert llm.ops == ([] if cfg.get("summarize") is False else [SUMMARIZE])
    assert all("short source" not in str(d) for d in prepared.decisions)


def test_the_size_is_a_setting_and_part_of_the_decision_hash(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    def cfg(**env: str) -> WikiConfig:
        return WikiConfig.from_env({"OKF_BUNDLE": str(bundle), "OKF_MODE": "crow", **env})

    assert (cfg().short_source, cfg(OKF_SHORT_SOURCE="0").short_source) == (1_500, 0)
    ten = Wiki(cfg(OKF_SHORT_SOURCE="10"), llm=llm, classifier=classifier)
    prepare(ten, llm, Source("Ten chars.", "Shipping"))
    assert llm.ops == []
    prepare(ten, llm, Source("Eleven char", "Shipping"))
    assert llm.ops == [SUMMARIZE]
    hashes = {decision_hash(CROW, cfg(OKF_SHORT_SOURCE=n), Prompts()) for n in ("0", "10", "1500")}
    assert len(hashes) == 3 and decision_hash(CROW, cfg(), Prompts()) in hashes


def test_a_custom_summarize_step_is_the_one_that_runs(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = levels_wiki(bundle, llm, classifier)
    wiki.steps = wiki.steps.__class__(summarize=lambda ctx, s: steps_classic.summarize(ctx, s))

    prepare(wiki, llm, Source(SHORT, "Shipping"))

    assert llm.ops == [SUMMARIZE]


def test_a_second_version_of_a_short_source_revises_its_note(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = levels_wiki(bundle, llm, classifier, revisions="merge")
    llm.add(NAME, {"name": "ops", "description": "Operations."})
    origin = Origin("local", "", "shipping")
    first = wiki.ingest(SHORT, title="Shipping", origin=origin)
    classifier.add_choice("route", "ops", {"ops": 0.95}, 0.9).add_choice("route", "Here", {"Here": 0.95}, 0.9)
    classifier.add_choice("consolidate", MODIFY, {MODIFY: 0.95}, 0.9)
    llm.add(MERGE, draft("Shipping", body="The crates go by sea now."))

    second = wiki.ingest("# Shipping\n\nThe crates go by sea now.\n", title="Shipping", origin=origin)

    assert (second.action, second.note) == ("merged", first.note)
    assert llm.ops == [NAME, MERGE]


def test_a_short_source_on_the_subject_of_a_note_is_merged_into_it(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = levels_wiki(bundle, llm, classifier)
    add_folder(wiki, "/", "fruit", "Fruit and its prices.")
    add_note(wiki, "/fruit", "Apple")
    llm.add(MERGE, draft("Apple", body="# Overview\n\nMerged."))
    to_fruit(classifier)
    classifier.noul_scores["match"] = {'"Apple"': 0.9}
    classifier.add_choice("consolidate", MODIFY, {MODIFY: 0.95}, 0.9)

    result = wiki.ingest("Apples got dearer.", title="Apple prices")

    assert (result.action, result.note) == ("merged", "fruit/apple.md")
    assert llm.ops == [MERGE]


def test_a_note_that_is_its_source_is_read_with_its_day(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = levels_wiki(bundle, llm, classifier)
    llm.add(NAME, {"name": "ops", "description": "Operations."})
    filed = wiki.ingest(SHORT, title="Shipping", at=AT)
    note = wiki.store.read(filed.note)

    read = reading.with_passages("When do we ship?", [note], 20_000, [], wiki.store.raw_day)[0][0]

    assert read.main_body() == f"Source excerpt (2026-03-04):\n\n{SHORT.strip()}"
    assert note.main_body() == SHORT.strip()  # the file and the note read for it are as they were
    assert reading.dated(note, lambda raw: None) is note
    assert reading.dated(read, wiki.store.raw_day) is read  # not twice
    other = wiki.store.write_note(
        wiki.store.load(), title="Freight", summary="Freight.", body="We ship the crates on Monday.", tags=[],
        source={"resource": "/raw/seed.md", "title": "Seed"},
    )
    said = voices("When do we ship the crates?", [read, other])
    assert f"- 2026-03-04: [{note.rel}] says" in said
