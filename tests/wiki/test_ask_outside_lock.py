# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""With the client's models the filing of an entry of `remember`'s queue never waits for a reply with the wiki's lock held
(`agents.ahead.Kept`, `Wiki._file`): another writer goes on whatever the step the client stopped at; what was answered is not asked
again unless the wiki changed; a call that failed falls back as before. A direct `ingest` keeps the lock while it asks."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import json
import os
import threading
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.agents import ahead, revisions
from llmw2.agents.steps_classic import MODIFY, NEW, NONE
from llmw2.bundle import origin_index
from llmw2.errors import ModelError
from llmw2.memory import ClientFiling
from llmw2.models.relay import Relay, RelayClassifier, RelayLLM, relayed
from llmw2.models.usage import UsageTracker

WAIT = 5.0  # seconds a test waits for another thread before calling it a bug
NOTE = "Target note"
OLD = NOTE + "\n\n" + "\n".join(f"Clause {i}: the supplier {w} delivers {10 + i} crates of green coffee to the warehouse."
                                 for i, w in enumerate(("alder", "birch", "cedar", "dogwood", "elm", "fir", "ginkgo", "hazel")))
OLD += "\nPayment is due in 45 days."
NEW_VERSION = OLD.replace("45 days", "60 days")
OTHER = NOTE + "\n\nThe courier larkspur also delivers on Fridays."


class Client(Relay):
    """A client that answers in the caller's thread, from the request alone; at step `stop` it waits for `go`."""

    def __init__(self, *, stop: str = "", merge: bool = True, new_folder: bool = False, fail: str = "") -> None:
        super().__init__()
        self.stop, self.merge, self.new_folder, self.fail = stop, merge, new_folder, fail
        self.stopped, self.go = threading.Event(), threading.Event()
        self.steps: list[str] = []
        self.asked: list[tuple[str, str]] = []
        self.on_step: Callable[[str], None] | None = None

    def call(self, kind: str, step: str, system: str, prompt: str) -> str:
        self.steps.append(step)
        self.asked.append((step, prompt))
        if step == self.stop and not self.stopped.is_set():
            self.stopped.set()
            assert self.go.wait(30)
        if self.on_step is not None:
            self.on_step(step)
        if step == self.fail:
            raise ModelError("no reply")
        if kind == "decide":
            questions = json.loads(prompt.split("<questions>\n", 1)[1].split("\n</questions>", 1)[0])
            return json.dumps({"answers": {key: self.decide(q) for key, q in questions.items()}})
        if step == "librarian/name_folder":
            return json.dumps({"name": "delta", "description": "Notes of delta."})
        if step == "librarian/relate":
            return json.dumps({"related": []})
        source = prompt.split("<source>\n")[-1].split("\n</source>")[0]
        return json.dumps({"title": NOTE, "summary": "Terms of the suppliers.", "tags": [], "body": source})

    def decide(self, q: dict[str, Any]) -> Any:
        if q["type"] == "choice":
            options = list(q["criteria"])
            wanted = [NEW, NONE] if self.new_folder else [MODIFY if self.merge else "", "/alpha"]
            return {next((o for o in wanted if o in options), options[-1]): 1.0}
        text = q["instructions"]
        if "same subject as the note titled" in text:
            return 0.95 if self.merge and f'"{NOTE}"' in text else 0.02
        return 0.9 if "Other note" in text else 0.02


def client_wiki(bundle: Path, client: Relay) -> ClientFiling:
    """The wiki the MCP server files the queue with; used directly, it is the client's wiki."""
    usage = UsageTracker()
    cfg = relayed(WikiConfig(bundle=bundle, mode="crow", mcp_models="client"))
    wiki = ClientFiling(cfg, llm=RelayLLM(client, usage), classifier=RelayClassifier(client, usage))
    wiki.invalid = Counter()
    return wiki


@pytest.fixture
def seeded(tmp_path: Path) -> Path:
    wiki = client_wiki(tmp_path, Client())
    wiki.init()
    alpha = wiki.create_folder("/", "alpha", "Notes of alpha.")
    wiki.create_folder("/", "beta", "Notes of beta.")
    with wiki.store.lock():
        wiki.store.write_note(
            alpha, title="Other note", summary="Another.", body="Roasting profiles.", tags=[], source={"resource": "/raw/other.md"}
        )
    wiki.close()
    return tmp_path


