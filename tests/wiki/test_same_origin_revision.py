# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A new version of a document already ingested (the same origin key) goes to the note that cites the earlier one, in whatever folder
the route would give the new text: the note is revised (or merged), none is made. Another origin is a document of its own, however
alike the text, and the sheets of a spreadsheet are each their own origin."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from dataclasses import replace
from pathlib import Path

from llmw2 import Origin, Source, StepContext, Wiki, WikiConfig
from llmw2.agents import steps_classic as classic
from llmw2.agents.data import Candidate
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import FakeLLM
from tests.wiki.test_remember import make as remember_wiki
from tests.wiki.test_revisions_replace import (
    CONSOLIDATE,
    FIND_MATCH,
    HERE,
    IDENTITY_OP,
    LEVELS,
    MERGE,
    MODIFY,
    NEW,
    NEW_FOLDER,
    OLD,
    ORIGIN_ID,
    REV_ORIGIN_ID,
    ROUTE,
    SUMMARIZE,
    TITLE,
    Scripted,
    archive_files,
    check_replaced,
    folder_of,
    make_wiki,
    merge_reply,
    read,
    ref_of,
    seed,
    summarize_reply,
)

NEW_NOTE = "New note"
SAME = Origin("local", "", ORIGIN_ID)
NOTE = "wholesale/wholesale-programme-review-2026.md"


def md_files(bundle: Path) -> list[str]:
    skipped = {".archive", "raw"}
    notes = (p for p in bundle.rglob("*.md") if p.name not in {"index.md", "log.md"} and not skipped & set(p.parts))
    return sorted(p.relative_to(bundle).as_posix() for p in notes)


def crow(bundle: Path, llm: FakeLLM, tracker: UsageTracker, route_to: str) -> tuple[Wiki, Scripted]:
    """A CROW wiki with the earlier version in /wholesale, an empty /other, and a classifier that routes a new text to `route_to`."""
    classifier = Scripted(tracker, {IDENTITY_OP: lambda state: 0.1})
    wiki = make_wiki(bundle, llm, classifier)
    seed(wiki, folder="/wholesale")
    folder_of(wiki, "/other")
    classifier.add_choice("route", route_to, {route_to: 0.9, NEW_FOLDER: 0.1}, 0.9)
    classifier.add_choice("route", HERE, {HERE: 0.9, NEW_FOLDER: 0.05, "None of these": 0.05}, 0.9)
    llm.add(SUMMARIZE, summarize_reply())
    return wiki, classifier


def test_classic_a_new_version_routed_elsewhere_revises_the_note_it_came_from(bundle: Path, llm: FakeLLM) -> None:
    wiki = make_wiki(bundle, llm)
    seed(wiki, folder="/wholesale")
    llm.add(SUMMARIZE, summarize_reply()).add(ROUTE, {"action": "new"})  # the route would open a folder for it, away from /wholesale
    llm.add("librarian/name_folder", {"name": "reviews", "description": "Reviews."})

    result = wiki.ingest(NEW, title=TITLE, origin=SAME)

    check_replaced(wiki, bundle, result, NOTE)
    assert md_files(bundle) == [NOTE]
    assert FIND_MATCH not in llm.ops and CONSOLIDATE not in llm.ops and MERGE not in llm.ops
    assert any(d.step == "match" and d.decider == "code" for d in result.decisions)


def test_crow_a_new_version_routed_elsewhere_revises_the_note_it_came_from(bundle: Path, llm: FakeLLM, tracker: UsageTracker) -> None:
    wiki, classifier = crow(bundle, llm, tracker, "other")

    result = wiki.ingest(NEW, title=TITLE, origin=SAME)

    check_replaced(wiki, bundle, result, NOTE)
    assert md_files(bundle) == [NOTE]
    assert IDENTITY_OP in classifier.ops and MERGE not in llm.ops
    assert result.folder == "/wholesale"
    assert wiki.store.load().find("other").notes == []


