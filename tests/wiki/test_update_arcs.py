# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Update arcs (`agents.arcs`): CROW's match asks, in its own request, whether a new document changes the notes that share rare values
with it and how; the code writes `changes` and `changed_by` (an arc inside a note after a merge, `checked_on` only in a wiki with arcs);
the answer follows `changed_by` and reads a status line that no prompt of the ingestion ever holds."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.agents import arcs, steps_crow
from llmw2.agents.data import Candidate
from llmw2.agents.prompts import UPDATE, Prompts
from llmw2.agents.researcher import UPDATES_MOST, UPDATES_PER_NOTE
from llmw2.agents.steps import CLASSIC, CROW, StepContext, decision_hash
from llmw2.agents.steps_crow import JOINT_OP
from llmw2.bundle.document import OKFDocument
from llmw2.bundle.tree import Folder, Note
from llmw2.config import CrowConfig
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import FakeClassifier, FakeLLM

HERE, MODIFY, NEW_NOTE = "Here", "Modify", "New note"
SUMMARIZE, MERGE, ANSWER = "librarian/summarize", "librarian/merge", "researcher/answer"
CODE = "ZK-4471"
LEDGER = "beta/beta-ledger.md"
AT = datetime(2021, 5, 4, 10, 0, tzinfo=UTC)
DAY = "2021-05-04"
LEVELS = replace(CROW, name="levels", route=steps_crow._route_by_levels)  # the per-level walk: routes scripted one Choice per level


def draft(title: str, body: str) -> dict[str, Any]:
    return {"title": title, "summary": f"What {title} says.", "tags": [], "body": body}


def make(bundle: Path, llm: FakeLLM, classifier: FakeClassifier, *, mode: str = "crow") -> Wiki:
    """alpha holds two notes; beta, a distant folder, a ledger holding CODE (found only by rare values)."""
    steps = LEVELS if mode == "crow" else CLASSIC
    wiki = Wiki(WikiConfig(bundle=bundle, mode=mode), llm=llm, classifier=classifier if mode == "crow" else None, steps=steps)
    wiki.init()
    for name in ("alpha", "beta"):
        wiki.store.create_folder(wiki.store.load().find("/"), name, f"{name} things.")
    for folder, title, body in (
        ("/alpha", "Alpha note", "# Overview\n\nSeeded."),
        ("/alpha", "Alpha two", "# Overview\n\nAlso seeded."),
        ("/beta", "Beta ledger", f"# Overview\n\nThe ledger lists {CODE}."),
    ):
        source = {"resource": "/raw/s.md", "title": "S"}
        wiki.store.write_note(wiki.store.load().find(folder), title=title, summary=f"About {title}.", body=body, tags=[], source=source)
    return wiki


def route_to(classifier: FakeClassifier, folder: str) -> None:
    classifier.add_choice("route", folder, {folder: 0.9, "New subfolder": 0.1}, 0.9)
    classifier.add_choice("route", HERE, {HERE: 0.9, "New subfolder": 0.05, "None of these": 0.05}, 0.9)


def front(wiki: Wiki, rel: str) -> dict[str, Any]:
    return OKFDocument.read(wiki.store.root / rel).frontmatter


def file_bytes(bundle: Path) -> dict[str, bytes]:
    return {p.relative_to(bundle).as_posix(): p.read_bytes() for p in sorted(bundle.rglob("*.md")) if ".llmw2" not in p.parts}


# -- ingestion -------------------------------------------------------------------------------------------------------


