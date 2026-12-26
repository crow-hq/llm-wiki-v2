# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Revisions of documents in Chinese and Japanese, which put no spaces between words, and of a note whose merge was rejected."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from llmw2 import Candidate, NoteDraft, Origin, StepContext, StepError, Wiki, WikiConfig
from llmw2.agents import revisions
from llmw2.agents import steps_classic as classic
from llmw2.agents.librarian import IngestResult
from llmw2.bundle.tree import Folder, Note
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_revisions_replace import IDENTITY_OP, archive_files, kept, make_ctx, make_wiki, read, seed, source_of
from tests.wiki.test_steps import OFFLINE

# ruff: noqa: RUF001

CHINESE = (
    "# 保修政策\n\n本公司设立客户服务中心，负责处理所有来自华东地区的咨询与投诉。\n\n"
    "控制器从签收起保修12个月。故障件寄往维修站，返修单必须填写序列号。\n\n"
    "运输费用由供应商承担，但人为损坏的情况除外，客户需要自行支付往返运费。\n\n"
    "本政策自2026年3月12日起生效。所有返修记录保存五年，由质量部门每季度审核一次。\n"
)
CHINESE_NEW = CHINESE.replace("12个月", "24个月").replace("2026年3月12日", "2027年4月15日")
JAPANESE = "保証期間は納品日から12か月です。故障した部品は修理センターに送ってください。返品票には必ずシリアル番号を記入します。"
SHORT = "# 标题\n\n某项目的控制器从签收起保修12个月。故障件寄往维修站，返修单必须填写序列号。\n"
SHORT_NEW = SHORT.replace("12", "24")


# -- words, sentences and values ------------------------------------------------------------------------------------------


def test_text_with_spaces_has_the_words_it_had() -> None:
    text = f"Prezzo: è 1.200,50 €{chr(0xA0)}(IVA 22%)\tAB-12/3\n don’t “stop” — 보증 기간은 12개월입니다. Срок 5 лет."
    assert classic._TOKEN.findall(text) == text.split()


def test_only_the_unspaced_characters_are_words_of_their_own() -> None:
    differ = [c for c in map(chr, range(sys.maxunicode + 1)) if classic._TOKEN.findall(f"a{c}b") != f"a{c}b".split()]
    assert {"保", "の", "。", "，"} <= set(differ) and not {"a", "é", "Ж", "한", "“", "—"} & set(differ)
    assert all(classic._TOKEN.findall(f"a{c}b") == ["a", c, "b"] for c in differ)


@pytest.mark.parametrize("text", [CHINESE, JAPANESE])
def test_containment_of_an_unspaced_text(text: str) -> None:
    assert revisions.containment(text, text) == (1.0, 1.0)
    new_in_old, old_in_new = revisions.containment(text, text.replace("12", "24"))
    assert 0.6 < new_in_old < 1 and 0.6 < old_in_new < 1
    assert revisions.containment(CHINESE, JAPANESE) == (0.0, 0.0)


def test_sentences_end_at_a_full_width_stop() -> None:
    assert classic._sentences(["保修12个月。故障件寄往维修站！序列号？好"]) == ["保修12个月。", "故障件寄往维修站！", "序列号？", "好"]
    assert classic._sentences(["他说“可以。”然后离开。"]) == ["他说“可以。”然后离开。"]  # not inside a quotation


def test_the_value_that_changed_is_the_value_alone() -> None:
    assert revisions.value_changes(CHINESE, CHINESE_NEW) == [
        ("12", "24", "控制器从签收起保修24个月。"),
        ("2026年3月12", "2027年4月15", "本政策自2027年4月15日起生效。"),
    ]
    assert "- 控制器从签收起保修**24**个月。 (previously: 12)" in revisions.changes_section(CHINESE, CHINESE_NEW)
    assert revisions.value_changes(JAPANESE, JAPANESE.replace("12", "24")) == [("12", "24", "保証期間は納品日から24か月です。")]