def test_a_new_version_is_merged_into_that_note_with_revisions_merge(bundle: Path, llm: FakeLLM, tracker: UsageTracker) -> None:
    classifier = Scripted(tracker)
    wiki = make_wiki(bundle, llm, classifier, revisions="merge")
    seed(wiki, folder="/wholesale")
    folder_of(wiki, "/other")
    classifier.add_choice("route", "other", {"other": 0.9, NEW_FOLDER: 0.1}, 0.9)
    classifier.add_choice("route", HERE, {HERE: 0.9, NEW_FOLDER: 0.05, "None of these": 0.05}, 0.9)
    classifier.add_choice("consolidate", MODIFY, {MODIFY: 0.9}, 0.9)
    llm.add(SUMMARIZE, summarize_reply()).add(MERGE, merge_reply())

    result = wiki.ingest(NEW, title=TITLE, origin=SAME)

    assert (result.action, result.note) == ("merged", NOTE)
    assert md_files(bundle) == [NOTE] and "MERGEDBYLLM" in read(bundle / NOTE).body
    assert archive_files(bundle) == []


def test_another_origin_with_the_same_text_is_a_new_note_where_it_is_routed(bundle: Path, llm: FakeLLM, tracker: UsageTracker) -> None:
    wiki, _ = crow(bundle, llm, tracker, "other")

    result = wiki.ingest(NEW, title=TITLE, origin=Origin("local", "", REV_ORIGIN_ID))

    assert result.action == "created" and result.folder == "/other"
    assert len(md_files(bundle)) == 2 and archive_files(bundle) == []
    assert "previous_version" not in read(bundle / NOTE).frontmatter


def test_classic_another_origin_with_the_same_text_is_a_new_note(bundle: Path, llm: FakeLLM) -> None:
    wiki = make_wiki(bundle, llm)
    seed(wiki, folder="/wholesale")
    llm.add(SUMMARIZE, summarize_reply()).add(ROUTE, {"action": "new"})
    llm.add("librarian/name_folder", {"name": "reviews", "description": "Reviews."})

    result = wiki.ingest(NEW, title=TITLE, origin=Origin("local", "", REV_ORIGIN_ID))

    assert result.action == "created" and len(md_files(bundle)) == 2


def test_a_text_without_origin_is_filed_by_the_route(bundle: Path, llm: FakeLLM, tracker: UsageTracker) -> None:
    wiki, _ = crow(bundle, llm, tracker, "other")

    result = wiki.ingest(NEW, title=TITLE)

    assert result.action == "created" and result.folder == "/other"


def test_each_sheet_of_a_spreadsheet_goes_to_its_own_note(bundle: Path, llm: FakeLLM, tracker: UsageTracker) -> None:
    classifier = Scripted(tracker, {IDENTITY_OP: lambda state: 0.1})
    wiki = make_wiki(bundle, llm, classifier)
    budget = seed(wiki, folder="/wholesale", origin_id="plan.xlsx#Budget", title=TITLE, note_title=TITLE)
    second = "# Overview\n\nSECOND.\n"
    other = seed(wiki, folder="/other", origin_id="plan.xlsx#Budget 2", title="Other sheet", note_title="Other sheet", body=second)
    classifier.add_choice("route", HERE, {HERE: 0.9, NEW_FOLDER: 0.05, "None of these": 0.05}, 0.9)
    llm.add(SUMMARIZE, summarize_reply())

    result = wiki.ingest(NEW, title=TITLE, origin=Origin("local", "", "plan.xlsx#Budget"))

    assert result.note == budget.rel and result.action == "merged"  # the key "#Budget 2" is another sheet, not a prefix match
    assert "SECOND" in read(bundle / other.rel).body and "previous_version" not in read(bundle / other.rel).frontmatter


def test_a_sheet_nothing_cites_yet_is_routed_as_before(bundle: Path, llm: FakeLLM, tracker: UsageTracker) -> None:
    wiki, _ = crow(bundle, llm, tracker, "other")

    result = wiki.ingest(NEW, title=TITLE, origin=Origin("local", "", "plan.xlsx#Budget"))

    assert result.action == "created" and result.folder == "/other"


