"""The failure paths an integrator must handle, each one triggered for real and caught, with the state it leaves.

Everything llmw2 raises on purpose derives from `WikiError`; this example walks through the branches in the order an
integrator meets them: a spending cap, a provider that fails, a model that answers nonsense, a step that returns the wrong
thing, bad input, a note edited by a person while it was being filed, and broken configuration. After each one it prints
what was raised, the wiki's state (`wiki.check()` is the integrity check: an empty list means every note, link and index is
consistent) and the reaction that fits, which `react` writes as code: copy it as the skeleton of your own handler.

The models are in-file stand-ins that subclass the real `LLM` (see custom_providers.py for the contract), so this needs NO
API key and no network, and each failure is made on demand. Steps are tiny custom ones that call the writer through
`ctx.llm.json`; with the shipped CLASSIC or CROW steps the same errors arrive from the same calls.

    python examples/errors_and_budget.py [bundle-folder]

Without a folder it uses a temporary one.
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from llmw2 import (
    LLM,
    BatchReport,
    Candidate,
    Change,
    ChangeBatch,
    ConfigError,
    DiskFull,
    FailedBacklog,
    FilerError,
    Folder,
    InputError,
    Item,
    ModelError,
    Note,
    NoteChanged,
    NoteDraft,
    Origin,
    QueueFull,
    ReplyInvalid,
    Route,
    Source,
    SpendingCap,
    StepContext,
    StepError,
    Steps,
    SyncReport,
    UsageTracker,
    Wiki,
    WikiConfig,
    estimate,
    sync,
)
from llmw2.config import LLMConfig
from llmw2.errors import BundleFormatError

# -- what to do about each error --------------------------------------------------------------------------------------

def react(error: BaseException) -> str:
    """The reaction that fits an error llmw2 raised. The order of the tests matters: a subclass must be tested before its parent.

    None of these leaves a half-filed document: a call that raises has written nothing for its document, so there is
    nothing to clean up before the reaction. `except WikiError` catches all of them (and only them), as a last branch.
    """
    if isinstance(error, SpendingCap):  # not a ModelError on purpose: it must never be mistaken for a failing provider
        return "stop; ask for more budget, then run again (what was filed is kept, and a sync resumes where it stopped)"
    if isinstance(error, NoteChanged):  # an InputError too: test it first
        return "retry the same call: a person edited a note meanwhile, the edit is safe and nothing was written for this document"
    if isinstance(error, InputError):
        return "reject the input and tell whoever sent it; retrying the same input cannot work"
    if isinstance(error, ConfigError | BundleFormatError):
        return "stop and fix the settings (or install the llmw2 that wrote the folder); never retry in a loop"
    if isinstance(error, StepError):
        return "a bug in a custom step (error.step names it): fix the code; the data is not at fault"
    if isinstance(error, ReplyInvalid):  # a ModelError too: test it first. The reply belongs to the document, the endpoint is fine
        return "skip or quarantine this document and go on with the others (a batch already does); maybe retry it with another model"
    if isinstance(error, ModelError):
        if error.status in (401, 403):
            return "the key is refused: ask the user to fix the settings"
        # status None: no HTTP answer (a network failure, or a missing key of the writer, which is a ModelError too: read the message)
        if error.status is None or error.status == 429 or error.status >= 500:
            return "the endpoint is failing: back off and retry later (a batch or a sync stops and keeps its place)"
        return "the provider refused the request: stop and read the message"
    if isinstance(error, FailedBacklog):  # a QueueFull too: test it first. Entries given up fill the queue: waiting will not help
        return "resolve the entries that were given up, then try again"
    if isinstance(error, QueueFull):
        return f"nothing was saved: try again in about {error.retry_after_s} seconds, or slow the writers down"
    if isinstance(error, DiskFull):  # an OSError too
        return "free space on the disk of the bundle; nothing was acknowledged"
    if isinstance(error, FilerError):
        return "an entry failed or was given up in the background filer: look at its message, then resolve or re-file it"
    return "an error llmw2 raised on purpose that this handler does not know: log it and stop"


def caught(name: str, error: BaseException, wiki: Wiki | None = None) -> None:
    print(f"  {name}: {type(error).__name__}: {str(error)[:100]}")
    if wiki is not None:
        print(f"      wiki.check() = {wiki.check()}")
    print(f"      -> {react(error)}")


# -- the stand-ins --------------------------------------------------------------------------------------------------

class NoteReply(BaseModel):
    title: str
    summary: str
    body: str


class ScriptedLLM(LLM):
    """A writer that fails on demand. `outage` makes every call fail with that HTTP status, `garbage_for` makes a reply
    that is not JSON for any source containing that text, and `cost` is what each call reports it cost (USD)."""

    def __init__(self, usage: UsageTracker, *, cost: float | None = 0.001) -> None:
        super().__init__(LLMConfig(model="stand-in-writer", api_key="unused"), usage)
        self.cost = cost
        self.outage: int | None = None
        self.garbage_for: str | None = None
        self.calls = 0

    def chat(
        self, messages: list[dict[str, str]], *, op: str = "", json_mode: bool = False, max_tokens: int | None = None
    ) -> str:
        # Before the request: raises SpendingCap once a cap is spent, so no call goes out (and none is paid).
        self.usage.check()
        self.calls += 1
        if self.outage is not None:
            # A provider that fails: raise ModelError with its HTTP status; nothing is recorded, as for a real failed request.
            raise ModelError("provider overloaded, try again later", status=self.outage)
        title, text = messages[-1]["content"].split("\n\n")[:2]
        # After the request, with the cost the provider reported: this is what caps and `estimate` are made of.
        self.usage.record("llm", self.model, 100, 20, op=op, cost=self.cost)
        if self.garbage_for and self.garbage_for in text:
            return "I am sorry, I cannot answer in JSON."  # LLM.json asks twice more, then raises ReplyInvalid
        return json.dumps({"title": title, "summary": text.split(". ")[0], "body": text})


def summarize(ctx: StepContext, source: Source) -> Candidate:
    reply = ctx.llm.json("You write wiki notes.", f"{source.title}\n\n{source.text}", NoteReply, op="demo/summarize")
    return Candidate(reply.title, reply.summary, [], reply.body)


def route(ctx: StepContext, root: Folder, cand: Candidate) -> Route:
    inbox = root.subfolder("inbox")
    return Route(root, False, [inbox] if inbox else [], create=[("inbox", "Everything filed in this example.")])


def match(ctx: StepContext, pool: list[Note], cand: Candidate) -> Note | None:
    return next((n for n in pool if n.title == cand.title), None)  # the same title is the same document


class Editor:
    """A person with the note open in their editor. `armed`: the next merge is interrupted by a save of theirs."""

    armed = False

    def save(self, note: Note) -> None:
        if self.armed:
            self.armed = False
            note.path.write_text(note.path.read_text(encoding="utf-8") + "\nHand edit: checked on site.\n", encoding="utf-8")


def make_steps(editor: Editor | None = None) -> Steps:
    def merge(ctx: StepContext, note: Note, source: Source) -> NoteDraft:
        if editor is not None:
            editor.save(note)  # between the read of the note and its write, as in real life with a person or another process
        return NoteDraft(title=note.title, summary=note.summary, body=note.main_body() + "\n\n" + source.text)

    return Steps(
        name="errors-demo",
        summarize=summarize,
        route=route,
        match=match,
        consolidate=lambda ctx, note, cand: True,
        merge=merge,
        relate=lambda ctx, note, others: [],
    )


def make_wiki(bundle: Path, llm: ScriptedLLM, steps: Steps | None = None) -> Wiki:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm, steps=steps or make_steps())
    wiki.init()
    return wiki


class Drive:
    """A source whose documents are in a dict {id: (version, text)}: see sync_connector.py."""

    name, account = "drive", "demo"

    def __init__(self, items: dict[str, tuple[str, str]]) -> None:
        self.items = items

    def changes(self, cursor: str | None) -> ChangeBatch:
        seen: dict[str, str] = json.loads(cursor) if cursor else {}
        now = {i: v for i, (v, _) in self.items.items()}
        changes = [Change("upsert", Origin(self.name, self.account, i, version=v), f"{i}.md") for i, v in now.items() if seen.get(i) != v]
        return ChangeBatch(changes, json.dumps(now))

    def fetch(self, change: Change) -> bytes:
        return self.items[change.origin.id][1].encode("utf-8")


@dataclass
class Run:
    """What main() leaves for a test: the errors it caught by name, the reports, and the wikis."""

    caught: dict[str, BaseException] = field(default_factory=dict)
    wikis: dict[str, Wiki] = field(default_factory=dict)
    reports: dict[str, SyncReport | BatchReport] = field(default_factory=dict)
    estimates: dict[str, dict[str, Any]] = field(default_factory=dict)
    llm: ScriptedLLM | None = None


def main(bundle: Path | None = None) -> Run:
    bundle = bundle or Path(tempfile.mkdtemp(prefix="llmw2-errors-"))
    run = Run()
    try:
        scenarios(bundle, run)
    finally:
        for wiki in run.wikis.values():  # close every Wiki you open, after an error too: its filer stops, its index files are released
            wiki.close()
    return run


def scenarios(bundle: Path, run: Run) -> None:
    llm = run.llm = ScriptedLLM(UsageTracker())
    wiki = run.wikis["main"] = make_wiki(bundle / "main", llm)

    # 1. A spending cap on your own loop. `wiki.tracker.limit(usd)` stops the calls made inside the block (in this thread)
    # once the cost the provider reported reaches the cap; other work on the tracker goes on. A document being filed is never
    # cut off halfway, so the cap is checked when the next one starts: the wiki is consistent, whatever was filed stays.
    print("== 1. SpendingCap: a cap of $0.002 with a writer that costs $0.001 a call")
    filed = []
    try:
        with wiki.tracker.limit(0.002):
            for n in range(1, 5):
                filed.append(wiki.ingest(f"Pump P-{n} moves {n} litres a second.", title=f"Pump P-{n}").note)
    except SpendingCap as e:
        run.caught["cap"] = e
        caught("cap", e, wiki)
        print(f"      filed before it: {filed}")
    # Ask the user (or your budget service); raise the cap and go on with what was not filed.
    with wiki.tracker.limit(0.01):
        for n in range(len(filed) + 1, 5):
            wiki.ingest(f"Pump P-{n} moves {n} litres a second.", title=f"Pump P-{n}")
    print(f"      with a higher cap the rest is filed: {len(wiki.tree().all_notes())} notes")

    # 2. A cap on a sync, and an estimate before it. `estimate` fetches and files nothing; it multiplies the documents the
    # connector would send by the mean cost per document of this wiki's earlier syncs (None before the first one).
    print("== 2. sync: estimate, max_cost, and resuming")
    sync_wiki = run.wikis["sync"] = make_wiki(bundle / "sync", llm)
    drive = Drive({f"manual-{i}": ("v1", f"Manual {i} describes valve {i}.") for i in range(3)})
    run.estimates["first"] = estimate(sync_wiki, drive)
    print("  before the first sync:", run.estimates["first"])  # no history: cap the first run with max_cost
    sync(sync_wiki, drive, concurrency=1)
    drive.items.update({f"update-{i}": ("v1", f"Update {i} describes pump {i}.") for i in range(6)})
    run.estimates["second"] = estimate(sync_wiki, drive)
    print("  before the second sync:", run.estimates["second"])
    capped = sync(sync_wiki, drive, concurrency=1, max_cost=0.003)
    run.reports["capped"] = capped
    # A spent cap is NOT an exception here: the sync returns a report. `stopped` says why, `errors` lists the documents that
    # failed; the cursor stays at the last page finished, so the next run does not pay again for what was filed.
    print(f"  max_cost 0.003 -> created {capped.created}, stopped: {capped.stopped}")
    print(f"      wiki.check() = {sync_wiki.check()}")
    resumed = run.reports["resumed"] = sync(sync_wiki, drive, concurrency=1, max_cost=0.02)
    print(f"  resumed with a higher cap -> created {resumed.created}, skipped {resumed.skipped} (already filed)")
    print(f"      stopped: {resumed.stopped}")
    try:
        sync(sync_wiki, drive, max_cost=0)
    except InputError as e:  # a cap must be above 0: that is the caller's mistake, raised at once
        run.caught["cap_zero"] = e
        caught("max_cost=0", e)

    # 3. A provider that fails. `ModelError.status` is the HTTP status when the provider answered with an error.
    print("== 3. ModelError: the provider is overloaded (503)")
    llm.outage = 503
    try:
        wiki.ingest("Pump P-9 is new.", title="Pump P-9")
    except ModelError as e:
        run.caught["model"] = e
        caught("ingest", e, wiki)
    # A batch does not raise: it stops, says why, and hands back the documents it did not reach.
    items = [Item(f"note-{i}.txt", text=f"Valve V-{i} closes in two seconds.") for i in range(3)]
    stopped = run.reports["outage"] = wiki.ingest_many(items)
    print(f"  ingest_many: stopped={stopped.stopped!r}, filed {len(stopped.results)}, not done {len(stopped.not_done)}")
    llm.outage = None
    retried = run.reports["retried"] = wiki.ingest_many(stopped.not_done)  # back off, then give it back exactly what is left
    print(f"      after the outage: {[r.action for _, r in retried.results if not isinstance(r, Exception)]}")

    # 4. A model that answers something that is not the JSON asked for. `LLM.json` asks twice more (the second time in JSON
    # mode), then raises ReplyInvalid, a ModelError: test for it first. It belongs to the document, not to the endpoint.
    print("== 4. ReplyInvalid: one document makes the model answer nonsense")
    llm.garbage_for = "XJ-9"
    before = llm.calls
    try:
        wiki.ingest("Gauge XJ-9 reads in bars.", title="Gauge XJ-9")
    except ReplyInvalid as e:
        run.caught["invalid"] = e
        caught("ingest", e, wiki)
        print(f"      the model was asked {llm.calls - before} times before giving up")
    texts = ["Tank T-1 holds ten cubic metres.", "Gauge XJ-9 reads in bars.", "Tank T-2 is empty."]
    batch = run.reports["mixed"] = wiki.ingest_many([Item(f"tank-{i}.txt", text=t) for i, t in enumerate(texts)])
    outcomes = [type(r).__name__ if isinstance(r, Exception) else r.action for _, r in batch.results]
    print(f"  ingest_many: {outcomes}, stopped={batch.stopped!r}")
    llm.garbage_for = None  # the bad document is in the batch's results; the other two are filed

    # 5. A step that returns the wrong thing. `StepError.step` names the step; nothing was written for the document.
    print("== 5. StepError: a custom step returns an empty title")
    broken = Steps(name="broken", summarize=lambda ctx, source: Candidate("", "s", [], "b"), route=route, match=match)
    broken_wiki = run.wikis["broken"] = make_wiki(bundle / "broken", llm, broken)
    try:
        broken_wiki.ingest("Anything at all.")
    except StepError as e:
        run.caught["step"] = e
        caught(f"ingest (step={e.step!r})", e, broken_wiki)
        print(f"      notes in the wiki: {len(broken_wiki.tree().all_notes())}")

    # 6. Input the library cannot use. InputError is also a ValueError. Validate at your boundary and answer the caller.
    print("== 6. InputError")
    for name, call in {
        "ask('')": lambda: wiki.ask("   "),
        "ingest('')": lambda: wiki.ingest(""),
        "Item(no content)": lambda: Item("empty.txt"),
    }.items():
        try:
            call()
        except InputError as e:
            run.caught[name] = e
            caught(name, e)

    # 7. A note edited while it was being filed. The store compares each note's file with what it read before it writes: a
    # change by a person or another process is never overwritten. The document is NOT filed (nothing is written for it),
    # the hand edit stays, and filing the document again merges into the edited note.
    print("== 7. NoteChanged: a person saves the note while a merge is on its way")
    editor = Editor()
    edited = run.wikis["edited"] = make_wiki(bundle / "edited", llm, make_steps(editor))
    edited.ingest("Valve V-1 closes in two seconds.", title="Valve V-1")
    editor.armed = True
    try:
        edited.ingest("Valve V-1 was serviced on site.", title="Valve V-1")
    except NoteChanged as e:  # an InputError too: catch it first
        run.caught["changed"] = e
        caught("ingest", e, edited)
    again = edited.ingest("Valve V-1 was serviced on site.", title="Valve V-1")  # the reaction: the same call again
    body = (edited.cfg.bundle / again.note).read_text(encoding="utf-8")
    print(f"      retried: {again.action}; the hand edit is kept: {'Hand edit' in body}; the new text is in: {'serviced' in body}")
    # In a batch (`ingest_many`, `sync`) a NoteChanged is a result, counted by `BatchReport.conflicts`; the next run retries it.

    # 8. Broken configuration. A missing key of the CROW classifier is a ConfigError, never a ModelError: every step falls
    # back to the LLM when the classifier fails, so a missing key taken for a failure would silently run a worse wiki.
    print("== 8. ConfigError and BundleFormatError")
    try:
        WikiConfig.from_env({"OKF_RELATE_RARE_VALUES": "maybe"})
    except ConfigError as e:
        run.caught["env"] = e
        caught("from_env", e)
    crow = run.wikis["crow"] = Wiki(WikiConfig(bundle=bundle / "crow", mode="crow"), llm=llm)  # no classifier, and no key for the built one
    crow.init()
    try:
        crow.ingest("Pump P-1 moves one litre a second.", title="Pump P-1")
    except ConfigError as e:
        run.caught["key"] = e
        caught("crow ingest", e, crow)
    # A folder written by a newer llmw2 is not opened, and not touched.
    newer = bundle / "newer"
    (newer / ".llmw2").mkdir(parents=True)
    (newer / ".llmw2" / "format").write_text("999\n", encoding="utf-8")
    try:
        Wiki(WikiConfig(bundle=newer, mode="classic"))
    except BundleFormatError as e:
        run.caught["format"] = e
        caught("open", e)

    # Not triggered here, because they need a faulting disk or a busy journal: QueueFull and FailedBacklog come from
    # `Wiki.remember` when the queue of entries not yet filed is full (QueueFull.retry_after_s says when to come back;
    # FailedBacklog when entries given up fill it); FilerError from `Wiki.drain` and `status` when the background filer
    # failed on an entry; DiskFull when the disk of the bundle has less room than filing needs. `react` above says what to do.
    for error in (QueueFull("full", retry_after_s=2.0), FailedBacklog("given up"), DiskFull("no room"), FilerError("entry failed")):
        print(f"  (not triggered) {type(error).__name__}: {react(error)}")


if __name__ == "__main__":
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")  # messages may hold characters a Windows console lacks
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
