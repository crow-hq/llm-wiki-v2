"""File many documents at once with `Wiki.ingest_many`, and read what became of each in the `BatchReport`.

One batch holds documents in the three forms an `Item` takes (a text, bytes, a function that fetches the bytes), each with
the `Origin` that says where the original lives. The example then runs the SAME batch again (every document is
"unchanged", no work done), changes one document (a revision, the old version kept), shows a batch that stops
half-way and is resumed from `not_done`, and hides e-mail addresses in the texts the wiki derives with `redact`.
The steps are model-free (classic mode with custom steps, as in labeled_dataset.py), so this needs NO API key.

    python examples/batch_report.py [bundle-folder]

Without a folder it uses a temporary one.
"""

from __future__ import annotations

import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from llmw2 import (
    BatchReport,
    Candidate,
    Folder,
    IngestResult,
    Item,
    Note,
    NoteDraft,
    Origin,
    OriginRecord,
    Route,
    Source,
    StepContext,
    Steps,
    Wiki,
    WikiConfig,
)

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def redact(text: str) -> str:
    """Yours: called on the title and summary of every note (so on its file name, the indexes and the log lines too) and on
    the names and descriptions of the folders the wiki makes. NOT on a note's body: the body is the document, kept as it is."""
    return EMAIL.sub("[email]", text)


def summarize(ctx: StepContext, source: Source) -> Candidate:
    """The first sentence is the summary and the text is the body: no model writes anything."""
    if source.fields.get("poison"):
        # A failure that is not the document's own (here a made-up lost session): the batch stops instead of going on.
        raise RuntimeError("the document store dropped the session")
    summary = source.text.strip().split(". ")[0].rstrip(".") + "."
    return Candidate(source.title or "Untitled", summary, [], source.text, fields=dict(source.fields))


def route(ctx: StepContext, root: Folder, cand: Candidate) -> Route:
    """One folder for the whole batch, created the first time and reused after."""
    return Route(root, False, [], create=[("bulletins", "Service bulletins of the pump fleet.")])


def match(ctx: StepContext, pool: list[Note], cand: Candidate) -> Note | None:
    """No title matching: it is the Origin that tells the core a document is a new version of one it holds."""
    return None


def consolidate(ctx: StepContext, note: Note, cand: Candidate) -> bool:
    """The core already found the note that cites this origin; True lets the new version go into it."""
    return True


def merge(ctx: StepContext, note: Note, source: Source) -> NoteDraft:
    """A new version of a bulletin replaces the old text. Called only for a document whose Origin a note already cites."""
    return NoteDraft(title=note.title, summary=source.text.strip().split(". ")[0].rstrip(".") + ".", body=source.text)


def relate(ctx: StepContext, note: Note, others: list[Note]) -> list[Note]:
    return []


STEPS = Steps(name="bulletins", summarize=summarize, route=route, match=match, consolidate=consolidate, merge=merge, relate=relate)


def origin(item_id: str, version: str, modified: str) -> Origin:
    """Where a document lives at its source. `key` ("cmms:plant-1:<id>") is what two runs recognise a document by;
    `version` (an e-tag, a revision number) lets the core skip it without comparing text; `modified` orders the batch."""
    return Origin("cmms", "plant-1", item_id, link=f"https://cmms.example.org/{item_id}", version=version, modified=modified)


@dataclass
class Fetches:
    """Counts the calls of a `fetch` function: it runs on a worker thread, once per document read, even when "unchanged"."""

    calls: int = 0

    def __call__(self) -> bytes:
        self.calls += 1
        return b"Compressor 3 was serviced on the second shift. The filter was replaced and the oil topped up."


def batch(fetches: Fetches, *, pump_version: str = "1", pump_text: str | None = None) -> list[Item]:
    """The same documents at every run, as a connector would list them: the three forms of an `Item`."""
    fields = {"site": "plant-1", "kind": "bulletin"}  # user data: the steps read it, the note's frontmatter keeps it
    return [
        # 1. A text, filed as it is. The title is the file name less its suffix.
        Item(
            "pump-a-service.md",
            text=pump_text or "Pump A was serviced by ops-lead@example.org. The seal was replaced and the pressure tested.",
            origin=origin("bulletin-101", pump_version, "2025-03-01T08:00:00+00:00"),
            fields=fields,
        ),
        # 2. Bytes: they go through the `extract` step, and the file name decides the type (.txt, .md, .pdf, ...).
        Item(
            "valve-inspection.txt",
            data=b"Valve V12 passed the yearly inspection, signed off by qa-lead@example.org. No leak was found at the stem.",
            origin=origin("bulletin-102", "1", "2025-03-02T08:00:00+00:00"),
            fields=fields,
        ),
        # 3. A function: the batch calls it on a worker thread, so the download of many documents overlaps.
        Item("compressor-log.md", fetch=fetches, origin=origin("bulletin-103", "1", "2025-03-03T08:00:00+00:00"), fields=fields),
        # 4. A document that cannot be read is a result, not an exception: the batch goes on with the others.
        Item("drawing.xyz", data=b"\x00\x01\x02", origin=origin("bulletin-104", "1", "2025-03-04T08:00:00+00:00"), fields=fields),
    ]


def show(title: str, report: BatchReport) -> None:
    """A small table: what became of each document, in filing order."""
    print(f"  {title}")
    print(f"  {'document':24} {'result':10} note")
    for item, result in report.results:
        if isinstance(result, IngestResult):
            print(f"  {item.filename:24} {result.action:10} {result.note}")
        else:  # an InputError: this document was not read; the next run tries it again
            print(f"  {item.filename:24} {'error':10} {type(result).__name__}: {result}")
    print(f"  not_done={len(report.not_done)} stopped={report.stopped!r} conflicts={report.conflicts} deviations={len(report.deviations)}")