def test_a_closed_folder_is_not_entered_by_a_new_version(bundle: Path, llm: FakeLLM, tracker: UsageTracker) -> None:
    wiki, _ = crow(bundle, llm, tracker, "other")
    wiki.set_routable("/wholesale", False)

    result = wiki.ingest(NEW, title=TITLE, origin=SAME)

    assert result.action == "created" and result.folder == "/other"
    assert read(bundle / NOTE).frontmatter.get("previous_version") is None


def test_a_note_moved_by_hand_is_revised_where_it_now_is(bundle: Path, llm: FakeLLM, tracker: UsageTracker) -> None:
    wiki, _ = crow(bundle, llm, tracker, "wholesale")  # the route would take the new version back to /wholesale
    wiki.move_note(NOTE, "/other")

    result = wiki.ingest(NEW, title=TITLE, origin=SAME)

    check_replaced(wiki, bundle, result, "other/wholesale-programme-review-2026.md")
    assert md_files(bundle) == ["other/wholesale-programme-review-2026.md"]


def test_a_key_given_to_remember_makes_its_second_text_a_new_version_in_the_same_note(bundle: Path) -> None:
    wiki, _ = remember_wiki(bundle)
    try:
        first = wiki.remember("topic: robots-1\nFirst version.", key="current-task")
        first.wait(30)
        second = wiki.remember("topic: robots-1\nSecond version.", key="current-task")
        second.wait(30)

        notes = wiki.store.load().all_notes()
        assert len(notes) == 1 and len(notes[0].frontmatter["sources"]) == 2
    finally:
        wiki.close()


def test_a_key_reused_for_another_subject_is_filed_as_any_document_when_consolidate_refuses(
    bundle: Path, llm: FakeLLM, tracker: UsageTracker
) -> None:
    wiki, classifier = crow(bundle, llm, tracker, "other")
    classifier.add_choice("consolidate", NEW_NOTE, {MODIFY: 0.1, NEW_NOTE: 0.9}, 0.9)

    result = wiki.ingest(NEW, title="Something else entirely", origin=SAME)  # the title differs: no revision

    assert result.action == "created" and result.folder == "/other"
    assert len(md_files(bundle)) == 2 and archive_files(bundle) == []
    assert "previous_version" not in read(bundle / NOTE).frontmatter and MERGE not in llm.ops


def test_another_title_is_merged_into_the_note_when_consolidate_agrees(bundle: Path, llm: FakeLLM, tracker: UsageTracker) -> None:
    wiki, classifier = crow(bundle, llm, tracker, "other")
    classifier.add_choice("consolidate", MODIFY, {MODIFY: 0.9, NEW_NOTE: 0.1}, 0.9)
    llm.add(MERGE, merge_reply())

    result = wiki.ingest(NEW, title="Something else entirely", origin=SAME)

    assert (result.action, result.note) == ("merged", NOTE)
    assert md_files(bundle) == [NOTE] and "MERGEDBYLLM" in read(bundle / NOTE).body and archive_files(bundle) == []


def test_fields_of_the_document_that_conflict_with_the_note_send_it_the_usual_way(
    bundle: Path, llm: FakeLLM, tracker: UsageTracker
) -> None:
    classifier = Scripted(tracker, {IDENTITY_OP: lambda state: 0.1})
    wiki = make_wiki(bundle, llm, classifier)
    ref = ref_of(wiki, OLD, title=TITLE, origin_id=ORIGIN_ID)
    wiki.store.write_note(
        folder_of(wiki, "/wholesale"), title=TITLE, summary="The review.", body="# Overview\n\nAlice.\n", tags=[], source=ref,
        fields={"owner": "alice"},
    )
    folder_of(wiki, "/other")
    classifier.add_choice("route", "other", {"other": 0.9, NEW_FOLDER: 0.1}, 0.9)
    classifier.add_choice("route", HERE, {HERE: 0.9, NEW_FOLDER: 0.05, "None of these": 0.05}, 0.9)
    llm.add(SUMMARIZE, summarize_reply())

    result = wiki.ingest(NEW, title=TITLE, origin=SAME, fields={"owner": "bob"})

    assert result.action == "created" and result.folder == "/other"
    assert len(md_files(bundle)) == 2 and "previous_version" not in read(bundle / NOTE).frontmatter