def queued(wiki: Wiki, text: str, **how: Any) -> Any:
    """What the filer of `wiki` makes of `text`, kept with `remember`."""
    try:
        return SimpleNamespace(**wiki.remember(text, title=NOTE, **how).wait(30))
    finally:
        wiki.close()


def filing(wiki: Wiki, text: str, *, direct: bool = False, **how: Any) -> tuple[threading.Thread, list[Any]]:
    done: list[Any] = []

    def run() -> None:
        done.append(wiki.ingest(text, title=NOTE) if direct else queued(wiki, text, **how))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, done


def writes_meanwhile(bundle: Path, name: str = "gamma") -> bool:
    """Whether another writer of the wiki gets its turn."""
    other = client_wiki(bundle, Client())
    thread = threading.Thread(target=lambda: other.create_folder("/", name, f"Notes of {name}."), daemon=True)
    thread.start()
    thread.join(WAIT)
    return not thread.is_alive()


@pytest.mark.parametrize(
    "stop", ["route", "match+relate", "consolidate", "librarian/merge", "relate", "librarian/name_folder", "revise/identity"]
)
def test_another_writer_goes_on_while_the_client_has_not_replied(seeded: Path, stop: str) -> None:
    # ARRANGE: a note the next document is merged into, or revises
    revise = stop.startswith("revise")
    if revise or stop != "librarian/name_folder":
        queued(client_wiki(seeded, Client(merge=False)), OLD, key="doc.md" if revise else None)
    client = Client(stop=stop, new_folder=stop == "librarian/name_folder", merge=stop != "librarian/name_folder")

    # ACT
    thread, done = filing(client_wiki(seeded, client), NEW_VERSION if revise else OTHER, key="doc.md" if revise else None)
    assert client.stopped.wait(WAIT), client.steps
    free = writes_meanwhile(seeded)
    client.go.set()
    thread.join(30)

    # ASSERT
    assert free, f"the wiki's lock was held while the client had not replied to {stop}"
    assert done and done[0].note, client.steps
    assert [p for p in client_wiki(seeded, Client()).check() if p.severity != "warning"] == []


@pytest.mark.parametrize("stop", ["route", "match+relate", "consolidate", "librarian/merge", "relate"])
def test_a_direct_ingest_keeps_the_lock_while_the_client_thinks_and_asks_what_it_asked(seeded: Path, stop: str) -> None:
    client_wiki(seeded, Client(merge=False)).ingest(OLD, title=NOTE)
    client, written = Client(stop=stop), []
    thread, done = filing(client_wiki(seeded, client), OTHER, direct=True)
    assert client.stopped.wait(WAIT), client.steps

    other = client_wiki(seeded, Client())
    writer = threading.Thread(target=lambda: written.append(other.create_folder("/", "gamma", "Notes of gamma.")), daemon=True)
    writer.start()
    writer.join(0.5)
    held = not written
    client.go.set()
    thread.join(30)
    writer.join(WAIT)

    assert held and written, f"the wiki's lock was let go while the client had not replied to {stop}"
    assert done and done[0].action == "merged"
    assert client.steps == ["librarian/summarize", "route", "match+relate", "consolidate", "librarian/merge", "relate"]


def test_nothing_is_asked_twice_when_nobody_else_writes(seeded: Path) -> None:
    queued(client_wiki(seeded, Client(merge=False)), OLD)
    client = Client()

    result = queued(client_wiki(seeded, client), OTHER)

    assert result.action == "merged"
    assert len(client.asked) == len(set(client.asked)), client.steps


def test_a_folder_made_while_the_client_thinks_does_not_make_it_choose_the_folder_again(seeded: Path) -> None:
    client = Client(stop="route", merge=False)
    thread, done = filing(client_wiki(seeded, client), OTHER)
    assert client.stopped.wait(WAIT)
    assert writes_meanwhile(seeded)
    client.go.set()
    thread.join(30)

    assert done and done[0].note.startswith("alpha/") and client.steps.count("route") == 1, client.steps


def route_key(*options: tuple[str, str]) -> ahead.Key:
    return ("choice", "route", "the note", "which folder", options)


ALPHA, BETA, GAMMA = ("/alpha", "Notes of alpha."), ("/beta", "Notes of beta."), ("/gamma", "Notes of gamma.")


