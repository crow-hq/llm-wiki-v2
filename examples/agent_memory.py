"""Long-term memory for an agent or a robot, from Python: `remember`, receipts, the queue, `purge`, and two processes on one folder.

The MCP tools `remember` and `forget` are this API behind a protocol; a program that embeds the library calls it directly.
Here the steps are model-free (classic mode), so this needs NO API key and no network; a real deployment keeps the same calls
and lets CROW (a classifier and a model) decide where each entry goes. One in-file step waits on a gate, only so that the
example can show an entry that is saved but not filed yet, the same way every time.

    python examples/agent_memory.py [bundle-folder]

Without a folder it uses a temporary one (the queue-full demo uses a second one next to it).
"""

from __future__ import annotations

import logging
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from llmw2 import (
    Candidate,
    FilerError,
    Folder,
    Note,
    NoteDraft,
    QueueFull,
    Route,
    Source,
    StepContext,
    Steps,
    Wiki,
    WikiConfig,
)


class Unreadable(Exception):
    """What a step raises for an entry it cannot file; in CROW mode this is a model that fails again and again."""


def make_steps(gate: threading.Event) -> Steps:
    """Model-free steps. `summarize` waits for `gate`: the example's way to hold filing back while it looks at the queue."""

    def summarize(ctx: StepContext, source: Source) -> Candidate:
        if source.text.startswith("CORRUPT:"):
            raise Unreadable("the entry cannot be read")
        gate.wait(10)
        first = source.text.splitlines()[0]
        return Candidate(source.title or first, first, [], source.text, fields=dict(source.fields))

    def route(ctx: StepContext, root: Folder, cand: Candidate) -> Route:
        memory = root.subfolder("memory")
        return Route(root, False, [memory] if memory else [], create=[("memory", "What the agent was told to keep.")])

    def match(ctx: StepContext, pool: list[Note], cand: Candidate) -> Note | None:
        """The same title is the same memory: a new version of it is merged into its note."""
        return next((n for n in pool if n.title == cand.title), None)

    def consolidate(ctx: StepContext, note: Note, cand: Candidate) -> bool:
        return True

    def merge(ctx: StepContext, note: Note, source: Source) -> NoteDraft:
        return NoteDraft(title=note.title, summary=source.text.splitlines()[0], body=source.text)

    def relate(ctx: StepContext, note: Note, others: list[Note]) -> list[Note]:
        return []

    return Steps(name="agent-memory", summarize=summarize, route=route, match=match, consolidate=consolidate, merge=merge, relate=relate)


@dataclass
class Report:
    """What the run observed, for a test to assert on."""

    states: dict[str, str] = field(default_factory=dict)
    pending_path: str = ""
    other_process_saw_pending: bool = False
    note: str = ""
    new_version_is_new_entry: bool = False
    retry_is_same_entry: bool = False
    purged_notes: list[str] = field(default_factory=list)
    dry_run_changed_nothing: bool = False
    failed_receipt_error: str = ""
    queue_full_reason: str = ""
    queue_full_retry_after_s: float | None = None
    queue_waiting_after_refusal: int = 0
    model_calls: int = 0