def test_fields_of_the_document_that_agree_with_the_note_keep_the_note(bundle: Path, llm: FakeLLM, tracker: UsageTracker) -> None:
    classifier = Scripted(tracker, {IDENTITY_OP: lambda state: 0.1})
    wiki = make_wiki(bundle, llm, classifier)
    ref = ref_of(wiki, OLD, title=TITLE, origin_id=ORIGIN_ID)
    wiki.store.write_note(
        folder_of(wiki, "/wholesale"), title=TITLE, summary="The review.", body="# Overview\n\nAlice.\n", tags=[], source=ref,
        fields={"owner": "alice"},
    )
    llm.add(SUMMARIZE, summarize_reply())
    classifier.add_choice("route", HERE, {HERE: 0.9, NEW_FOLDER: 0.05, "None of these": 0.05}, 0.9)

    result = wiki.ingest(NEW, title=TITLE, origin=SAME, fields={"owner": "alice"})

    assert (result.action, result.note) == ("merged", NOTE)


def test_the_newest_note_of_the_origin_in_a_closed_folder_sends_the_document_the_usual_way(
    bundle: Path, llm: FakeLLM, tracker: UsageTracker
) -> None:
    wiki, _ = crow(bundle, llm, tracker, "other")
    ref = ref_of(wiki, "A later copy.", title=TITLE, origin_id=ORIGIN_ID)  # a second note cites a newer copy of the key
    wiki.store.write_note(folder_of(wiki, "/closed"), title="Later", summary="Later.", body="# Later\n\nLater.\n", tags=[], source=ref)
    wiki.set_routable("/closed", False)

    result = wiki.ingest(NEW, title=TITLE, origin=SAME)  # the older note is not taken in its place

    assert result.action == "created" and result.folder == "/other"
    assert len(md_files(bundle)) == 3 and archive_files(bundle) == []


def test_a_note_turned_down_twice_is_not_asked_about_again_by_the_usual_way(bundle: Path, llm: FakeLLM, tracker: UsageTracker) -> None:
    wiki, classifier = crow(bundle, llm, tracker, "wholesale")  # the route takes the new text to the folder of the note it has just refused
    classifier.add_choice("consolidate", NEW_NOTE, {MODIFY: 0.1, NEW_NOTE: 0.9}, 0.9)

    result = wiki.ingest(NEW, title="Something else entirely", origin=SAME)

    assert result.action == "created" and len(md_files(bundle)) == 2
    assert classifier.ops.count("consolidate") == 1 and not any(op.startswith("revise") for op in classifier.ops)
    assert [d.step for d in result.decisions].count("route") <= 2 and not any(
        d.step == "match" and "cites the origin" in d.choice for d in result.decisions
    )


def test_fields_a_step_added_do_not_keep_the_note_from_its_origin(bundle: Path, llm: FakeLLM, tracker: UsageTracker) -> None:
    def summarize(ctx: StepContext, source: Source) -> Candidate:
        found = classic.summarize(ctx, source)
        return replace(found, fields={"owner": "bob"})  # a field a step added, in conflict with the note's

    classifier = Scripted(tracker, {IDENTITY_OP: lambda state: 0.1})
    config = WikiConfig(bundle=bundle, mode="crow", revisions="replace")
    wiki = Wiki(config, llm=llm, classifier=classifier, steps=replace(LEVELS, summarize=summarize))
    wiki.init()
    ref = ref_of(wiki, OLD, title=TITLE, origin_id=ORIGIN_ID)
    wiki.store.write_note(
        folder_of(wiki, "/wholesale"), title=TITLE, summary="The review.", body="# Overview\n\nAlice.\n", tags=[], source=ref,
        fields={"owner": "alice"},
    )
    llm.add(SUMMARIZE, summarize_reply())

    result = wiki.ingest(NEW, title=TITLE, origin=SAME)  # no route is asked: the note is taken at once

    assert (result.action, result.note) == ("merged", NOTE)
    assert read(bundle / NOTE).frontmatter["fields"]["owner"] == "bob"  # laid over the note's, as for any merge