@pytest.mark.parametrize(
    ("offered", "asked_again"),
    [((ALPHA, BETA, GAMMA), False), ((BETA, GAMMA), True), (((ALPHA[0], "Other things."), BETA), True), ((ALPHA,), True)],
    ids=["folder added", "folder gone", "description changed", "other folder gone"],
)
def test_the_votes_of_a_route_stand_only_when_folders_were_added(offered: tuple[tuple[str, str], ...], asked_again: bool) -> None:
    kept = ahead.Kept()
    replies = iter(["first", "second"])

    def section(*options: tuple[str, str]) -> list[str]:
        kept.start()
        return [kept.take(route_key(*options), lambda: next(replies)) for _ in range(2)]

    for _ in range(2):  # one vote asked at each pass
        with pytest.raises(ahead.Unanswered):
            section(ALPHA, BETA)
        kept.ask()

    if asked_again:
        with pytest.raises(ahead.Unanswered):
            section(*offered)
    else:
        assert section(*offered) == ["first", "second"] and kept.stale == 0


def test_the_sentences_to_check_are_all_asked_in_one_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    # ARRANGE: ten sentences of the old body hold a value the source keeps and the new body lacks
    sentences = [f"Depot {i} holds {100 + i} crates of coffee." for i in range(10)]
    kept, made = ahead.Kept(), []
    passage = revisions._passage  # one worker, slower than the first Unanswered comes back: what `map` would cancel
    monkeypatch.setattr(revisions, "KEPT_WORKERS", 1)
    monkeypatch.setattr(revisions, "_passage", lambda *a: time.sleep(0.02) or passage(*a))

    class Still:
        def nouls(self, state: str, questions: dict[str, str], *, op: str = "") -> dict[str, float]:
            made.append(state)
            return {"q": 1.0}

    ctx = SimpleNamespace(classifier=ahead.AheadClassifier(Still(), kept, ahead=False))

    def section() -> list[str]:
        kept.start()
        return revisions.kept_sentences(ctx, " ".join(sentences), " ".join(sentences), "Nothing yet.", set())  # type: ignore[arg-type]

    # ACT
    with pytest.raises(ahead.Unanswered):
        section()
    kept.ask()
    out = section()

    # ASSERT
    assert out == sentences and len(made) == 10 and kept.stale == 0