def test_a_sentence_with_a_date_the_source_lacks_is_not_kept(bundle: Path, llm: FakeLLM) -> None:
    wiki = make_wiki(bundle, llm)
    old = "交货日期为2026年3月12日，编号9001。"

    assert kept(wiki, old, "确认2026年3月12日交货，编号9001。", "无。", set()) == [old]
    assert kept(wiki, old, "第12条适用于2026财年，编号9001。", "无。", set()) == []


def test_a_new_version_of_a_chinese_document_replaces_the_note(bundle: Path, llm: FakeLLM) -> None:
    text = CHINESE + "\n" + "".join(f"第{i}条规定各部门应当按照流程提交申请并保存相关文件。" for i in range(20, 40))
    wiki = make_wiki(bundle, llm)
    note = seed(wiki, text)

    assert revisions.same_document(make_ctx(wiki), note, source_of(text.replace("12个月", "24个月"))) is not None


# -- a merge whose draft cannot be used ---------------------------------------------------------------------------------------


def unusable(ctx: StepContext, note: Note, source: object) -> NoteDraft:
    raise StepError("merge", "no draft")


def same_note(ctx: StepContext, pool: list[Note], cand: Candidate) -> Note | None:
    return pool[0] if pool else None


def in_root(ctx: StepContext, root: Folder, cand: Candidate) -> classic.Route:
    return classic.Route(root, False, [root])


def twice(
    bundle: Path,
    llm: FakeLLM,
    old: str,
    new: str,
    *,
    ids: tuple[str, str] | None = None,
    classifier: FakeClassifier | None = None,
    revisions: str = "replace",
    merge: Callable[..., NoteDraft] = unusable,
    months: tuple[int, int] | None = None,
) -> IngestResult:
    """A file ingested, then another (or its new version) that matches the note, with a local writer whose `merge` fails."""
    steps = replace(OFFLINE, route=in_root, match=same_note, consolidate=lambda *a: True, merge=merge)
    writer = {"provider": "ollama", "model": "small", "base_url": "http://localhost:1234/v1"}
    wiki = Wiki(
        WikiConfig(bundle=bundle, mode="crow" if classifier else "classic", llm=writer, revisions=revisions),
        llm=llm,
        classifier=classifier,
        steps=steps,
    )
    wiki.init()
    first, second = (Origin("local", "", i) for i in ids) if ids else (None, None)
    earlier, later = ({"at": datetime(2026, m, 2, tzinfo=UTC), "fields": {f"month-{m}": "yes"}} for m in months) if months else ({}, {})
    wiki.ingest_file(old.encode(), "note.md", origin=first, **earlier)  # type: ignore[arg-type]
    return wiki.ingest_file(new.encode(), "note.md", origin=second, **later)  # type: ignore[arg-type]


ENGLISH = (
    "The controller of the project has a warranty of 12 months from delivery. Send faulty parts to the repair station with the "
    "serial number on the form."
)


@pytest.mark.parametrize("ids", [None, ("a/note.md", "a/note.md")], ids=["upload", "origin"])
@pytest.mark.parametrize(("old", "new"), [(SHORT, SHORT_NEW), (ENGLISH, ENGLISH.replace("12", "24"))], ids=["chinese", "english"])
def test_a_new_version_replaces_the_note_when_the_merge_is_rejected(
    bundle: Path, llm: FakeLLM, old: str, new: str, ids: tuple[str, str] | None
) -> None:
    result = twice(bundle, llm, old, new, ids=ids)

    note = read(bundle / result.note)
    assert result.action == "merged"
    assert old.strip() not in note.body and "24" in note.body and "(previously: 12)" in note.body
    [archived] = archive_files(bundle)
    assert note.frontmatter["previous_version"] == f"/{archived.relative_to(bundle).as_posix()}"
    assert "12" in read(archived).body


def test_an_earlier_version_that_arrives_after_leaves_that_note_as_it_was(bundle: Path, llm: FakeLLM) -> None:
    result = twice(bundle, llm, ENGLISH.replace("12", "24"), ENGLISH, months=(5, 3))

    note = read(bundle / result.note)
    assert result.action == "merged" and "24" in note.body and "12 months" not in note.body and archive_files(bundle) == []
    assert note.frontmatter["fields"] == {"month-5": "yes"} and len(note.frontmatter["sources"]) == 2