def main(bundle: Path | None = None) -> Report:
    bundle = bundle or Path(tempfile.mkdtemp(prefix="llmw2-agent-"))
    full_bundle = bundle.with_name(bundle.name + "-full")
    log = logging.getLogger("llmw2")
    level = log.level
    log.setLevel(logging.CRITICAL)  # a failed attempt is logged at WARNING; this example reads it from the API (level put back below)
    report = Report()
    gate = threading.Event()
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), steps=make_steps(gate), author="robot-7")
    other: Wiki | None = None
    try:
        # 1. remember: returns once the entry is in the journal ON DISK, before any model or step runs. From then on it is saved:
        #    a killed process loses nothing, and the next process that opens the folder files it. Filing happens later, in a
        #    background thread of whichever process holds the filer lease. `key` names the memory; `fields` and `at` travel with it.
        seen_at = datetime(2030, 1, 15, 8, 30, tzinfo=UTC)
        receipt = wiki.remember(
            "Pump P-7 was serviced.\nThe bearing was replaced and the vibration is back under the limit.",
            title="Pump 7 service",
            key="pump-7",
            fields={"device": "pump-7"},
            at=seen_at,
        )
        print(f"saved   id={receipt.id} key={receipt.key} state={receipt.state} note={receipt.note}")
        report.states["after_remember"] = receipt.state  # "queued" (or "filing" once the filer picked it up), never "filed" here
        status = wiki.status()
        print(f"status  queue={status['queue']} failed={status['failed']} filer={status['filer']}")

        # 2. Saved is already findable: search shows the entry as `pending:<id>` and read_note reads it, so an agent can use what it
        #    wrote a second ago. Check `Hit.path`: a pending hit has no folder and no passages yet.
        hits = wiki.search("bearing vibration")
        report.pending_path = hits[0].path
        print(f"search  {hits[0].path!r} title={hits[0].title!r}")
        print("read    ", wiki.read_note(hits[0].path).body.splitlines()[0])
        assert not wiki.search("bearing", where={"device": "pump-8"}), "where= filters pending entries on their fields too"

        # 3. A SECOND Wiki on the same folder stands for another process or agent. It needs no hand-over: the journal is the
        #    shared state. (In two real processes one holds the filer lease and files for both; the other only reads.)
        other = Wiki(WikiConfig(bundle=bundle, mode="classic"), steps=make_steps(gate), author="agent-b")
        found = other.search("pump bearing")
        report.other_process_saw_pending = bool(found) and found[0].path == hits[0].path
        print(f"other   sees {found[0].path!r}; its receipt for the same id: {other.receipt(receipt.id).state}")

        # 4. Let filing go on. `Receipt.wait` returns the filing record (action, note, folder...) and raises FilerError if the entry
        #    failed or was given up, TimeoutError if the time passes (the entry stays queued: nothing is lost by waiting less).
        gate.set()
        record = receipt.wait(timeout=20)
        report.note = record["note"]
        report.states["filed"] = receipt.state
        print(f"filed   action={record['action']} note={receipt.note} state={receipt.state}")
        print("read    the same path now gives the note:", wiki.read_note(report.pending_path).rel)

        # 5. The same key with ANOTHER text is a new version of the memory: a new entry (new id), filed by your `match` step. The same
        #    key with the SAME text is the same memory: the first receipt comes back and nothing is written, so a retry is safe.
        newer = wiki.remember(
            "Pump P-7 was serviced.\nThe bearing was replaced twice; the second one is the one to keep.",
            title="Pump 7 service",
            key="pump-7",
            fields={"device": "pump-7"},
        )
        again = wiki.remember(
            "Pump P-7 was serviced.\nThe bearing was replaced twice; the second one is the one to keep.",
            title="Pump 7 service",
            key="pump-7",
            fields={"device": "pump-7"},
        )
        report.new_version_is_new_entry = newer.id != receipt.id
        report.retry_is_same_entry = again.id == newer.id
        print(f"version new entry: {report.new_version_is_new_entry}; retry is the same entry: {report.retry_is_same_entry}")
        wiki.drain(timeout=20)  # returns when every entry written before the call, by any process, is done
        report.states["version"] = newer.state
        print(f"drain   {wiki.status()['queue']} entries left; the second version was {newer.wait()['action']} into the same note")
        print("note    ", wiki.read_note(report.note).body.splitlines()[1])

        # 6. A step that fails. `wait` and `drain` raise FilerError; the entry is retried and, after three failures of its own, given up
        #    (state "failed"): given-up entries are never filed again and count against the queue, so an unattended system must
        #    clear them. `purge(key)` is the public way, and with dry_run=True it only says what it would do.
        broken = wiki.remember("CORRUPT: unreadable sensor frame", key="frame-9")
        try:
            broken.wait(timeout=20)
        except FilerError as error:
            report.failed_receipt_error = str(error)
            print("failed  ", error)
        report.states["broken"] = broken.state
        print("status  ", {k: wiki.status()[k] for k in ("queue", "failed", "filer", "last_error")})
        preview = wiki.purge("frame-9", dry_run=True)
        assert preview is not None and preview.entries == 1
        wiki.purge("frame-9")
        report.states["broken_after_purge"] = broken.state  # "forgotten"

        # 7. Forget a memory with everything written from it: dry_run first. It removes the entries, their raw copies and every note
        #    that cites them; the next search no longer finds any of it. `None` means nothing was stored under that key.
        dry = wiki.purge("pump-7", dry_run=True)
        assert dry is not None
        report.dry_run_changed_nothing = (bundle / report.note).exists() and bool(wiki.search("bearing"))
        gone = wiki.purge("pump-7")
        assert gone is not None
        report.purged_notes = gone.notes
        report.states["purged"] = receipt.state
        print(f"purge   dry run would remove {dry.notes}; done: notes={gone.notes} entries={gone.entries}")
        print("search  after the purge:", list(wiki.search("bearing")))
        print("again   purge of a key nobody holds:", wiki.purge("pump-7"))

        # 8. QueueFull: the queue (256 entries not done) is full, and nothing was written. A producer that must not block (a control
        #    loop) passes timeout=0 and decides: retry after `retry_after_s`, drop the observation, or write it somewhere else.
        #    Here filing is held at the gate, so one writer fills its share of the queue.
        report.queue_full_reason, report.queue_full_retry_after_s, report.queue_waiting_after_refusal = fill_the_queue(full_bundle)
        print(f"full    reason={report.queue_full_reason} retry_after_s={report.queue_full_retry_after_s}")
        print(f"        the refused entry was not written: queue={report.queue_waiting_after_refusal}")
        report.model_calls = wiki.usage.llm.calls + wiki.usage.classifier.calls
        print("model calls:", report.model_calls)
    finally:
        gate.set()
        if other is not None:
            other.close()
        wiki.close()
        log.setLevel(level)
    return report


def fill_the_queue(bundle: Path) -> tuple[str, float | None, int]:
    """Write observations with no wait until the queue refuses one; return the refusal's reason, retry_after_s and the queue then."""
    gate = threading.Event()  # never set before the end: nothing is filed, so the queue only grows
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), steps=make_steps(gate))
    try:
        n = 0
        while True:
            try:
                wiki.remember(f"Sensor reading number {n}", key=f"reading-{n}", timeout=0.0)
            except QueueFull as full:
                # "full" (the queue), "share" (the last places are kept for writers that keep few: this one is a busy job),
                # "busy" (other writers held the journal) or "stall" (nobody files). `retry_after_s` is None when nobody files.
                print(f"refused after {n} entries: {full.reason}, {full.queue}/{full.queue_limit} waiting, oldest {full.oldest_s} s")
                return str(full.reason), full.retry_after_s, wiki.status()["queue"]
            n += 1
    finally:
        gate.set()  # the entries stay in the journal: the next process that opens this folder files them
        wiki.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