def test_a_pass_that_is_undone_does_not_make_the_next_read_every_copy_again(seeded: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # ARRANGE: a document with a key, in a wiki with many copies on disk for long enough to be trusted
    seed = client_wiki(seeded, Client(merge=False))
    with seed.store.lock():
        for i in range(20):
            seed.store.save_raw(f"An old text number {i}.", title=f"old {i}", resource=None)
    queued(seed, OLD, key="doc.md")
    old = time.time() - 60
    for path in (seeded / "raw").glob("*.md"):
        os.utime(path, (old, old))
    parsed: list[str] = []
    parse = origin_index._parse_copy
    monkeypatch.setattr(origin_index, "_parse_copy", lambda name, entry: parsed.append(name) or parse(name, entry))

    # ACT
    client = Client()
    queued(client_wiki(seeded, client), NEW_VERSION, key="doc.md")

    # ASSERT: every copy is read once; the passes that follow read what the undone one wrote
    assert len(client.asked) > 2, client.steps
    repeated = {name for name in parsed if parsed.count(name) > 1}
    assert len(repeated) <= 2, sorted(repeated)


def test_a_wiki_that_changes_under_every_pass_ends_with_the_lock_held(seeded: Path) -> None:
    # ARRANGE: at every match another writer adds a note to the folder, so the next pass asks about other notes
    client, made, writers = Client(merge=False), [], []

    def add(name: str) -> bool:
        other = client_wiki(seeded, Client())

        def write() -> None:
            with other.store.lock():
                alpha = other.store.load().find("alpha")
                other.store.write_note(
                    alpha, title=name, summary="More.", body=f"Other note {name}.", tags=[], source={"resource": f"/raw/{name}.md"}
                )

        thread = threading.Thread(target=write, daemon=True)
        writers.append(thread)
        thread.start()
        thread.join(WAIT if len(made) <= ahead.STALE_PASSES else 0.5)
        return not thread.is_alive()

    def change(step: str) -> None:
        if step == "match+relate" and len(made) <= ahead.STALE_PASSES + 1:
            made.append(add(f"gamma{len(made)}"))

    client.on_step = change

    result = queued(client_wiki(seeded, client), OTHER)

    for writer in writers:  # the last one waited for the section
        writer.join(WAIT)
    assert result.action == "created"
    assert made[: ahead.STALE_PASSES] == [True] * ahead.STALE_PASSES and False in made, made


def test_the_first_reading_of_the_tree_is_made_before_the_lock(seeded: Path) -> None:
    wiki = client_wiki(seeded, Client(merge=False))
    load, free = wiki.store.load, []

    def watched() -> Any:
        free.append(wiki.store.lock_is_free())
        return load()

    wiki.store.load = watched  # type: ignore[method-assign]

    queued(wiki, OTHER)

    assert free[0] and not all(free)


def test_with_no_place_to_read_the_tree_is_first_read_under_the_lock(seeded: Path) -> None:
    wiki = client_wiki(seeded, Client(merge=False))
    load, free = wiki.store.load, []

    def watched() -> Any:
        free.append(wiki.store.lock_is_free())
        return load()

    wiki.store.load = watched  # type: ignore[method-assign]
    wiki.store.reading = lambda notes: contextlib.nullcontext(False)  # type: ignore[method-assign, assignment]

    assert queued(wiki, OTHER).action == "created"
    assert not free[0]


def test_a_call_that_fails_falls_back_as_before(seeded: Path) -> None:
    # relate after a merge fails: the note is written without the links, and the failed call is not made again
    queued(client_wiki(seeded, Client(merge=False)), OLD)
    client = Client(fail="relate")

    result = queued(client_wiki(seeded, client), OTHER)

    assert result.action == "merged" and client.steps.count("relate") == 1 and client.steps.count("librarian/relate") <= 1


def test_the_answers_kept_are_read_again_in_each_pass_votes_and_errors_too() -> None:
    kept = ahead.Kept()
    replies = iter(["first", "second"])

    def fails() -> str:
        raise ModelError("down")

    def section() -> list[str]:
        kept.start()
        out = [kept.take(("vote",), lambda: next(replies)), kept.take(("vote",), lambda: next(replies))]
        try:
            kept.take(("other",), fails)
        except ModelError as e:
            out.append(str(e))
        return out

    for _ in range(3):
        with pytest.raises(ahead.Unanswered):
            section()
        kept.ask()

    assert section() == section() == ["first", "second", "down"] and kept.stale == 0


def test_one_change_of_the_wiki_is_counted_once_however_many_passes_follow() -> None:
    kept = ahead.Kept()

    def section(*keys: str) -> None:
        kept.start()
        for key in keys:
            kept.take((key,), str)

    steps = ("match", "merge", "relate")
    for keys in [("route",), *(("route-changed", *steps[:n]) for n in (1, 2, 3))]:
        with pytest.raises(ahead.Unanswered):
            section(*keys)
        kept.ask()

    assert kept.stale == 1


def test_the_checks_of_the_sentences_are_counted_by_the_span_around_them() -> None:
    usage = UsageTracker()
    sentences = [f"Depot {i} holds {100 + i} crates of coffee." for i in range(10)]

    class Still:
        def nouls(self, state: str, questions: dict[str, str], *, op: str = "") -> dict[str, float]:
            usage.record("classifier", "fake", 10, 1, op=op)
            return {"q": 1.0}

    ctx = SimpleNamespace(classifier=Still())

    with usage.span() as used:
        revisions.kept_sentences(ctx, " ".join(sentences), " ".join(sentences), "Nothing yet.", set())  # type: ignore[arg-type]

    assert used.classifier.calls == 10


def test_in_hybrid_the_usage_of_a_queued_note_counts_what_the_wikis_classifier_decided(seeded: Path) -> None:
    # ARRANGE: the client writes, a classifier of the wiki's own decides and counts its calls
    usage, client = UsageTracker(), Client(merge=False)

    class Counted(RelayClassifier):
        def ask(self, state: str, questions: dict[str, Any], *, op: str = "") -> Any:
            usage.record("classifier", "own", 10, 1, op=op)
            return super().ask(state, questions, op=op)

    cfg = relayed(WikiConfig(bundle=seeded, mode="crow", mcp_models="client"))
    wiki = ClientFiling(cfg, llm=RelayLLM(client, usage), classifier=Counted(client, usage))
    wiki.invalid = Counter()
    file, results = wiki._file, []
    wiki._file = lambda *a, **k: results.append(file(*a, **k)) or results[-1]  # type: ignore[method-assign]

    # ACT
    queued(wiki, OTHER)

    # ASSERT
    counted = results[0].usage.by_op
    assert {op for op in counted if op.startswith("classifier:")} == {op for op in usage.snapshot().by_op if op.startswith("classifier:")}
    assert counted["classifier:route"].calls >= 1