def actions(report: BatchReport) -> dict[str, str]:
    """{file name: action or 'error'} for a test or a log line."""
    return {i.filename: r.action if isinstance(r, IngestResult) else "error" for i, r in report.results}


@dataclass
class Batches:
    """What `main` hands back, so a test can assert on each stage."""

    wiki: Wiki
    first: BatchReport
    again: BatchReport
    changed: BatchReport
    stopped: BatchReport
    resumed: BatchReport
    record: OriginRecord  # `wiki.origin(key)` after the change
    seen: list[str]  # what `on_result` was told during the first batch
    fetches: Fetches


def main(bundle: Path | None = None) -> Batches:
    bundle = bundle or Path(tempfile.mkdtemp(prefix="llmw2-batch-"))
    # `redact` is an argument of Wiki, not of WikiConfig. `author` is who the changes are made for (end of each log.md line).
    with Wiki(WikiConfig(bundle=bundle, mode="classic"), steps=STEPS, redact=redact) as wiki:  # closed at the end, after an error too
        return batches(wiki)


def batches(wiki: Wiki) -> Batches:
    wiki.init()
    fetches = Fetches()

    print("1. The first batch: up to 4 documents prepared at once, filed in turn in the order of their `modified`")
    seen: list[str] = []
    # on_result is called after each document is filed or fails: a progress bar, a counter. `plan` only matters in CROW mode
    # (it lays out folders for the whole batch from titles and openings); in classic mode no plan is made either way.
    first = wiki.ingest_many(
        batch(fetches), concurrency=4, on_result=lambda item, r: seen.append(item.filename), plan=True, author="nightly-import"
    )
    show("first run", first)
    assert actions(first) == {
        "pump-a-service.md": "created", "valve-inspection.txt": "created", "compressor-log.md": "created", "drawing.xyz": "error",
    }  # fmt: skip
    assert wiki.check() == []

    print("2. The same batch again: every readable document is 'unchanged', nothing is written, no model is called")
    # "unchanged" = the origin is known and its text hash or its version is the same. Nothing is filed, so a scheduled sync can
    # list everything every time. The unreadable file is an error again: a failure is never remembered as done.
    again = wiki.ingest_many(batch(fetches), concurrency=4)
    show("second run", again)
    assert {a for n, a in actions(again).items() if n != "drawing.xyz"} == {"unchanged"}

    print("3. One document changes at the source: a new version of the same origin is a revision of the same note")
    key = origin("bulletin-101", "2", "").key
    before = wiki.origin(key)
    assert before is not None
    new_text = "Pump A was serviced again. The impeller was replaced after a vibration alarm."
    changed = wiki.ingest_many(batch(fetches, pump_version="2", pump_text=new_text), concurrency=4)
    show("third run", changed)
    assert actions(changed)["pump-a-service.md"] == "merged"  # the note is rewritten, not duplicated
    record = wiki.origin(key)  # OriginRecord: the latest raw copy cited by a note, its hash and version, the notes citing any copy
    assert record is not None
    print(f"  origin {key}: version {before.version} -> {record.version}, notes {record.notes}, removed={record.removed}")
    # One note still; its raw copies are two (the old text is kept under /raw). With a model, `WikiConfig.revisions="replace"`
    # (the default) rewrites the note from the new version and archives the old one (`previous_version`); a model-free
    # run has no classifier to judge that, so the `merge` step above decides what the new text becomes.
    assert len(wiki.tree().find("/bulletins").notes) == 3  # type: ignore[union-attr]
    assert wiki.check() == []

    print("4. A batch that stops: a failure that is not a document's own ends it; the rest is in not_done")
    # Documents before the failing one are filed. `stopped` says why. Nothing is lost: hand `not_done` back as it is.
    parts = [
        Item(
            f"lot-{n}.md",
            text=f"Lot {n} was received. It holds twenty seals.",
            origin=origin(f"lot-{n}", "1", f"2025-04-0{n}T08:00:00+00:00"),
            fields={"poison": n == 3},
        )
        for n in (1, 2, 3, 4, 5)
    ]
    stopped = wiki.ingest_many(parts, concurrency=1)
    show("stopped run", stopped)
    assert [i.filename for i, _ in stopped.results] == ["lot-1.md", "lot-2.md"]
    assert [i.filename for i in stopped.not_done] == ["lot-3.md", "lot-4.md", "lot-5.md"] and stopped.stopped is not None
    # The cause is fixed (the session is back): resume with exactly what was not done.
    fixed = [Item(i.filename, text=i.text, origin=i.origin, fields={"poison": False}) for i in stopped.not_done]
    resumed = wiki.ingest_many(fixed, concurrency=1)
    show("resumed run", resumed)
    assert actions(resumed) == {"lot-3.md": "created", "lot-4.md": "created", "lot-5.md": "created"} and resumed.stopped is None

    print("5. redact: the e-mail address is gone from the title, summary and log, and kept in the body")
    valve = wiki.origin(origin("bulletin-102", "1", "").key)
    assert valve is not None
    note = wiki.read_note(valve.notes[-1])
    print(f"  summary: {note.summary}")
    print(f"  log line: {next(line for line in wiki.log(50) if 'valve-inspection' in line)}")
    assert "qa-lead" not in note.summary and "[email]" in note.summary
    assert "qa-lead@example.org" in note.body  # the body is the document itself: redact never touches it
    assert not any("qa-lead" in line for line in wiki.log(200))
    # `author` of the first batch ended each line it wrote in log.md.
    assert any("by nightly-import" in line for line in wiki.log(200))
    print("model calls:", wiki.usage.llm.calls, "| fetch calls:", fetches.calls)
    return Batches(wiki, first, again, changed, stopped, resumed, record, seen, fetches)


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
