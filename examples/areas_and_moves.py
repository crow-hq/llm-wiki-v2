"""Curate the structure of a brain through the API: your own areas, moves, renames, merges and proposals.

A wiki's top-level folders are its "areas". Here you lay out your own, describe them, close one to automatic
filing, file six notes, then reorganize with `move_notes`, `rename_root`, `merge_roots`, `propose_area` and
`delete_note`, calling `wiki.check()` after every change: it must stay `[]`. The steps are model-free (classic
mode with custom steps, as in labeled_dataset.py), so this needs NO API key.

    python examples/areas_and_moves.py [bundle-folder]

Without a folder it uses a temporary one.
"""

from __future__ import annotations

import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from llmw2 import Candidate, Folder, InputError, Note, Proposal, Route, Source, StepContext, Steps, Wiki, WikiConfig

# A small fictional workshop. "area" says where the note belongs; "topic" is what its See-also links are made of.
DOCUMENTS = [
    ("Pump assembly checklist", "operations", "equipment", "Every pump is assembled in six steps, torque checked at each one."),
    ("Spindle maintenance", "operations", "equipment", "The spindle is greased every 200 hours and its bearings checked."),
    ("Calibration of the test bench", "quality", "testing", "The test bench is calibrated every quarter against a reference gauge."),
    ("Incident review of the leak test", "quality", "testing", "A leak found at the final test was traced to a worn seal."),
    ("Onboarding week plan", "people", "equipment", "A new technician spends the first week shadowing the assembly line."),
    ("Supplier terms for seals", "operations", "purchasing", "Seals come from one supplier on 30-day terms, with a 2% reject cap."),
]


def summarize(ctx: StepContext, source: Source) -> Candidate:
    """The text is already the note: no model writes it. The fields travel to the note's frontmatter."""
    return Candidate(source.title or "Untitled", source.text.split(". ")[0].rstrip(".") + ".", [], source.text, fields=dict(source.fields))


def route(ctx: StepContext, root: Folder, cand: Candidate) -> Route:
    """File the note in the area its `area` field names, but only among the folders automatic filing may enter.

    `Folder.is_routable` is what the core's own routing checks too: a closed folder is never an option.
    """
    area = ctx.source.fields["area"] if ctx.source else ""
    target = next((f for f in root.subfolders if f.name == area and f.is_routable), None)
    if target is None:
        target = next(f for f in root.subfolders if f.is_routable)  # no such open area: the first open one
    return Route(target, False, [])


def match(ctx: StepContext, pool: list[Note], cand: Candidate) -> Note | None:
    """Every document is its own note: never merge."""
    return None


def relate(ctx: StepContext, note: Note, others: list[Note]) -> list[Note]:
    """See-also links between the notes that share a topic, wherever they are filed.

    With `link_scope="root"` the core hands this step only the notes of the new note's own area, and drops, after a move,
    the links that would now cross two areas: the point of steps 3 and 6.
    """
    topic = (note.frontmatter.get("fields") or {}).get("topic")
    return [n for n in others if (n.frontmatter.get("fields") or {}).get("topic") == topic]


STEPS = Steps(name="workshop", summarize=summarize, route=route, match=match, relate=relate)


@dataclass
class Curated:
    """What `main` hands back, so a test can assert on each stage."""

    wiki: Wiki
    before: dict[str, list[str]]  # folder label -> note paths, after the first filing
    after: dict[str, list[str]]  # the same at the end
    over_limit: InputError  # what `create_area` and `confirm_proposal` answer at the limit
    proposal: Proposal  # the confirmed proposal
    moved: list[str]  # the paths the confirmed proposal's notes now have
    unlinked: list[str]  # the notes that lost a link when the last note was deleted


def layout(wiki: Wiki) -> dict[str, list[str]]:
    """The tree as {folder label: [note paths]}, printed as an indented outline."""
    out: dict[str, list[str]] = {}
    for folder in wiki.tree().walk():
        if folder.is_root:
            continue
        closed = "" if folder.is_routable else "  [closed to automatic filing]"
        print("  " * (folder.depth - 1) + folder.name + "/" + closed)
        for note in folder.notes:
            print("  " * folder.depth + note.slug + ".md")
        out[folder.label] = [n.rel for n in folder.notes]
    return out