def test_a_return_to_a_text_that_had_arrived_late_is_no_retry(bundle: Path, llm: FakeLLM) -> None:
    steps = replace(OFFLINE, route=in_root, match=same_note, consolidate=lambda *a: True, merge=unusable)
    writer = {"provider": "ollama", "model": "small", "base_url": "http://localhost:1234/v1"}
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", llm=writer), llm=llm, steps=steps)
    wiki.init()
    new = ENGLISH.replace("12", "24")

    def given(text: str, month: int | None, version: str | None = None) -> tuple[str, bool]:
        origin = Origin("local", "", "note.md", version=version)
        done = wiki.ingest(text, title="note.md", origin=origin, at=datetime(2026, month, 2, tzinfo=UTC) if month else None)
        return done.action, "of 12 months" in read(bundle / done.note).body.split("## Changes")[0]

    assert [given(new, 5), given(ENGLISH, 3), given(ENGLISH, 3)] == [("created", False), ("merged", False), ("unchanged", False)]
    assert [given(ENGLISH, 6), given(ENGLISH, 6), given(ENGLISH, 3)] == [("merged", True), ("unchanged", True), ("unchanged", True)]
    assert [given(new, 7), given(ENGLISH, 3, "v1"), given(ENGLISH, 8, "v1")] == [("merged", False), ("merged", False), ("unchanged", False)]
    assert [given(ENGLISH, None), given(ENGLISH, None)] == [("merged", True), ("unchanged", True)]
    wiki.close()


def test_a_text_that_does_not_fit_the_merge_is_such_a_merge(bundle: Path, llm: FakeLLM) -> None:
    long = "\n\n".join(f"Clause {i} of the agreement says that party {i} pays the fee of {1000 + i} euro on time." for i in range(400))
    new = long.replace("Clause 7 ", "Clause 7, amended, ").replace("fee of 13", "charge of 23")

    result = twice(bundle, llm, long, new, merge=classic.merge)

    assert llm.calls == [] and result.action == "merged" and len(archive_files(bundle)) == 1
    assert "fee of 1350" not in read(bundle / result.note).body.split("## Changes from the previous version")[0]


def test_a_draft_that_copies_the_prompt_is_such_a_merge(bundle: Path, llm: FakeLLM) -> None:
    copied = {"title": "Note", "summary": "S.", "tags": [], "body": SHORT_NEW + classic.MERGE_LOST_NOTE}
    llm.add("librarian/merge", copied, copied)
    llm.add("librarian/merge_source", copied, copied)

    result = twice(bundle, llm, SHORT, SHORT_NEW, merge=classic.merge)

    body = read(bundle / result.note).body
    assert SHORT.strip() not in body and "(previously: 12)" in body and len(archive_files(bundle)) == 1


@pytest.mark.parametrize(
    "case",
    [
        {"ids": ("a/note.md", "b/note.md")},  # two files with one name, in two folders
        {"new": "An unrelated report on the harvest of 2031 in the northern valleys, with tables and no word on any warranty at all."},
        {"revisions": "merge"},
    ],
    ids=["another-file", "another-text", "option-merge"],
)
def test_otherwise_the_incoming_note_is_still_a_section(bundle: Path, llm: FakeLLM, case: dict[str, object]) -> None:
    given = {"new": ENGLISH.replace("12", "24"), **case}
    result = twice(bundle, llm, ENGLISH, **given)  # type: ignore[arg-type]

    body = read(bundle / result.note).body
    assert ENGLISH in body and str(given["new"]) in body
    assert archive_files(bundle) == []


@pytest.mark.parametrize(("changed", "replaced"), [(0.1, True), (0.9, False)])
def test_the_classifier_guards_that_replacement_too(
    bundle: Path, llm: FakeLLM, tracker: UsageTracker, changed: float, replaced: bool
) -> None:
    classifier = FakeClassifier(tracker, nouls={IDENTITY_OP: lambda question: changed})
    twice(bundle, llm, ENGLISH, ENGLISH.replace("12", "24"), classifier=classifier)

    assert classifier.ops.count(IDENTITY_OP) == 1
    assert bool(archive_files(bundle)) is replaced