def test_a_document_that_replaces_a_note_writes_both_arcs_in_the_match_request(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make(bundle, llm, classifier)
    route_to(classifier, "alpha")
    llm.add(SUMMARIZE, draft("New ledger", f"# Overview\n\nThe new ledger replaces {CODE}."))
    classifier.noul_scores["update"] = {'"Beta ledger"': 0.9}
    classifier.add_choice("update", "replace", {"amend": 0.1, "replace": 0.8, "withdraw": 0.1}, 0.8)

    result = wiki.ingest(f"The new ledger replaces {CODE}.", title="New ledger 2021", at=AT)

    assert result.action == "created"
    new = result.note
    assert front(wiki, new)["changes"] == [{"note": LEDGER, "type": "replaces", "title": "Beta ledger", "on": DAY}]
    assert front(wiki, LEDGER)["changed_by"] == [{"note": new, "type": "replaces", "title": "New ledger", "on": DAY}]
    assert "checked_on" not in front(wiki, "alpha/alpha-note.md")  # not a candidate: no value in common
    # one request: the match, the relate questions and the two questions about the ledger, the Noul and the Choice
    assert JOINT_OP in classifier.ops and "update" not in classifier.ops and "relate" not in classifier.ops
    joint = next(qs for o, _, qs in classifier.calls if o == JOINT_OP)
    asked = {k: q for k, q in joint.items() if k[0] in "uv"}
    assert sorted(asked) == ["u0", "v0"] and asked["v0"]["type"] == "choice"
    assert '"Beta ledger" (source: S), summarized as "About Beta ledger."' in asked["u0"]["instructions"]
    assert list(asked["v0"]["criteria"]) == ["amend", "replace", "withdraw"]
    assert next(d for d in result.decisions if d.step == "updates").scores == {LEDGER: 0.9}


def test_a_document_merged_into_the_note_it_replaces_writes_an_arc_inside_it(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make(bundle, llm, classifier)
    route_to(classifier, "beta")
    llm.add(SUMMARIZE, draft("Ledger 2", f"# Overview\n\nThe ledger now lists {CODE} twice."))
    llm.add(MERGE, draft("Beta ledger", f"# Overview\n\nThe ledger lists {CODE} twice."))
    classifier.noul_scores["match"] = {'"Beta ledger"': 0.9}
    classifier.noul_scores["update"] = {'"Beta ledger"': 0.9}
    classifier.add_choice("update", "replace", {"replace": 0.9}, 0.9)
    classifier.add_choice("consolidate", MODIFY, {MODIFY: 0.9, NEW_NOTE: 0.1}, 0.9)

    result = wiki.ingest(f"The ledger now lists {CODE} twice.", title="Ledger 2", at=AT)

    assert result.action == "merged" and result.note == LEDGER
    fm = front(wiki, LEDGER)
    assert fm["changed_by"] == [{"note": LEDGER, "type": "replaces", "title": "Ledger 2", "on": DAY, "of": "/raw/s.md", "of_title": "S"}]
    assert "changes" not in fm


def test_a_note_whose_source_the_document_names_is_a_candidate_first(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make(bundle, llm, classifier)
    source = {"resource": "/raw/qx.md", "title": "QX-2453"}  # the number is in the name of the source only, not in the note
    alpha = wiki.store.load().find("/alpha")
    wiki.store.write_note(alpha, title="Gamma", summary="About Gamma.", body="# Overview\n\nG.", tags=[], source=source)
    root = wiki.store.load()

    found, naming = arcs.candidates(root, "Notice", f"This notice replaces QX-2453 and lists {CODE}.")

    assert [n.rel for n in found] == ["alpha/gamma.md", LEDGER]  # named first, then the note that shares a rare value
    assert naming == {"alpha/gamma.md"}  # the only one `checked_on` may be written on
    assert arcs.candidates(root, "Notice", "Nothing in common.") == ([], frozenset())
    assert arcs.candidates(root, "Notice", "This notice replaces QX-2453.", lambda n: n.rel != "alpha/gamma.md") == ([], frozenset())


def test_no_arc_no_file_rewritten_and_no_checked_on(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make(bundle, llm, classifier)
    before = file_bytes(bundle)
    route_to(classifier, "alpha")
    llm.add(SUMMARIZE, draft("Invoice", f"# Overview\n\nInvoice {CODE} paid."))
    classifier.noul_scores["update"] = {'"Beta ledger"': 0.2}  # asked, and a no

    result = wiki.ingest(f"Invoice {CODE} paid.", at=AT)

    after = file_bytes(bundle)
    assert next(d for d in result.decisions if d.step == "updates").choice == "none"
    assert after[LEDGER] == before[LEDGER]  # a wiki with no arc: the candidate is not rewritten
    assert not any(b"checked_on" in data or b"changed_by" in data or b"changes:" in data for data in after.values())


def test_checked_on_is_written_only_on_the_candidates_named_in_a_wiki_with_arcs(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make(bundle, llm, classifier)
    alpha = wiki.store.load().find("alpha").note("alpha-two")
    wiki.store.change_frontmatter(alpha, lambda fm: fm.update(changed_by=[{"note": "alpha/alpha-note.md", "type": "amends"}]) or True)
    source = {"resource": "/raw/qx.md", "title": "QX-2453"}  # a note whose source the document names
    beta = wiki.store.load().find("/beta")
    wiki.store.write_note(beta, title="Gamma", summary="About Gamma.", body="# Overview\n\nG.", tags=[], source=source)
    route_to(classifier, "alpha")
    llm.add(SUMMARIZE, draft("Invoice", f"# Overview\n\nInvoice {CODE} paid under QX-2453."))
    classifier.noul_scores["update"] = {'"Beta ledger"': 0.2, '"Gamma"': 0.2}

    wiki.ingest(f"Invoice {CODE} paid under QX-2453.", at=AT)

    assert front(wiki, "beta/gamma.md")["checked_on"] == DAY
    assert "changed_by" not in front(wiki, "beta/gamma.md")
    assert "checked_on" not in front(wiki, LEDGER)  # found by a rare value alone: not rewritten
    before = file_bytes(bundle)["beta/gamma.md"]
    route_to(classifier, "alpha")
    llm.add(SUMMARIZE, draft("Receipt", "# Overview\n\nReceipt for QX-2453."))

    wiki.ingest("Receipt for QX-2453.", at=AT)  # a document of the same day: `checked_on` is not written again

    assert file_bytes(bundle)["beta/gamma.md"] == before


def test_a_document_that_names_the_sources_of_many_notes_writes_no_checked_on(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    wiki = make(bundle, llm, classifier)
    alpha = wiki.store.load().find("alpha").note("alpha-two")
    wiki.store.change_frontmatter(alpha, lambda fm: fm.update(changed_by=[{"note": "alpha/alpha-note.md", "type": "amends"}]) or True)
    codes = [f"QX-{2450 + i}" for i in range(arcs.NAMING_MOST + 1)]
    for i, code in enumerate(codes):  # notes whose sources the document names: one more than NAMING_MOST
        source = {"resource": f"/raw/q{i}.md", "title": code}
        beta = wiki.store.load().find("/beta")
        wiki.store.write_note(beta, title=f"Gamma {i}", summary="G.", body="# Overview\n\nG.", tags=[], source=source)
    route_to(classifier, "alpha")
    text = f"Invoice {CODE} paid under {', '.join(codes)}."
    llm.add(SUMMARIZE, draft("Invoice", f"# Overview\n\n{text}"))
    classifier.noul_scores["update"] = {f'"Gamma {i}"': 0.2 for i in range(len(codes))}

    result = wiki.ingest(text, at=AT)

    asked = next(d for d in result.decisions if d.step == "updates").scores
    assert all(f"beta/gamma-{i}.md" in asked for i in range(len(codes)))  # all asked about, as before
    assert not any("checked_on" in front(wiki, f"beta/gamma-{i}.md") for i in range(len(codes)))


def test_classic_mode_asks_nothing_and_writes_no_arc(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make(bundle, llm, classifier, mode="classic")
    before = file_bytes(bundle)
    llm.add(SUMMARIZE, draft("New ledger", f"# Overview\n\nThe new ledger replaces {CODE}."))
    llm.add("librarian/route", {"action": "descend", "subfolder": "alpha"}, {"action": "here"})
    llm.add("librarian/find_match", {"match": None})
    llm.add("librarian/relate", {"related": []})

    wiki.ingest(f"The new ledger replaces {CODE}.", at=AT)

    assert classifier.calls == []
    assert file_bytes(bundle)[LEDGER] == before[LEDGER]


def ctx_of(tmp_path: Path, classifier: FakeClassifier) -> StepContext:
    return StepContext(FakeLLM(UsageTracker()), classifier, Prompts(), WikiConfig(bundle=tmp_path / "w", mode="crow"))


def test_with_no_note_to_match_the_questions_go_in_one_request_of_their_own(tmp_path: Path, classifier: FakeClassifier) -> None:
    root = Folder(path=tmp_path, rel="")
    old = Note(tmp_path / "old.md", "old.md", {"title": "Old", "description": "The old one.", "sources": [{"title": "Old act"}]}, "Body.")
    ctx = ctx_of(tmp_path, classifier)
    ctx.update_ahead = arcs.ahead_of([old], DAY)
    classifier.noul_scores["update"] = {'"Old"': 0.7}
    classifier.add_choice("update", "withdraw", {"withdraw": 0.9}, 0.9)
    assert root.all_notes() == []

    found = steps_crow.match(ctx, [], Candidate("New", "The new one.", [], "Body."))

    assert found is None
    assert classifier.ops == [JOINT_OP]
    assert ctx.update_ahead.answers == {"old.md": (0.7, "withdraws")}


def test_no_candidate_no_question_and_the_match_request_is_as_before(tmp_path: Path, classifier: FakeClassifier) -> None:
    folder = Folder(path=tmp_path, rel="")
    note = Note(tmp_path / "a.md", "a.md", {"title": "A", "description": "About A."}, "Body.", folder)
    ctx = ctx_of(tmp_path, classifier)

    steps_crow.match(ctx, [note], Candidate("New", "The new one.", [], "Body."))
    assert steps_crow.match(StepContext(ctx.llm, classifier, ctx.prompts, ctx.cfg), [], Candidate("N", "S", [], "B")) is None

    assert classifier.ops == ["match"]
    assert list(classifier.calls[0][2]) == ["n0"]


# -- answer ---------------------------------------------------------------------------------------------------------


def arc_wiki(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> Wiki:
    """The ledger replaced by a new note, as an ingestion leaves them, the alpha notes with no arc."""
    wiki = make(bundle, llm, classifier)
    route_to(classifier, "alpha")
    llm.add(SUMMARIZE, draft("New ledger", f"# Overview\n\nThe new ledger replaces {CODE}."))
    classifier.noul_scores["update"] = {'"Beta ledger"': 0.9}
    classifier.add_choice("update", "replace", {"replace": 0.9}, 0.9)
    wiki.ingest(f"The new ledger replaces {CODE}.", title="New ledger 2021", at=AT)
    return wiki


def test_the_answer_reads_the_later_note_and_the_status_lines(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = arc_wiki(bundle, llm, classifier)
    new = front(wiki, LEDGER)["changed_by"][0]["note"]
    llm.add(ANSWER, "Answer.")

    answer = wiki.ask("What does the beta ledger list?")

    prompt = next(msgs[-1]["content"] for op, msgs in llm.calls if op == ANSWER)
    assert LEDGER in answer.notes and new in answer.notes
    assert (
        f"### {LEDGER}\n\nTitle: Beta ledger\nSummary: About Beta ledger.\n"
        f'Status: superseded: replaced by "New ledger" (/{new}) on {DAY}.\n\n# Overview'
    ) in prompt
    assert (
        f'Title: New ledger\nSummary: What New ledger says.\nChanges: replaces "Beta ledger" (/{LEDGER}) since {DAY}, which is no '
        "longer in force.\n\n# Overview"
    ) in prompt


def test_the_status_is_never_in_the_text_the_ingestion_reads(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = arc_wiki(bundle, llm, classifier)
    route_to(classifier, "beta")
    llm.add(SUMMARIZE, draft("Ledger 3", f"# Overview\n\nThe ledger lists {CODE} thrice."))
    llm.add(MERGE, draft("Beta ledger", f"# Overview\n\nThe ledger lists {CODE} thrice."))
    classifier.noul_scores["match"] = {'"Beta ledger"': 0.9}
    classifier.add_choice("consolidate", MODIFY, {MODIFY: 0.9, NEW_NOTE: 0.1}, 0.9)

    wiki.ingest(f"The ledger lists {CODE} thrice.", at=AT)

    ledger = wiki.store.load().find("beta").note("beta-ledger")
    assert ledger.status == "" and "Status:" not in ledger.full_text() and "Changes:" not in ledger.full_text()
    prompts = [m["content"] for _, msgs in llm.calls for m in msgs] + [state for _, state, _ in classifier.calls]
    assert not any("Status: " in text or "Changes: " in text for text in prompts)


def test_a_note_without_arcs_reads_as_before(tmp_path: Path) -> None:
    note = Note(tmp_path / "a.md", "a.md", {"title": "A", "description": "About A.", "checked": "x"}, "Body.\n")

    assert arcs.with_status([note], lambda rel: True)[0] is note
    assert note.full_text() == "Title: A\nSummary: About A.\n\nBody."


def entry(rel: str, kind: str = "amends", **more: Any) -> dict[str, Any]:
    return {"note": rel, "type": kind, "title": rel, "on": DAY, **more}


def test_the_answer_follows_at_most_two_arcs_a_note_and_four_in_all(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make(bundle, llm, classifier)
    store = wiki.store
    beta = store.load().find("beta")
    later = []
    for n in range(6):
        made = store.write_note(beta, title=f"Later {n}", summary="Later.", body="Later.", tags=[], source={"resource": "/raw/s.md"})
        later.append(made.rel)
    root = store.load()
    a, b = root.find("alpha").note("alpha-note"), root.find("alpha").note("alpha-two")
    store.change_frontmatter(a, lambda fm: fm.update(changed_by=[entry(r) for r in later[:3]]) or True)
    store.change_frontmatter(b, lambda fm: fm.update(changed_by=[entry(r) for r in later[3:]]) or True)
    researcher = wiki.researcher()
    root = store.load()
    a, b = root.find("alpha").note("alpha-note"), root.find("alpha").note("alpha-two")

    out = researcher._with_updates([a, b], None)

    assert UPDATES_PER_NOTE == 2 and UPDATES_MOST == 4
    assert [n.rel for n in out] == [a.rel, later[2], later[1], b.rel, later[5], later[4]]
    assert [n.rel for n in researcher._with_updates([a, b, *store.load().find("beta").notes], None)][:2] == [a.rel, b.rel]


def test_a_damaged_arc_is_left_out(tmp_path: Path) -> None:
    fm = {
        "title": "A",
        "changed_by": [
            {"note": "b.md", "type": "bogus"},
            {"type": "replaces"},
            "c.md",
            {"note": "gone.md", "type": "replaces"},
            {"note": "d.md", "type": "amends", "title": "D"},
        ],
        "changes": [{"note": 3, "type": "amends"}],
    }
    there = {"b.md", "c.md", "d.md"}

    text = arcs.status(fm, "a.md", there.__contains__)

    assert text == 'Status: in force, amended: amended by "D" (/d.md).\n'
    assert arcs.status({"changed_by": [{"note": "x.md"}], "checked_on": DAY}, "a.md", there.__contains__) == (
        f"Status: checked against the later documents that name its sources, last recorded on {DAY}: none was found to change it.\n"
    )


# -- the store keeps the arcs pointing right ---------------------------------------------------------------------------


def two_arcs(wiki: Wiki) -> tuple[str, str]:
    root = wiki.store.load()
    a, b = root.find("alpha").note("alpha-note"), root.find("beta").note("beta-ledger")
    wiki.store.change_frontmatter(a, lambda fm: fm.update(changes=[entry(b.rel, "replaces")]) or True)
    inside = entry(b.rel, "replaces", of="/raw/s.md", of_title="S")
    wiki.store.change_frontmatter(b, lambda fm: fm.update(changed_by=[entry(a.rel, "replaces"), inside]) or True)
    return a.rel, b.rel


def test_a_move_keeps_the_arcs_pointing_at_the_note(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make(bundle, llm, classifier)
    a, b = two_arcs(wiki)

    moved = wiki.store.move_note(b, "alpha").rel

    assert front(wiki, a)["changes"][0]["note"] == moved
    assert [e["note"] for e in front(wiki, moved)["changed_by"]] == [a, moved]  # the arc inside it follows it too

    wiki.store.move_folder("alpha", "gamma")

    assert front(wiki, "gamma/alpha-note.md")["changes"][0]["note"] == "gamma/beta-ledger.md"
    assert [e["note"] for e in front(wiki, "gamma/beta-ledger.md")["changed_by"]] == ["gamma/alpha-note.md", "gamma/beta-ledger.md"]


def test_a_delete_drops_the_arcs_that_name_the_note(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = make(bundle, llm, classifier)
    a, b = two_arcs(wiki)

    wiki.delete_note(a)

    assert [e["note"] for e in front(wiki, b)["changed_by"]] == [b]

    wiki.store.change_frontmatter(wiki.store.load().find("alpha").note("alpha-two"), lambda fm: fm.update(changes=[entry(b)]) or True)
    wiki.delete_note(b)

    assert "changes" not in front(wiki, "alpha/alpha-two.md")


# -- provenance ------------------------------------------------------------------------------------------------------


def test_the_questions_enter_the_hash_of_crow_alone(tmp_path: Path) -> None:
    override = tmp_path / "prompts"
    (override / "classifier").mkdir(parents=True)
    (override / "classifier" / "update.md").write_text(Prompts().load(UPDATE) + "\nOne more rule.\n", encoding="utf-8")

    for mode, steps in (("classic", CLASSIC), ("crow", CROW)):
        cfg = WikiConfig(bundle=tmp_path / "w", mode=mode)
        same = decision_hash(steps, cfg, Prompts(override)) == decision_hash(steps, cfg, Prompts())
        assert same == (mode == "classic")


@pytest.mark.parametrize("sources", [False, True])
@pytest.mark.parametrize("lines", [150, 480])
def test_the_notes_of_later_documents_take_the_room_of_the_notes(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, sources: bool, lines: int
) -> None:
    """A note found whose later document's note is long: the later note is read inside the room, whole or in part when some is left
    (150 lines of the note found), else not at all (480, the notes alone), never added after it; the notes the answer gives are those
    its prompt holds, and a citation of the later note stays only when it is read."""
    from tests.wiki.test_answer_sources import raw_note

    cfg = WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=1, rerank=False), answer_sources=sources)
    cfg = cfg.model_copy(update={"llm": cfg.llm.model_copy(update={"read_chars": 16_000})})
    wiki = Wiki(cfg, llm=llm, classifier=classifier)
    wiki.init()
    ledger = raw_note(wiki, "Beta ledger", f"The beta ledger lists {CODE}. " + "Ledger line kept. " * lines, "Ledger raw.")
    new = raw_note(wiki, "Renewed register", "This register replaces it. " + "Register entry. " * 400, "Register raw.")
    entry = {"note": new, "type": "replaces", "title": "Renewed register", "on": DAY}
    wiki.store.change_frontmatter(wiki.store.note_at(ledger), lambda fm: fm.update(changed_by=[entry]) or True)  # type: ignore[arg-type]
    llm.add(ANSWER, f"It was replaced [{new}].")

    answer = wiki.ask("What does the beta ledger list?")

    prompt = next(m[-1]["content"] for op, m in llm.calls if op == ANSWER)
    assert len(prompt) <= cfg.effective_read_chars
    read = "Register entry." in prompt
    assert read or lines == 480  # with the passages, the note found may be read in part and leave the later one room
    assert read or not sources
    assert answer.notes == ([ledger, new] if read else [ledger])
    assert answer.citations == ([new] if read else [])
    wiki.close()


def test_a_note_read_only_for_its_passages_brings_its_later_note_inside_the_room(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier
) -> None:
    from tests.wiki.test_answer_sources import ask, raw_note
    from tests.wiki.test_answer_sources_wiki import make_wiki

    wiki, archive = make_wiki(bundle, llm, classifier)  # the archive is read only for a passage of its source
    later = raw_note(wiki, "Errata", "An errata sheet follows.", "Errata raw.")
    entry = {"note": later, "type": "amends", "title": "Errata", "on": DAY}
    wiki.store.change_frontmatter(wiki.store.note_at(archive), lambda fm: fm.update(changed_by=[entry]) or True)  # type: ignore[arg-type]

    prompt, answer = ask(wiki, llm, f"See [{later}].")

    assert archive in answer.notes  # type: ignore[attr-defined]
    assert later in answer.notes  # type: ignore[attr-defined]
    assert f"### {later}" in prompt
    assert "Status: in force, amended" in prompt
    assert answer.citations == [later]  # type: ignore[attr-defined]
    assert len(prompt) <= wiki.cfg.effective_read_chars
    wiki.close()