def clean(wiki: Wiki, what: str) -> None:
    """`check()` lists what is inconsistent on disk (a dangling link, a missing index...): [] after every change you make."""
    assert wiki.check() == [], f"the wiki is inconsistent after {what}"
    print(f"  check() after {what}: [] (consistent)")


def see_also(wiki: Wiki, rel: str) -> list[str]:
    """The notes a note links to: the entries of the "# See also" section at the end of its body (`Wiki.read_note`)."""
    _, _, section = wiki.read_note(rel).body.partition("# See also")
    return [line for line in section.splitlines() if line.lstrip().startswith(("* [", "- ["))]


def main(bundle: Path | None = None) -> Curated:
    bundle = bundle or Path(tempfile.mkdtemp(prefix="llmw2-areas-"))
    # `max_top_folders` is the number of areas you want; `link_scope="root"` keeps See-also links inside one area.
    # `author` goes at the end of every line this wiki writes to log.md, for who-did-what.
    cfg = WikiConfig(bundle=bundle, mode="classic", max_top_folders=3, link_scope="root")
    with Wiki(cfg, steps=STEPS, author="curator") as wiki:  # closed at the end: its filer stops, its index files are released
        return curate(wiki)


def curate(wiki: Wiki) -> Curated:
    wiki.init()

    print("1. Lay out your own areas, before the first document")
    # create_area is create_folder("/", ...) that refuses to go over `max_top_folders`. The description is required: it
    # is the line a classifier routes by. Idempotent form: look first, so the code can run at every start.
    areas = [("operations", "How the workshop builds and maintains pumps."), ("quality", "Tests, calibration and incidents.")]
    for name, description in areas:
        if wiki.tree().find(f"/{name}") is None:
            wiki.create_area(name, description)
    # A folder made with routable=False is closed to automatic filing: routing never offers it. It still counts as an area.
    wiki.create_folder("/", "holding", "Notes waiting for a person to place them.", routable=False)
    clean(wiki, "creating the areas")

    print("2. The wiki is at its limit of 3 areas: a fourth is refused, with the reason")
    try:
        wiki.create_area("people", "Hiring and onboarding.")
        raise AssertionError("create_area must refuse over max_top_folders")
    except InputError as refused:
        print(f"  InputError: {refused}")
        over_limit = refused
    # create_folder never refuses for the limit (a person decided); create_area(over_limit=True) says it on purpose too.
    wiki.create_area("people", "Hiring and onboarding.", over_limit=True)
    clean(wiki, "opening a fourth area on purpose")

    print("3. File the documents: the area comes from a field, no model is called")
    for title, area, topic, text in DOCUMENTS:
        result = wiki.ingest(text, title=title, fields={"area": area, "topic": topic})
        print(f"  {result.action:8} {result.note}")
    clean(wiki, "filing")
    print("  the tree before the changes:")
    before = layout(wiki)

    print("4. Describe a folder: the line the classifier routes by")
    wiki.describe_folder("/quality", "Tests, calibration, incidents and everything that proves a pump works.")
    clean(wiki, "describing /quality")

    print("5. Rename an area: its notes go with it, links follow")
    wiki.rename_root("/quality", "assurance")
    assert wiki.tree().find("/quality") is None and wiki.tree().find("/assurance") is not None
    clean(wiki, "renaming /quality to /assurance")

    print("6. Move notes with move_notes, and watch the See-also links")
    # Filing: the onboarding note shares the topic "equipment" with two operations notes, but link_scope="root" kept it out of
    # their candidates, so it has no link. The two operations notes are linked.
    pump, spindle = "operations/pump-assembly-checklist.md", "operations/spindle-maintenance.md"
    assert len(see_also(wiki, pump)) == 1 and see_also(wiki, "people/onboarding-week-plan.md") == []
    # Both ends of a link move in one call: the entries are judged once, after all the moves, so they end in one area and stay linked.
    wiki.move_notes([(pump, "/assurance"), (spindle, "/assurance")])
    print(f"  both moved to /assurance: {len(see_also(wiki, 'assurance/pump-assembly-checklist.md'))} link kept")
    assert len(see_also(wiki, "assurance/pump-assembly-checklist.md")) == 1
    clean(wiki, "moving a linked pair together")
    # One end alone: the link would now cross two areas, so it is cut from both notes (neither is left pointing at the other).
    wiki.move_notes([("assurance/spindle-maintenance.md", "/operations")])
    print(f"  spindle moved back alone: links left {len(see_also(wiki, 'operations/spindle-maintenance.md'))} and "
          f"{len(see_also(wiki, 'assurance/pump-assembly-checklist.md'))}")
    assert see_also(wiki, "operations/spindle-maintenance.md") == [] and see_also(wiki, "assurance/pump-assembly-checklist.md") == []
    clean(wiki, "moving one end of a link")

    print("7. Merge two areas: every note moves, the source is deleted")
    # The closed folder was never needed: fold it into /assurance. That brings the wiki from 4 areas back to the limit of 3.
    wiki.merge_roots("/holding", "/assurance")
    assert wiki.tree().find("/holding") is None
    clean(wiki, "merging /holding into /assurance")

    print("8. Propose an area: queued, nothing moves until you confirm")
    # The notes are given by path (or stable id). The wiki never proposes an area itself: this is how a user does.
    proposal = wiki.propose_area("suppliers", "Who the workshop buys from.", ["operations/supplier-terms-for-seals.md"])
    assert [p.id for p in wiki.proposals()] == [proposal.id] and wiki.tree().find("/suppliers") is None
    print(f"  open proposals: {[p.label for p in wiki.proposals()]}; /suppliers does not exist yet")
    clean(wiki, "proposing")
    try:
        wiki.confirm_proposal(proposal.id)  # 3 areas now (operations, assurance, people) = the limit: the proposal stays open
        raise AssertionError("confirm_proposal must refuse at the limit")
    except InputError as refused:
        print(f"  InputError: {refused}")
        over_limit = refused
    assert wiki.proposals()
    # Make room, then confirm: merge two areas, or confirm_proposal(id, over_limit=True) to go past the limit.
    wiki.merge_roots("/people", "/operations")
    confirmed, moved = wiki.confirm_proposal(proposal.id)
    print(f"  confirmed {confirmed.label!r}: moved {moved}; open now {len(wiki.proposals())}, confirmed {len(wiki.proposals('confirmed'))}")
    # The moved note remembers where it came from; log.md has a "Confirmed area" line.
    assert wiki.read_note(moved[0]).frontmatter["moved_from"] == "/operations"
    clean(wiki, "confirming the proposal")

    print("9. Close and reopen an area to automatic filing")
    # A closed area is no option of the routing: here our own `route` step honours `is_routable` as the core's steps do, so a
    # note that asks for /suppliers goes to an open area instead. A person can still `move_note` into it.
    wiki.set_routable("/suppliers", False)
    parked = wiki.ingest(
        "Seal rejects are logged per lot. The cap is 2%.", title="Seal reject log", fields={"area": "suppliers", "topic": "rejects"}
    )
    print(f"  /suppliers closed: a note that asked for it was filed in {parked.folder}")
    assert parked.folder != "/suppliers"
    wiki.set_routable("/suppliers", True)
    wiki.move_notes([(parked.note, "/suppliers")])
    clean(wiki, "closing and reopening /suppliers")

    print("10. Delete a note: links to it go from the other notes")
    gone = wiki.delete_note("assurance/calibration-of-the-test-bench.md")
    print(f"  deleted {gone.notes}; links removed from {gone.unlinked}")
    clean(wiki, "deleting a note")

    print("The tree after the changes:")
    after = layout(wiki)
    print("model calls:", wiki.usage.llm.calls)
    return Curated(wiki, before, after, over_limit, confirmed, moved, gone.unlinked)


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
