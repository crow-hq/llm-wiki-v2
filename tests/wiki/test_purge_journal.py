# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`Wiki.purge` and the journal of `remember`: a tombstone forgets the entries of the key, filed or not, the segments that held them and
the undo log are zeroed, and nothing of the text is left in a file of the wiki. The tombstone holds the hash of the key, never the key;
it is completed (`O`) by whoever holds the lease, and a purge that was cut is taken up again from the hash."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import os
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import pytest

from llmw2 import FilerError, IngestResult, Item, ModelError, NoteChanged, Origin, sync
from llmw2 import filer as F
from llmw2.bundle import journal as J
from llmw2.bundle import txn
from llmw2.bundle.document import OKFDocument
from llmw2.bundle.filelock import FileLock
from llmw2.bundle.store import raw_sources
from llmw2.sources.local import LocalFolderSource
from tests.wiki.office_files import xlsx
from tests.wiki.test_remember import make, notes, raws

ROOT = Path(__file__).resolve().parents[2]
SECRET = "the purple falcon lands at midnight by the old mill"
TEXT = f"topic: birds-1\n{SECRET}."
KEY = "mail:falcon-secret-7"
TITLE = "Falcon secret report"


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(F, "IDLE_POLL", 0.01)


def disk(bundle: Path) -> bytes:
    """Every byte of every file under the wiki's folder, the hidden ones included (a lock file that Windows holds is empty)."""
    found = []
    for p in sorted(bundle.rglob("*")):
        if p.is_file():
            try:
                found.append(p.read_bytes())
            except PermissionError:
                assert p.suffix == ".lock" and p.stat().st_size <= 1, p
    return b"".join(found)


def leftovers(bundle: Path, *texts: str) -> list[str]:
    data = disk(bundle)
    return [t for t in texts if t.encode("utf-8") in data or t.encode("utf-16-le") in data]


def complete(w: Any, within: float = 15.0) -> bool:
    """What a purge or a delete leaves to the filer (the journal: seal, reuse, `O`), done as the filer or the wiki's close does it: here
    when the lease is free, else waited for from the filer that holds it. True once no tombstone is left open."""
    end = time.monotonic() + within
    while not w._finish_journal():
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def tombstones(bundle: Path) -> list[J.Record]:
    return [r for r in J.Journal(bundle, writable=False).read().records if r.type == J.T_ENTRY and "forget" in (r.meta.get("state") or {})]


def pending(w: Any) -> list[F.Entry]:
    hub = w._journal()
    hub.refresh()
    return hub.forgets()


def wait_for(cond: Any, seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while not cond():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


# -- the entries of the key ----------------------------------------------------------------------------------------------------


def test_a_queued_entry_is_forgotten_and_nothing_of_it_is_left_in_the_wiki(bundle: Path) -> None:
    w, _ = make(bundle)
    try:
        w._stop_filer()  # nobody files: the entry stays queued
        r = w.remember(TEXT, key=KEY, title=TITLE)
        assert SECRET.encode() in disk(bundle)
        report = w.purge(KEY)
        assert report is not None and report.entries == 1 and report.pending == ["journal"] and report.notes == []
        assert complete(w)
        assert r.state == "forgotten" and r.note is None
        with pytest.raises(FilerError, match="forgotten"):
            r.wait(1)
        assert w.status()["queue"] == 0 and w.status()["warnings"] == []
        assert leftovers(bundle, SECRET, TITLE, KEY) == []
    finally:
        w.close()


def test_a_filed_entry_goes_with_its_note_and_raw_copy_and_the_records_of_its_filing(bundle: Path) -> None:
    w, _ = make(bundle)
    try:
        r = w.remember(TEXT, key=KEY, title=TITLE)
        w.drain(60)
        assert r.state == "filed" and len(notes(bundle)) == 1
        report = w.purge(KEY)
        assert report is not None and report.entries == 1 and report.pending == ["journal"] and len(report.notes) == 1
        assert complete(w)
        assert notes(bundle) == [] and raws(bundle) == [] and r.state == "forgotten"
        assert leftovers(bundle, SECRET, TITLE, KEY) == []
        assert [t.meta["state"]["forget"]["kh"] for t in tombstones(bundle)] == [F.key_hash(KEY)]  # the hash, never the key
    finally:
        w.close()


def test_a_memory_kept_without_a_key_is_purged_by_the_key_of_its_receipt(bundle: Path) -> None:
    w, _ = make(bundle)
    try:
        r = w.remember(TEXT)
        w.drain(60)
        assert r.key.startswith(F.TEXT_KEY) and len(raws(bundle)) == 1
        report = w.purge(r.key)
        assert report is not None and report.pending == ["journal"] and len(report.notes) == 1 and len(report.sources) == 1
        assert complete(w)
        assert notes(bundle) == [] and raws(bundle) == [] and leftovers(bundle, SECRET) == []
    finally:
        w.close()


def test_the_same_text_remembered_after_the_purge_is_a_new_memory(bundle: Path) -> None:
    w, _ = make(bundle)
    try:
        first = w.remember(TEXT, key=KEY)
        w.drain(60)
        w.purge(KEY)
        again = w.remember(TEXT, key=KEY)
        assert again.id != first.id
        w.drain(60)
        assert again.state == "filed" and first.state == "forgotten" and len(notes(bundle)) == 1
    finally:
        w.close()


def test_a_purge_with_nothing_of_the_key_writes_nothing(bundle: Path) -> None:
    w, _ = make(bundle)
    try:
        assert w.purge("mail:nobody") is None
        assert not list((bundle / J.JOURNAL_DIR).glob("*.wal"))
    finally:
        w.close()


def test_a_dry_run_counts_the_entries_and_writes_nothing(bundle: Path) -> None:
    w, _ = make(bundle)
    try:
        w._stop_filer()
        w.remember(TEXT, key=KEY)
        w._journal().journal.prepare()  # the spare segment, made in a thread, is there before the bytes are taken
        before = disk(bundle)
        report = w.purge(KEY, dry_run=True)
        assert report is not None and report.entries == 1 and report.pending == []
        assert disk(bundle) == before and tombstones(bundle) == []
    finally:
        w.close()


def test_an_entry_given_up_is_cleared_by_the_purge_and_frees_its_place(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w, _ = make(bundle)
    try:
        w._stop_filer()
        r = w.remember(TEXT, key=KEY)
        hub = w._journal()
        for _ in range(F.ATTEMPTS):
            hub.journal.append(J.T_ATTEMPT, {"id": r.id, "error": "bad"})
        hub.journal.append(J.T_ABANDON, {"id": r.id, "error": "bad"})
        hub.refresh()
        assert hub.failed_count() == 1 and hub.backlog_bytes()[1] > 0
        w.purge(KEY)
        assert hub.failed_count() == 0 and hub.backlog_bytes() == (0, 0) and r.state == "forgotten"
        assert complete(w)
        assert leftovers(bundle, SECRET) == []
    finally:
        w.close()


# -- how the hub reads a tombstone ---------------------------------------------------------------------------------------------


def small_hub(root: Path) -> F.Hub:
    hub = F.Hub(root)
    hub.journal.close()
    hub.journal = J.Journal(root, shared_hint=False, segment_size=1 << 20)
    hub.journal.prepare()
    return hub


def entry(j: J.Journal, ident: str, text: str, key: str, **kw: Any) -> J.Ref:
    return j.append_entry(text, key=key, hash="h-" + text[:20], id=ident, **kw)


def test_the_tombstone_wins_in_the_same_segment_and_for_a_reader_that_starts_after_it(tmp_path: Path) -> None:
    hub = small_hub(tmp_path)
    j = hub.journal
    entry(j, "a1", "alpha", "k1")
    entry(j, "b1", "beta", "k2")
    j.append_entry("", id="t1", state={"forget": {"kh": F.key_hash("k1")}})
    entry(j, "a1", "alpha", "k1", state={"attempts": 1, "error": "x"})  # a copy carried after the tombstone: stays forgotten
    j.append(J.T_FILED, {"id": "a1", "note": "x.md"})
    entry(j, "a2", "alpha again", "k1")  # remembered again after the purge: a new memory
    for h in (hub, small_hub(tmp_path)):  # the hub that saw it all, and a new one that reads from the start
        h.refresh()
        assert h.entries["a1"].forgotten and h.entries["a1"].filed is None and h.entries["a1"].text == ""
        assert [e.id for e in h.open_entries()] == ["b1", "a2"] and [t.id for t in h.forgets()] == ["t1"]


def test_a_carried_tombstone_does_not_forget_what_was_remembered_after_the_seal(tmp_path: Path) -> None:
    hub = small_hub(tmp_path)
    j = hub.journal
    entry(j, "a1", "alpha", "k1")
    upto = j.seal()
    entry(j, "a2", "alpha after the seal", "k1")
    j.append_entry("", id="t1", state={"forget": {"kh": F.key_hash("k1"), "upto": upto}})
    hub.refresh()
    assert hub.entries["a1"].forgotten and not hub.entries["a2"].forgotten


def test_after_o_the_tombstone_is_done_and_the_next_reuse_takes_it_away(tmp_path: Path) -> None:
    hub = small_hub(tmp_path)
    j = hub.journal
    entry(j, "a1", "alpha", "k1")
    entry(j, "b1", "beta", "k2")
    j.append_entry("", id="t1", state={"forget": {"kh": F.key_hash("k1")}})
    hub.refresh()
    assert F.close_forget(hub, hub.entries["t1"])
    assert hub.entries["t1"].done and [e.id for e in hub.open_entries()] == ["b1"]
    records = J.Journal(tmp_path, writable=False, shared_hint=False).read().records
    assert b"alpha" not in b"".join(r.text for r in records) and [r.kind for r in records].count("O") == 1
    j.append_entry("", id="t2", state={"forget": {"kh": F.key_hash("k2")}})
    hub.refresh()
    assert F.close_forget(hub, hub.entries["t2"])
    left = [r.meta.get("id") for r in J.Journal(tmp_path, writable=False, shared_hint=False).read().records if r.type == J.T_ENTRY]
    assert left == ["t2"]  # t1 was done: not carried; b1 forgotten by t2
    assert not any(b"alpha" in p.read_bytes() or b"beta" in p.read_bytes() for p in (tmp_path / J.JOURNAL_DIR).glob("*.wal"))


class Cut(Exception):
    pass


def test_a_purge_cut_in_the_middle_of_the_reuse_is_taken_up_to_the_same_segment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = small_hub(tmp_path)
    j = hub.journal
    entry(j, "a1", "alpha", "k1")
    j.seal()
    entry(j, "b1", "beta open", "k2")
    j.seal()
    entry(j, "a2", "alpha two", "k1")
    j.append_entry("", id="t1", state={"forget": {"kh": F.key_hash("k1")}})
    hub.refresh()
    real, calls = J.Journal.recycle, {"n": 0}

    def cut(self: J.Journal, number: int) -> bool:
        calls["n"] += 1
        if calls["n"] == 2:
            raise Cut("the power went in the middle of the reuse")
        return real(self, number)

    monkeypatch.setattr(J.Journal, "recycle", cut)
    with pytest.raises(Cut):
        F.close_forget(hub, hub.entries["t1"])
    monkeypatch.setattr(J.Journal, "recycle", real)
    upto = hub.entries["t1"].forget["upto"]  # type: ignore[index]
    again = small_hub(tmp_path)  # a new process: the tombstone's copy says up to where
    again.refresh()
    tomb = again.entries["t1"]
    assert tomb.forget == {"kh": F.key_hash("k1"), "upto": upto} and not tomb.done
    rotations = again.journal.rotations
    assert F.close_forget(again, tomb)
    assert again.journal.rotations == rotations  # nothing sealed anew
    assert [e.id for e in again.open_entries()] == ["b1"]
    data = b"".join(p.read_bytes() for p in (tmp_path / J.JOURNAL_DIR).glob("*.wal"))
    assert b"alpha" not in data and b"beta open" in data


def test_the_guard_of_the_compaction_holds_the_purge_back_and_status_says_so(tmp_path: Path) -> None:
    hub = small_hub(tmp_path)
    j = hub.journal
    entry(j, "big", "x" * 600_000, "k2")  # open, more than half a segment of 1 MiB: it cannot be carried
    j.append_entry("", id="t1", state={"forget": {"kh": F.key_hash("k1")}})
    hub.refresh()
    assert not F.close_forget(hub, hub.entries["t1"])
    assert hub.compact_stopped is not None and [t.id for t in hub.forgets()] == ["t1"]
    warnings = F.status(hub, tmp_path)["warnings"]
    assert any("purges are not complete" in x for x in warnings) and any("compaction is stopped" in x for x in warnings)


# -- the filing, the records of others, the undo log ---------------------------------------------------------------------------


def test_an_entry_purged_while_it_is_being_filed_writes_nothing(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "FORGET_WAIT", 0.5)
    w, llm = make(bundle)
    done: list[Any] = []
    real = llm.chat

    def chat(messages: list[dict[str, str]], **kw: Any) -> str:
        if not done:  # the first model call of the filing: a purge comes in from another thread meanwhile, and ends
            t = threading.Thread(target=lambda: done.append(w.purge(KEY)))
            t.start()
            t.join(30)
        return real(messages, **kw)

    monkeypatch.setattr(llm, "chat", chat)
    try:
        r = w.remember(TEXT, key=KEY)
        wait_for(lambda: bool(done) and not pending(w))
        assert done[0].pending == ["journal"]  # the filer of this process held the lease, busy with the entry
        assert r.state == "forgotten" and notes(bundle) == [] and raws(bundle) == []
        assert leftovers(bundle, SECRET, KEY) == []
    finally:
        w.close()


def test_the_record_of_a_filing_names_its_links_by_id(bundle: Path) -> None:
    w, _ = make(bundle)
    try:
        w.remember("topic: birds-1\nThe heron waits.", key="k:1")
        w.remember("topic: birds-2\nThe owl hunts at night.", key="k:2")
        r = w.remember("topic: birds-3\nThe swan sleeps.", key="k:3")
        w.drain(60)
        related = r.wait(10)["related"]
        ids = {n.id for n in w.store.load().all_notes()}
        assert related and set(related) <= ids
    finally:
        w.close()


@pytest.mark.skipif(sys.platform == "win32", reason="the undo log is a file of lines on Windows, cut to nothing after each section")
def test_the_undo_log_holds_no_path_of_the_purged_note_afterwards(bundle: Path) -> None:
    w, _ = make(bundle)
    try:
        w.remember(TEXT, key=KEY, title=TITLE)
        w.drain(60)
        name = notes(bundle)[0].stem.encode()
        assert name in (bundle / txn.UNDO_FILE).read_bytes()
        w.purge(KEY)
        assert name not in (bundle / txn.UNDO_FILE).read_bytes()
    finally:
        w.close()


def test_wipe_zeroes_every_byte_the_undo_log_used(tmp_path: Path) -> None:
    undo = tmp_path / txn.UNDO_FILE
    undo.parent.mkdir(parents=True)
    log = txn._SegmentLog(undo)
    log.open()
    for i in range(50):
        log.put({"t": "new", "p": f"notes/secret-path-{i}.md"})
    log.close()
    txn.wipe(tmp_path)
    data = undo.read_bytes()
    assert b"secret-path" not in data and J.parse_header(data) is not None and not any(data[J.HEADER_SIZE :])
    assert not txn.pending(tmp_path)


def test_a_merged_note_always_cites_the_raw_copy_of_what_was_merged_into_it(bundle: Path) -> None:
    """What lets a purge find the notes a document was merged into: consolidate adds the raw copy to the note's sources."""
    w, _ = make(bundle)
    try:
        w.remember("topic: birds-1\nThe heron waits.", key="k:1")
        w.remember("topic: birds-1\nThe heron flies at dawn.", key="k:2")
        w.drain(60)
        [note] = w.store.load().all_notes()
        cited = set(raw_sources(note.frontmatter))
        assert cited == {f"/raw/{p.name}" for p in raws(bundle)} and len(cited) == 2
        report = w.purge("k:2")
        assert report is not None and report.refiled == ["remember::k:1"] and report.pending == ["journal"]
        assert complete(w) and "dawn" not in disk(bundle).decode("utf-8", "replace")  # the journal, once the filer sealed it
    finally:
        w.close()


def test_a_purge_leaves_the_log_lines_of_a_note_that_stays_with_the_same_title(bundle: Path) -> None:
    """Two notes with the same title in two folders (memories filed under one topic): purging one takes its log lines, link by title
    included, and leaves the other's, so `check` still finds a line that names it."""
    from llmw2.bundle.check import check
    from llmw2.bundle.origin import Origin

    w, _ = make(bundle)
    try:
        store = w.store
        made = {}
        for folder_name, ident in (("alpha", "gone"), ("beta", "kept")):
            folder, _ = store.create_folder(store.load(), folder_name, f"{folder_name.title()}.")
            raw = store.save_raw(f"The {ident} text.", title="Rem", resource=None, origin=Origin("local", "x", ident))
            note = store.write_note(folder, title="About rem-3", summary="A memory.", body=f"The {ident} text.", tags=[],
                                    source={"resource": raw, "title": "Rem"})
            store.append_log("Created", f"from {raw}", link=note.rel, link_title=note.title)
            made[ident] = note.rel
        report = w.purge(Origin("local", "x", "gone").key)
        assert report is not None and report.notes == [made["gone"]]
        log = (bundle / "log.md").read_text(encoding="utf-8")
        assert f"[About rem-3]({made['kept']})" in log and f"[About rem-3]({made['gone']})" not in log
        assert not [p for p in check(bundle) if "no log line names it" in p.message]
    finally:
        w.close()


# -- a purge cut, and the lease of another process -----------------------------------------------------------------------------


def test_a_tombstone_left_without_its_purge_is_finished_by_the_filer_from_the_hash(bundle: Path) -> None:
    w, _ = make(bundle)
    try:
        w.remember(TEXT, key=KEY, title=TITLE)
        w.drain(60)
        w._stop_filer()
        w._journal().journal.append_entry("", state={"forget": {"kh": F.key_hash(KEY)}})  # the purge died right after its tombstone
    finally:
        w.close()
    w2, _ = make(bundle)
    try:
        w2._start_filer()
        wait_for(lambda: not pending(w2))
        assert notes(bundle) == [] and raws(bundle) == [] and leftovers(bundle, SECRET, TITLE, KEY) == []
    finally:
        w2.close()


HOLDER = """
import sys, time
from pathlib import Path
from llmw2.bundle.filelock import FileLock
lock = FileLock(Path(sys.argv[1]) / ".llmw2/journal/filer.lock")
assert lock.try_acquire()
print("held", flush=True)
sys.stdin.read()
"""

FILER = """
import sys
from llmw2 import Wiki, WikiConfig
from llmw2 import filer as F
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import ContentLLM
F.IDLE_POLL = 0.01
w = Wiki(WikiConfig(bundle=sys.argv[1], mode="classic"), llm=ContentLLM(UsageTracker()))
w._start_filer()
print("filing", flush=True)
sys.stdin.read()
w.close()
"""


def lease_free(bundle: Path) -> bool:
    lock = FileLock(bundle / J.JOURNAL_DIR / "filer.lock")
    got = lock.try_acquire()
    if got:
        lock.release()
    return got


def child(code: str, bundle: Path) -> subprocess.Popen[str]:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT), os.environ.get("PYTHONPATH", "")])}
    args = [sys.executable, "-c", code, str(bundle)]
    p = subprocess.Popen(args, cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert p.stdout is not None and p.stdout.readline().strip() in ("held", "filing")
    return p


def test_a_purge_while_another_process_holds_the_lease_and_does_not_answer_is_pending_then_completed(
    bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(F, "FORGET_WAIT", 0.5)
    w, _ = make(bundle)
    w.remember(TEXT, key=KEY, title=TITLE)
    w.drain(60)
    w._stop_filer()
    p = child(HOLDER, bundle)
    try:
        report = w.purge(KEY)
        assert report is not None and report.pending == ["journal"] and notes(bundle) == []
        assert any("purges are not complete" in x for x in w.status()["warnings"])
    finally:
        p.communicate("", timeout=30)
        w.close()
    w2, _ = make(bundle)  # the lease is free again: the next filer finishes it
    try:
        w2._start_filer()
        wait_for(lambda: not pending(w2))
        assert leftovers(bundle, SECRET, TITLE, KEY) == []
    finally:
        w2.close()


def test_a_purge_while_the_filer_of_another_process_holds_the_lease_is_completed_by_that_filer(bundle: Path) -> None:
    w, _ = make(bundle)
    w.remember(TEXT, key=KEY, title=TITLE)
    w.drain(60)
    w._stop_filer()
    wait_for(lambda: lease_free(bundle))
    p = child(FILER, bundle)
    try:
        wait_for(lambda: not lease_free(bundle))
        report = w.purge(KEY)
        assert report is not None and report.pending == ["journal"]  # the filer of the other process seals it
        assert complete(w) and leftovers(bundle, SECRET, TITLE, KEY) == []
    finally:
        p.communicate("", timeout=60)
        w.close()


def test_a_purge_of_the_same_key_takes_up_a_tombstone_left_open(bundle: Path) -> None:
    w, _ = make(bundle)
    try:
        w.remember(TEXT, key=KEY, title=TITLE)
        w.drain(60)
        w._stop_filer()
        w._journal().journal.append_entry("", state={"forget": {"kh": F.key_hash(KEY)}})  # a purge cut right after its tombstone
        report = w.purge(KEY)
        assert report is not None and report.pending == ["journal"] and len(report.notes) == 1 and len(tombstones(bundle)) == 1
        assert complete(w)
        assert not pending(w) and leftovers(bundle, SECRET, TITLE, KEY) == []
    finally:
        w.close()


def test_a_reuse_cut_while_it_zeroed_a_segment_is_finished_by_the_purge_taken_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = small_hub(tmp_path)
    j = hub.journal
    entry(j, "a1", "alpha secret bytes", "k1")
    j.append_entry("", id="t1", state={"forget": {"kh": F.key_hash("k1")}})
    hub.refresh()

    def cut(path: Path) -> None:
        raise Cut("the power went while the segment was zeroed")

    real = J._zero_used
    monkeypatch.setattr(J, "_zero_used", cut)
    with pytest.raises(Cut):
        F.close_forget(hub, hub.entries["t1"])
    monkeypatch.setattr(J, "_zero_used", real)
    again = small_hub(tmp_path)
    again.refresh()
    assert F.close_forget(again, again.entries["t1"])
    assert not any(b"alpha secret" in p.read_bytes() for p in (tmp_path / J.JOURNAL_DIR).glob("*.wal"))


def test_a_purge_of_another_key_completes_a_tombstone_left_open_when_nobody_files(bundle: Path) -> None:
    w, _ = make(bundle)
    try:
        w.remember(TEXT, key=KEY, title=TITLE)
        w.remember("topic: birds-2\nThe owl hunts at night.", key="k:other")
        w.drain(60)
        w._stop_filer()  # a wiki with no filer: the command line, `ingest` only
        w._journal().journal.append_entry("", state={"forget": {"kh": F.key_hash(KEY)}})  # the purge of KEY was cut after its tombstone
        report = w.purge("k:other")
        assert report is not None and report.pending == ["journal"]
        assert complete(w) and not pending(w)  # the wiki's close, or the first filer, completes both
        assert leftovers(bundle, SECRET, TITLE, KEY) == [] and notes(bundle) == []
    finally:
        w.close()


def test_one_wait_in_all_with_a_reader_on_the_index_and_the_lease_held_elsewhere(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3

    from llmw2 import searchindex as si

    monkeypatch.setattr(F, "FORGET_WAIT", 5.0)
    w, _ = make(bundle)
    w.remember(TEXT, key=KEY, title=TITLE)
    w.drain(60)
    w.search("falcon")
    w._stop_filer()
    p = child(HOLDER, bundle)
    reader = sqlite3.connect(bundle / si.INDEX_FILE, isolation_level=None)
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM postings").fetchone()
        t0 = time.monotonic()
        report = w.purge(KEY)
        took = time.monotonic() - t0
        assert report is not None and report.pending == ["journal", "index"]
        assert took < 2 * F.FORGET_WAIT  # the index and `O` share one wait, they are not waited for one after the other
    finally:
        reader.execute("COMMIT")
        reader.close()
        p.communicate("", timeout=30)
        w.close()


def test_a_filer_that_finds_only_the_index_left_does_not_scan_or_wipe_again(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3

    from llmw2 import searchindex as si
    from llmw2 import wiki as W

    monkeypatch.setattr(F, "FORGET_WAIT", 0.3)
    monkeypatch.setattr(F, "RETRY_FIRST", 0.2)
    calls = {"wipe": 0, "keys": 0}
    real_wipe, real_keys = txn.wipe, W.Wiki._purge_keys
    monkeypatch.setattr(txn, "wipe", lambda root: (calls.__setitem__("wipe", calls["wipe"] + 1), real_wipe(root))[1])
    monkeypatch.setattr(W.Wiki, "_purge_keys", lambda self: (calls.__setitem__("keys", calls["keys"] + 1), real_keys(self))[1])
    w, _ = make(bundle)
    try:
        w.remember(TEXT, key=KEY, title=TITLE)
        w.drain(60)
        w.search("falcon")
        reader = sqlite3.connect(bundle / si.INDEX_FILE, isolation_level=None)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM postings").fetchone()
        w._journal().journal.append_entry("", state={"forget": {"kh": F.key_hash(KEY)}})  # taken up by the filer, the reader holds on
        filer = w._journal().filer
        assert filer is not None
        wait_for(lambda: max(filer.looks.values(), default=(0, 0.0))[0] >= 2, 15)
        assert calls["keys"] == 1 and calls["wipe"] == 1 and pending(w)
        [(tries, _)] = filer.looks.values()
        assert 2 <= tries <= 8  # the delay doubles: a few looks, not tight polling every 0.2 s
        reader.execute("COMMIT")
        reader.close()
        wait_for(lambda: not pending(w), 60)
        assert calls["keys"] == 1 and calls["wipe"] == 1
    finally:
        w.close()


def test_the_vector_of_the_note_purged_goes_at_the_purge_without_a_search_after(bundle: Path) -> None:
    import hashlib
    import sqlite3
    from contextlib import closing

    from llmw2 import Wiki, WikiConfig
    from llmw2.models.usage import UsageTracker
    from llmw2.search import VECTORS_FILE
    from tests.wiki.fakes import ContentLLM

    def embedder(texts: list[str]) -> list[list[float]]:
        return [[b / 255.0 for b in hashlib.sha256(t.encode()).digest()[:8]] for t in texts]

    w = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=ContentLLM(UsageTracker()), embedder=embedder)
    w.init()
    try:
        w.remember(TEXT, key=KEY, title=TITLE)
        w.remember("topic: birds-2\nThe owl hunts at night.", key="k:other")
        w.drain(60)
        w.search("falcon")
        path = bundle / VECTORS_FILE
        with closing(sqlite3.connect(path)) as db:
            before = {k for (k,) in db.execute("SELECT key FROM vectors")}
        report = w.purge(KEY)
        assert report is not None and report.pending == ["journal"]
        with closing(sqlite3.connect(path)) as db:
            after = {k for (k,) in db.execute("SELECT key FROM vectors")}
        assert len(before) == 2 and len(after) == 1 and after < before
        gone = (before - after).pop()
        journal = path.with_name(path.name + "-journal")
        data = path.read_bytes() + (journal.read_bytes() if journal.exists() else b"")
        assert gone.encode() not in data  # the key and its page are zeroed, the journal cut
    finally:
        w.close()


def test_neither_a_purge_nor_a_delete_seals_the_journal_in_the_call_and_the_close_does_it(
    bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process with no filer (a script, the command line): the purge and the delete answer with their tombstone durable and
    `pending: ["journal"]`, the text still in the journal and no seal made in the call; the wiki's close seals once, and nothing of either
    text is left."""
    seals: list[int] = []
    real = J.Journal.seal

    def seal(self: J.Journal) -> int:
        seals.append(1)
        return real(self)

    monkeypatch.setattr(J.Journal, "seal", seal)
    w, _ = make(bundle)
    try:
        w.remember(TEXT, key=KEY, title=TITLE)
        w.remember("topic: birds-2\nThe owl hunts at night by the barn.", key="k:owl", title="Owl")
        w.drain(60)
        w._stop_filer()
        owl = next(p for p in notes(bundle) if "owl" in p.read_text(encoding="utf-8"))
        report = w.purge(KEY)
        deleted = w.delete_note(owl.relative_to(bundle).as_posix())
        assert report is not None and report.pending == ["journal"] and deleted.pending == ["journal"]
        assert seals == [] and leftovers(bundle, SECRET) and len(pending(w)) == 2
    finally:
        w.close()
    assert len(seals) <= 2 and leftovers(bundle, SECRET, "owl hunts") == []


def test_an_ordinary_purge_says_its_files_are_done_and_nobody_scans_for_the_key(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from llmw2 import wiki as W

    scans = {"n": 0}
    real = W.Wiki._purge_keys

    def counted(self: Any) -> Any:
        scans["n"] += 1
        return real(self)

    monkeypatch.setattr(W.Wiki, "_purge_keys", counted)
    w, _ = make(bundle)
    try:
        w.remember(TEXT, key=KEY, title=TITLE)
        w.drain(60)
        report = w.purge(KEY)  # the filer of this process holds the lease: it writes `O`
        assert report is not None and report.pending == ["journal"] and complete(w) and scans["n"] == 0
        fresh = F.Hub(bundle)  # what another process reads: the mark is in the journal, carried with the tombstone
        fresh.refresh()
        assert next(t.forget for t in fresh.entries.values() if t.forget is not None).get("files") is True
        fresh.journal.close()
        w._stop_filer()
        w._journal().journal.append_entry("", state={"forget": {"kh": F.key_hash("k:gone")}})  # cut before its files: no mark
        w._finish_journal()  # what the wiki's close, or the next filer, does with the tombstones left open
        assert scans["n"] == 1 and not pending(w)  # only the purge that was cut is scanned for
    finally:
        w.close()


WRITER_OF_TOMBSTONE = """
import sys
from llmw2.bundle.journal import Journal
from llmw2 import filer as F
j = Journal(sys.argv[1], segment_size=1 << 20, shared_hint=sys.argv[3] == "hint")
print("ready", flush=True)
sys.stdin.readline()
j.append_entry("", state={"forget": {"kh": F.key_hash(sys.argv[2])}})
j.close()
print("written", flush=True)
"""


def test_a_tombstone_written_by_another_process_in_the_middle_of_a_reuse_stops_the_copy_of_what_it_forgot(tmp_path: Path) -> None:
    """One read of the journal for the whole lot, and again only when somebody else wrote: a tombstone that another process writes
    between two copies is seen before the next one."""
    hub = F.Hub(tmp_path)
    hub.journal.close()
    hub.journal = J.Journal(tmp_path, segment_size=1 << 20)  # the shared hint, as every process has it
    hub.journal.prepare()
    j = hub.journal
    for i in range(6):
        entry(j, f"e{i}", f"text number {i}", f"k{i}")
    j.seal()
    entry(j, "z0", "after", "kz")
    hub.refresh()
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT), os.environ.get("PYTHONPATH", "")])}
    p = subprocess.Popen([sys.executable, "-c", WRITER_OF_TOMBSTONE, str(tmp_path), "k4", "hint"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True, env=env)
    assert p.stdout is not None and p.stdout.readline().strip() == "ready"
    real, copies, reads = F.carry, [], {"n": 0}
    real_refresh = hub.refresh

    def counted() -> None:
        reads["n"] += 1
        real_refresh()

    def watched(h: F.Hub, e: F.Entry, **k: Any) -> J.Ref:
        copies.append(e.id)
        ref = real(h, e, **k)
        if e.id == "e2":  # the other process writes its tombstone now, between two copies
            assert p.stdin is not None and p.stdout is not None
            p.stdin.write("go\n")
            p.stdin.flush()
            assert p.stdout.readline().strip() == "written"
        return ref

    hub.refresh = counted  # type: ignore[method-assign]
    F.carry = watched
    try:
        assert F.reuse(hub, 1)
    finally:
        F.carry = real
        p.communicate(timeout=30)
    assert copies == ["e0", "e1", "e2", "e3", "e5"] and hub.entries["e4"].forgotten  # e4 forgotten meanwhile: not copied
    assert reads["n"] <= 4  # the lot's read, one after the other process wrote, the last: not one a copy
    data = b"".join(x.read_bytes() for x in (tmp_path / J.JOURNAL_DIR).glob("*.wal"))
    assert b"text number 4" not in data and b"text number 3" in data  # never copied forward, and the segment zeroed


def test_a_tombstone_that_a_writer_with_no_hint_writes_in_the_middle_of_a_reuse_is_completed_by_its_own_close(tmp_path: Path) -> None:
    """The hint is an accelerator: a writer that does not share it is not seen before the next copy, which lands after its tombstone.
    The read that this copy's place calls for finds it: the copy is named on the tombstone before the segment is zeroed, the rest of
    the lot is not copied blind, and the tombstone's own close leaves none of its bytes."""
    hub = F.Hub(tmp_path)
    hub.journal.close()
    hub.journal = J.Journal(tmp_path, segment_size=1 << 20)
    hub.journal.prepare()
    j = hub.journal
    for i in range(6):
        entry(j, f"e{i}", f"text number {i}", f"k{i}")
    j.seal()
    entry(j, "z0", "after", "kz")
    hub.refresh()
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT), os.environ.get("PYTHONPATH", "")])}
    p = subprocess.Popen([sys.executable, "-c", WRITER_OF_TOMBSTONE, str(tmp_path), "k3", "none"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True, env=env)
    assert p.stdout is not None and p.stdout.readline().strip() == "ready"
    real, copies = F.carry, []

    def watched(h: F.Hub, e: F.Entry, **k: Any) -> J.Ref:
        copies.append(e.id)
        ref = real(h, e, **k)
        if e.id == "e2":
            assert p.stdin is not None and p.stdout is not None
            p.stdin.write("go\n")
            p.stdin.flush()
            assert p.stdout.readline().strip() == "written"
        return ref

    F.carry = watched
    try:
        assert F.reuse(hub, 1)
    finally:
        F.carry = real
        p.communicate(timeout=30)
    hub.refresh()
    assert copies == ["e0", "e1", "e2", "e3", "e4", "e5"]  # e3 not seen: copied after the tombstone
    assert hub.entries["e3"].forgotten
    data = b"".join(x.read_bytes() for x in (tmp_path / J.JOURNAL_DIR).glob("*.wal"))
    assert b'"forgot":["e3"]' in data.replace(b" ", b"")  # named on the tombstone before the original was zeroed
    (tomb,) = hub.forgets()
    assert F.close_forget(hub, tomb)
    hub.refresh()
    assert {e.id for e in hub.entries.values() if not e.forgotten and e.forget is None} == {"e0", "e1", "e2", "e4", "e5", "z0"}
    data = b"".join(x.read_bytes() for x in (tmp_path / J.JOURNAL_DIR).glob("*.wal"))
    assert b"text number 3" not in data and b"text number 4" in data


def test_a_hub_that_comes_after_the_reuse_does_not_take_a_copy_let_through_for_an_open_entry(tmp_path: Path) -> None:
    """The copy let through after a tombstone, read by a hub that never saw the original (the segment was zeroed, the process that made
    the copy is gone): it is forgotten all the same, and the close of the tombstone made by that hub leaves none of its bytes."""
    hub = F.Hub(tmp_path)
    hub.journal.close()
    hub.journal = J.Journal(tmp_path, segment_size=1 << 20)
    hub.journal.prepare()
    j = hub.journal
    for i in range(6):
        entry(j, f"e{i}", f"text number {i}", f"k{i}")
    j.seal()
    entry(j, "z0", "after", "kz")
    hub.refresh()
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT), os.environ.get("PYTHONPATH", "")])}
    p = subprocess.Popen([sys.executable, "-c", WRITER_OF_TOMBSTONE, str(tmp_path), "k4", "none"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True, env=env)
    assert p.stdout is not None and p.stdout.readline().strip() == "ready"
    real, copies = F.carry, []

    def watched(h: F.Hub, e: F.Entry, **k: Any) -> J.Ref:
        if e.id == "e4":  # the other process writes its tombstone inside the copy, after the look and before the append
            assert p.stdin is not None and p.stdout is not None
            p.stdin.write("go\n")
            p.stdin.flush()
            assert p.stdout.readline().strip() == "written"
        copies.append(e.id)
        return real(h, e, **k)

    F.carry = watched
    try:
        assert F.reuse(hub, 1)
    finally:
        F.carry = real
        p.communicate(timeout=30)
    assert "e4" in copies
    hub.journal.close()  # the process that made the copy is gone
    fresh = F.Hub(tmp_path)
    fresh.journal.close()
    fresh.journal = J.Journal(tmp_path, segment_size=1 << 20)
    fresh.journal.prepare()
    fresh.refresh()
    assert "e4" not in fresh.entries or fresh.entries["e4"].forgotten
    (tomb,) = fresh.forgets()
    assert F.close_forget(fresh, tomb)
    fresh.refresh()
    assert not [e for e in fresh.entries.values() if e.key == "k4" and not e.forgotten]
    data = b"".join(x.read_bytes() for x in (tmp_path / J.JOURNAL_DIR).glob("*.wal"))
    assert b"text number 4" not in data and b"text number 3" in data
    fresh.journal.close()


def test_a_tombstone_carried_by_an_ordinary_reuse_does_not_forget_a_later_entry_of_its_key_for_a_new_reader(tmp_path: Path) -> None:
    """A tombstone whose purge did not complete is carried forward by an ordinary reuse, to the tail, after an entry of the same key
    remembered after the purge. A process that reads the journal from the start once the original is zeroed must keep that entry, as
    the process that read the original does."""
    hub = F.Hub(tmp_path)
    hub.journal.close()
    hub.journal = J.Journal(tmp_path, segment_size=1 << 20)
    hub.journal.prepare()
    j = hub.journal
    entry(j, "e0", "the old text", "k")
    j.append_entry("", state={"forget": {"kh": F.key_hash("k")}})  # the purge's tombstone, not completed (no `upto`)
    hub.refresh()
    assert hub.entries["e0"].forgotten
    number = hub.entries["e0"].seg
    j.seal()
    entry(j, "m0", "a new memory after the purge", "k")
    hub.refresh()
    assert not hub.entries["m0"].forgotten
    assert F.reuse(hub, number)  # the ordinary compaction: the tombstone is copied after m0, the original zeroed
    hub.refresh()
    assert not hub.entries["m0"].forgotten
    hub.journal.close()
    fresh = F.Hub(tmp_path)
    fresh.journal.close()
    fresh.journal = J.Journal(tmp_path, segment_size=1 << 20)
    fresh.journal.prepare()
    fresh.refresh()
    assert "e0" not in fresh.entries
    assert not fresh.entries["m0"].forgotten  # the same answer as the process that read the original
    (tomb,) = fresh.forgets()
    assert F.close_forget(fresh, tomb)
    fresh.refresh()
    assert not fresh.entries["m0"].forgotten and fresh.entries["m0"].text == "a new memory after the purge"
    data = b"".join(x.read_bytes() for x in (tmp_path / J.JOURNAL_DIR).glob("*.wal"))
    assert b"the old text" not in data and b"a new memory after the purge" in data
    fresh.journal.close()


def test_a_copy_let_through_is_named_by_the_next_process_when_the_one_that_made_it_died_before_naming_it(tmp_path: Path) -> None:
    """The process that let a copy through dies after its copies are durable and before the record that names them: the next one
    reads the journal (the copy of an entry already forgotten says it), names it before it zeroes the original, and a process that
    comes after reads it forgotten. Nothing of its text is left once the tombstone is complete."""

    def new_hub() -> F.Hub:
        h = F.Hub(tmp_path)
        h.journal.close()
        h.journal = J.Journal(tmp_path, segment_size=1 << 20)
        h.journal.prepare()
        return h

    hub = new_hub()
    j = hub.journal
    for i in range(6):
        entry(j, f"e{i}", f"text number {i}", f"k{i}")
    j.seal()
    entry(j, "z0", "after", "kz")
    hub.refresh()
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT), os.environ.get("PYTHONPATH", "")])}
    p = subprocess.Popen([sys.executable, "-c", WRITER_OF_TOMBSTONE, str(tmp_path), "k4", "none"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True, env=env)
    assert p.stdout is not None and p.stdout.readline().strip() == "ready"
    real_carry, real_append = F.carry, J.Journal.append

    def watched(h: F.Hub, e: F.Entry, **k: Any) -> J.Ref:
        if e.id == "e4":  # the tombstone lands inside the copy of e4: e4 is let through
            assert p.stdin is not None and p.stdout is not None
            p.stdin.write("go\n")
            p.stdin.flush()
            assert p.stdout.readline().strip() == "written"
        return real_carry(h, e, **k)

    def died(self: J.Journal, rtype: int, meta: dict[str, Any], *a: Any, **k: Any) -> J.Ref:
        if rtype == J.T_FILED and "forgot" in meta:
            raise Cut("the process died before the record that names the copy")
        return real_append(self, rtype, meta, *a, **k)

    F.carry, J.Journal.append = watched, died  # type: ignore[method-assign]
    try:
        with pytest.raises(Cut):
            F.reuse(hub, 1)
    finally:
        F.carry, J.Journal.append = real_carry, real_append  # type: ignore[method-assign]
        p.communicate(timeout=30)
    hub.journal.close()
    nxt = new_hub()  # the next process: it reads the original, the tombstone and the copy
    nxt.refresh()
    assert nxt.entries["e4"].forgotten and "e4" in nxt.let_through
    assert F.reuse(nxt, 1)  # nothing to copy any more, and the copy is named before the original goes
    assert not nxt.let_through
    nxt.journal.close()
    fresh = new_hub()  # a process that never read the original
    fresh.refresh()
    assert fresh.entries["e4"].forgotten
    (tomb,) = fresh.forgets()
    assert F.close_forget(fresh, tomb)
    fresh.refresh()
    data = b"".join(x.read_bytes() for x in (tmp_path / J.JOURNAL_DIR).glob("*.wal"))
    assert b"text number 4" not in data and b"text number 5" in data
    fresh.journal.close()


@pytest.mark.parametrize("filed", [True, False])
def test_a_second_purge_takes_what_was_remembered_after_the_first(bundle: Path, filed: bool) -> None:
    """The first purge is not complete in the journal yet: its tombstone spares what came after it, so the second writes its own."""
    w, _ = make(bundle)
    first = w.remember(TEXT, key=KEY)
    if filed:
        first.wait(30)
    w._stop_filer()
    assert w.purge(KEY) is not None
    between = w.remember("topic: birds-1\nthe amber heron leaves at noon.", key=KEY)
    report = w.purge(KEY)
    assert report is not None and report.entries == 1
    after = w.remember("topic: birds-1\nthe grey owl stays.", key=KEY)
    w._filer_stopped = False
    w._start_filer()
    w.drain(30)
    assert (between.state, after.state) == ("forgotten", "filed")
    assert w.purge("mail:never-seen") is None
    w.close()
    assert leftovers(bundle, SECRET, "amber heron") == []
    w, _ = make(bundle)
    assert w.purge(KEY) is not None and notes(bundle) == [] and raws(bundle) == []
    w.close()


@pytest.mark.parametrize("again", [TEXT, "topic: birds-1\nthe amber heron leaves at noon."], ids=["the same text", "a new text"])
@pytest.mark.parametrize("why", ["an error", "another purge in front"])
def test_a_memory_given_after_a_purge_waits_for_its_files(bundle: Path, monkeypatch: pytest.MonkeyPatch, again: str, why: str) -> None:
    """The purge did not get the wiki, and its files cannot go at once: what is remembered under the key meanwhile is filed after."""
    monkeypatch.setattr(F, "RETRY_FIRST", 0.5)
    w, _ = make(bundle)
    w.remember(TEXT, key=KEY)
    w.remember("topic: fish-1\na carp.", key="k:fish")
    w.drain(30)
    if why == "an error":
        real, left = w._purge_files, [PermissionError(13, "another program holds the file")]

        def failing(*a: Any, **k: Any) -> Any:
            if left and threading.current_thread() is w._journal().filer:
                raise left.pop()
            return real(*a, **k)

        monkeypatch.setattr(w, "_purge_files", failing)
    else:  # a reader holds the index: the purge of the other key waits its delay
        forget, busy = w._search.forget, [False] * 2
        monkeypatch.setattr(w._search, "forget", lambda *a: forget(*a) and (busy.pop() if busy else True))
        assert "index" in w.purge("k:fish").pending  # type: ignore[union-attr]
    monkeypatch.setattr(F, "FORGET_WAIT", 0.1)
    held, free = threading.Event(), threading.Event()

    def hold() -> None:
        with w.store.lock():
            held.set()
            free.wait(20)

    other = threading.Thread(target=hold)
    other.start()
    held.wait(20)
    report = w.purge(KEY)
    assert report is not None and "files" in report.pending
    receipt = w.remember(again, key=KEY)
    free.set()
    other.join(20)
    wait_for(lambda: receipt.state == "filed" and not w._journal().forgets())
    found = b"".join(p.read_bytes() for p in notes(bundle)).decode()
    assert again.split("\n")[1] in found and (again == TEXT or SECRET not in found)
    w.close()


def test_a_queue_that_waits_for_the_files_of_a_purge_says_so(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The file that cannot be deleted is named, in `status` and in every receipt that waits; the key and the title are not."""
    monkeypatch.setattr(F, "RETRY_LAST", 0.05)
    w, _ = make(bundle)
    w.remember(TEXT, key=KEY, title=TITLE)
    w.drain(30)
    real, closed = w._purge_files, threading.Event()

    def held_file(*a: Any, **k: Any) -> Any:
        if threading.current_thread() is w._journal().filer and not closed.is_set():
            raise PermissionError(13, "another program holds it", "/birds/one.md")
        return real(*a, **k)

    monkeypatch.setattr(w, "_purge_files", held_file)
    w._stop_filer()
    w._journal().journal.append_entry("", state={"forget": {"kh": F.key_hash(KEY)}})  # a purge cut before its files
    first, other = w.remember(TEXT, key=KEY, title=TITLE), w.remember("topic: fish-1\na carp.", key="k:fish")
    behind = w.remember(f"{TEXT} And more.", key=KEY, title=TITLE)
    assert first.held() is None
    w._filer_stopped = False
    w._start_filer()
    deadline = time.monotonic() + 30
    while first.held() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    said = first.held()
    assert said is not None and said.startswith(f"pending:{first.id}, remembered ")
    assert "waits for the files of a forget to be deleted: PermissionError" in said and "/birds/one.md" in said
    assert "1 more of its key wait behind it" in said and KEY not in said and TITLE not in said
    assert said in w.status()["warnings"] and behind.held() == said
    wait_for(lambda: other.state == "filed")  # it has nothing to do with that purge
    assert first.state == behind.state == "queued"
    for waiting in (w.drain, first.wait):  # with no timeout: an error, not an endless wait
        with pytest.raises(FilerError, match="another program holds it"):
            waiting()
    file, held = w._file_entry, []
    monkeypatch.setattr(w, "_file_entry", lambda *a: (held.append(first.held()), file(*a))[1])
    closed.set()
    wait_for(lambda: (first.state, behind.state) == ("filed", "filed"))
    assert held[0] is None and first.held() is None  # the failures were the purge's, not its own
    with w.store.lock():  # it waits for the wiki only
        later = w.remember("topic: fish-2\na trout.", key="k:trout")
        assert later.state != "filed" and later.held() is None
        assert not [x for x in w.status()["warnings"] if "pending:" in x]
    w.close()


def test_a_purge_that_cannot_delete_its_files_does_not_hold_the_next_ones(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 0.02)
    monkeypatch.setattr(F, "RETRY_LAST", 0.05)
    w, _ = make(bundle)
    w.remember(TEXT, key=KEY)
    w.remember("topic: fish-1\na carp.", key="k:fish")
    w.drain(30)
    w._stop_filer()
    real, closed = w._purge_files, threading.Event()

    def held_file(key: str, *a: Any, **k: Any) -> Any:
        if key.endswith(KEY) and not closed.is_set():
            raise PermissionError(13, "another program holds it", "/birds/one.md")
        return real(key, *a, **k)

    monkeypatch.setattr(w, "_purge_files", held_file)
    for key in (KEY, "k:fish"):
        w._journal().journal.append_entry("", state={"forget": {"kh": F.key_hash(key)}})
    first, other = w.remember("topic: birds-1\nan amber heron.", key=KEY), w.remember("topic: fish-2\na trout.", key="k:fish")
    w._filer_stopped = False
    w._start_filer()
    wait_for(lambda: other.state == "filed" and first.held() is not None)
    assert first.state == "queued" and "one.md" in str(first.held()) and leftovers(bundle, "carp") == []
    closed.set()
    w.drain(30)
    assert first.state == "filed" and leftovers(bundle, SECRET) == [] and w.check() == []
    w.close()


def test_a_memory_waits_for_every_purge_of_its_key(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two purges of one key with files to delete: the first deletes them and stays open (the index is held), the second has still its own
    scan to make, so the memory goes on waiting."""
    w, _ = make(bundle)
    w.remember(TEXT, key=KEY)
    w.drain(30)
    w._stop_filer()
    for _ in range(2):
        w._journal().journal.append_entry("", state={"forget": {"kh": F.key_hash(KEY)}})
    receipt = w.remember("topic: birds-1\nthe amber heron leaves at noon.", key=KEY)
    forget, held = w._search.forget, [True] * 3
    monkeypatch.setattr(w._search, "forget", lambda *a: forget(*a) and not (held and held.pop()))
    w._filer_stopped = False
    w._start_filer()
    w.drain(30)
    wait_for(lambda: not pending(w))
    assert receipt.state == "filed" and any(b"amber heron" in p.read_bytes() for p in notes(bundle))
    w.close()


@pytest.mark.parametrize("step", ["_purged", "ingest_many"])
def test_a_file_held_while_a_purge_files_the_others_is_in_its_report(bundle: Path, monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    w, _ = make(bundle)
    w.remember(TEXT, key=KEY)
    w.remember("topic: birds-1\nthe amber heron.", key="k:heron")
    w.drain(30)
    w._stop_filer()

    def held(*a: Any, **k: Any) -> Any:
        raise PermissionError(13, "another program holds it")

    with monkeypatch.context() as patch:
        patch.setattr(w, step, held)
        report = w.purge(KEY)
    assert report is not None and report.notes and "files" not in report.pending and "another program holds it" in str(report.stopped)
    w.close()


def test_the_others_are_filed_also_when_the_journal_does_not_take_that_the_files_are_gone(
    bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, _ = make(bundle)
    w.remember(TEXT, key=KEY)
    w.remember("topic: birds-1\nthe amber heron.", key="k:heron")
    w.drain(30)
    w._stop_filer()
    journal, held = w._journal().journal, [True]
    real = journal.append

    def append(rtype: Any, body: Any, *a: Any, **k: Any) -> Any:
        if body.get("files") and held and held.pop():
            raise PermissionError(13, "another program holds it")
        return real(rtype, body, *a, **k)

    monkeypatch.setattr(journal, "append", append)
    report = w.purge(KEY)
    assert report is not None and report.notes and report.filed and "files" not in report.pending and not held
    w.close()
    assert any(b"amber heron" in p.read_bytes() for p in notes(bundle)) and leftovers(bundle, SECRET) == []


def test_a_purge_that_cannot_look_for_its_copies_again_leaves_its_files_pending(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w, _ = make(bundle)
    w._stop_filer()
    w.remember(TEXT, key=KEY)
    real, lock, blocked = w._purge, w.store.lock, [False]

    def purge(*a: Any) -> Any:
        found = real(*a)
        blocked[0] = True
        return found

    def locked(*a: Any, **k: Any) -> Any:
        if blocked[0]:
            blocked[0] = False
            raise txn.RestoreBlocked("an interrupted write cannot be undone")
        return lock(*a, **k)

    with monkeypatch.context() as patch:
        patch.setattr(w, "_purge", purge)
        patch.setattr(w.store, "lock", locked)
        report = w.purge(KEY)
    assert report is not None and "files" in report.pending and report.held == "an interrupted write cannot be undone"
    w.close()
    assert leftovers(bundle, SECRET) == []


def test_a_drain_tries_a_purge_in_front_of_the_queue_again_at_once(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 60.0)
    w, _ = make(bundle)
    w.remember(TEXT, key=KEY)
    w.drain(30)
    real, free = w.store.purge_notes, threading.Event()

    def held(*a: Any, **k: Any) -> Any:
        if not free.is_set():
            raise PermissionError(13, "another program holds it", "/birds/one.md")
        return real(*a, **k)

    monkeypatch.setattr(w.store, "purge_notes", held)
    assert "files" in w.purge(KEY).pending  # type: ignore[union-attr]
    receipt = w.remember("topic: birds-2\nthe amber heron.", key=KEY)

    def waits() -> bool:  # the filer's tries are over, and the next one is a minute away: the kick of the first drain gives it one more
        filer = w._journal().filer
        return filer is not None and not filer.kicked.is_set() and any(n and at > time.monotonic() for n, at in filer.looks.values())

    wait_for(waits)
    free.set()
    w.drain(30)
    assert receipt.state == "filed"
    w.close()


def cut_move(bundle: Path) -> Path:
    """What stops every write: an undo log that this version cannot undo."""
    undo = bundle / txn.UNDO_FILE
    undo.write_bytes(txn._encode({"t": "swap", "p": "red"}))
    return undo


@pytest.mark.parametrize("state", ["queued", "filed", "set aside"])
def test_a_purge_is_kept_while_an_interrupted_write_cannot_be_undone(bundle: Path, state: str) -> None:
    """It is not an error: the memory is forgotten at once, the report says what waits and why, and the rest is done once it can."""
    w, _ = make(bundle)
    receipt, key = w.remember(TEXT, key=KEY), KEY
    if state == "filed":
        w.drain(30)
    w._stop_filer()
    if state == "set aside":
        w._journal().journal.append(J.T_ABANDON, {"id": receipt.id, "error": "x"})
        w._journal().refresh()
        key = "pending:" + receipt.id
    undo = cut_move(bundle)

    report = w.purge(key)

    assert report is not None and report.held is not None and "newer version" in report.held
    assert report.pending[:2] == (["undo", "journal"] if state == "set aside" else ["files", "undo"])
    assert receipt.state == "forgotten" and not (state != "filed" and w.search("purple falcon"))
    undo.write_bytes(b"")
    w._filer_stopped = False
    w._start_filer()
    wait_for(lambda: not pending(w))
    w.close()
    assert leftovers(bundle, SECRET) == []


def test_a_purge_of_a_note_that_a_program_holds_is_kept_and_says_which(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w, _ = make(bundle)
    receipt = w.remember(TEXT, key=KEY)
    w.drain(30)
    real, holds = w.store.purge_notes, [True] * 2

    def held(*a: Any, **k: Any) -> Any:
        if holds and holds.pop():
            raise PermissionError(13, "another program holds it", "/birds/one.md")
        return real(*a, **k)

    monkeypatch.setattr(w.store, "purge_notes", held)
    report = w.purge(KEY)
    assert report is not None and "files" in report.pending and "/birds/one.md" in str(report.held)
    assert receipt.state == "forgotten"
    wait_for(lambda: not pending(w))  # the filer tries again
    assert notes(bundle) == [] and raws(bundle) == []
    w.close()


def test_a_copy_that_comes_while_a_purge_ends_leaves_its_files_pending(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w, _ = make(bundle)
    w._stop_filer()
    w.remember(TEXT, key=KEY)
    real = w._purge

    def purge(*a: Any) -> Any:
        found = real(*a)
        w.ingest(TEXT, origin=Origin("remember", "", KEY))  # another session files it, just after the look for its copies
        return found

    with monkeypatch.context() as patch:
        patch.setattr(w, "_purge", purge)
        report = w.purge(KEY)
    assert report is not None and "files" in report.pending and report.held is None
    w.close()
    assert notes(bundle) == [] and leftovers(bundle, SECRET) == []


@pytest.mark.parametrize("again", ["the same", "a new version"])
def test_a_document_given_again_while_its_purge_has_files_to_delete_is_not_lost_with_them(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, again: str
) -> None:
    """Filed, or found unchanged, before the files are gone, it would go with them, and nobody would say so: it is refused until then."""
    w, _ = make(bundle)
    origin = Origin("src", "acct", "1")
    w.ingest(TEXT, origin=origin)
    w._stop_filer()
    with monkeypatch.context() as patch:

        def held(*a: Any, **k: Any) -> Any:
            raise PermissionError(13, "another program holds it", "/birds/one.md")

        patch.setattr(w.store, "purge_notes", held)
        assert "files" in w.purge(origin.key).pending  # type: ignore[union-attr]
    text = TEXT if again == "the same" else "topic: birds-1\nthe amber heron."
    with pytest.raises(NoteChanged, match="a purge of this document"):
        w.ingest(text, origin=origin)
    batch = w.ingest_many([Item("a.md", text=text, origin=origin), Item("b.md", text="topic: fish-1\na carp.")])
    assert [type(r) for _, r in batch.results] == [NoteChanged, IngestResult] and batch.stopped is None
    w._filer_stopped = False
    w._start_filer()
    wait_for(lambda: not pending(w))
    assert w.origin(origin.key) is None
    w.ingest(text, origin=origin)
    assert w.origin(origin.key) is not None
    w.close()


def test_check_names_the_documents_a_purge_done_by_the_filer_left_in_no_note(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w, llm = make(bundle)
    w.remember(TEXT, key=KEY)
    w.remember("topic: birds-1\nthe amber heron.", key="k:heron")
    w.drain(30)
    w._stop_filer()
    w._journal().journal.append_entry("", state={"forget": {"kh": F.key_hash(KEY)}})  # a purge cut before its files

    def down(*a: Any, **k: Any) -> Any:
        raise ModelError("the model is down")

    with monkeypatch.context() as patch:
        patch.setattr(llm, "chat", down)
        w._filer_stopped = False
        w._start_filer()
        wait_for(lambda: not pending(w))
    assert notes(bundle) == []
    assert ["no note cites this raw copy" in str(p) for p in w.check()] == [True]
    w.rebuild(w.raw_items())
    assert any(b"amber heron" in p.read_bytes() for p in notes(bundle))
    assert w.check() == []
    w.close()


def test_an_ingest_looks_at_the_journal_once_and_then_only_for_what_it_writes(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Who forgets nothing pays nothing for it: no journal is made, and a folder with nothing new costs one look."""
    w, _ = make(bundle)
    looks, look = [0], F.Hub.look

    def counted(hub: F.Hub) -> None:
        looks[0] += 1
        look(hub)

    monkeypatch.setattr(F.Hub, "look", counted)
    items = [Item(f"{i}.md", text=f"topic: birds-{i}\nbird number {i}.", origin=Origin("src", "acct", str(i))) for i in range(5)]
    for expected in (1 + len(items), 1):  # filed, then all unchanged
        looks[0] = 0
        assert len(w.ingest_many(items).results) == len(items) and looks[0] == expected
    assert not list((bundle / ".llmw2" / "journal").glob("*.wal")) and w._journal().filer is None

    def newer(hub: F.Hub) -> None:
        raise J.JournalVersionError("newer")

    monkeypatch.setattr(F.Hub, "refresh", newer)  # an ingest does not need it
    assert w.ingest("topic: fish-1\na carp.").note
    w.close()


def test_the_purges_not_complete_are_read_while_another_thread_remembers(bundle: Path) -> None:
    w, _ = make(bundle)
    w._stop_filer()
    for i in range(3):
        w.remember(f"topic: birds-1\nfact {i}.", key=f"k:{i}")
    hub, others = w._journal(), []

    class Slow(OrderedDict[str, Any]):
        def values(self) -> Any:
            for value in super().values():
                if not others:
                    others.append(threading.Thread(target=w.remember, args=("topic: fish-1\na carp.",)))
                    others[0].start()
                    others[0].join(1)  # it gets in, if nothing keeps it out
                yield value

    hub.entries = Slow(hub.entries)
    assert not hub.deletes(KEY)  # not "mutated during iteration"
    others[0].join(30)
    hub.refresh()
    assert len(hub.entries) == 4  # it did
    w.close()


def purge_held(w: Any, key: str) -> None:
    """A purge whose files another program holds: they are to be deleted still."""
    w._stop_filer()

    def held(*a: Any, **k: Any) -> Any:
        raise PermissionError(13, "another program holds it", "note.md")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(w.store, "purge_notes", held)
        assert "files" in w.purge(key).pending


def reopened(w: Any, bundle: Path) -> Any:
    """The wiki closed and opened again, which completes its purges."""
    w.close()
    w, _ = make(bundle)
    assert not pending(w)
    return w


def test_a_file_renamed_while_its_purge_has_files_to_delete_does_not_take_its_text_away_from_it(bundle: Path, tmp_path: Path) -> None:
    (docs := tmp_path / "docs").mkdir()
    (docs / "secret.md").write_text(TEXT, encoding="utf-8")
    (docs / "other.md").write_text("topic: fish-1\na carp.", encoding="utf-8")
    source = LocalFolderSource(docs)
    w, _ = make(bundle)
    sync(w, source)
    purge_held(w, f"local:{docs.resolve()}:secret.md")
    (docs / "secret.md").rename(docs / "moved.md")
    (docs / "third.md").write_text("topic: birds-2\na wren.", encoding="utf-8")
    old = w.origin(f"local:{docs.resolve()}:secret.md").raw
    report = sync(w, source)  # a file as any other, as after a purge done at once
    assert (report.created + report.merged, report.unchanged, report.errors, report.stopped) == (2, 0, [], None)
    w = reopened(w, bundle)
    assert not (bundle / old.lstrip("/")).exists() and w.origin(f"local:{docs.resolve()}:secret.md") is None
    assert w.origin(f"local:{docs.resolve()}:moved.md") and len(raws(bundle)) == 3 and w.check() == []
    w.close()


@pytest.mark.parametrize("remembered", [False, True])
def test_a_copy_whose_purge_has_files_to_delete_is_not_given_an_origin(bundle: Path, remembered: bool) -> None:
    w, _ = make(bundle)
    w.ingest(TEXT)
    [old] = [OKFDocument.read(p).frontmatter["generated"]["at"] for p in raws(bundle)]
    purge_held(w, F.sha_key(TEXT))
    if remembered:
        w.remember(TEXT, key="k:falcon")
    else:
        assert w.ingest(TEXT, origin=Origin("src", "acct", "1")).action != "unchanged"  # said again on purpose: a copy of its own
    w = reopened(w, bundle)
    w.drain(30)
    [left] = [OKFDocument.read(p).frontmatter["generated"]["at"] for p in raws(bundle)]
    assert left != old and w.check() == []  # not by its name, which may be taken again within the second
    w.close()


def test_a_sheet_with_a_hash_sign_in_its_name_goes_with_its_spreadsheet(bundle: Path) -> None:
    w, _ = make(bundle)
    book, origin = xlsx({"Q#1": [["topic: sheet-1", SECRET]]}), Origin("src", "acct", "a#b.xlsx")
    w.ingest_file(book, "a#b.xlsx", origin=origin)
    purge_held(w, origin.key)
    with pytest.raises(NoteChanged, match="purge"):
        w.ingest_file(book, "a#b.xlsx", origin=origin)
    w = reopened(w, bundle)
    assert leftovers(bundle, SECRET) == []
    w.close()


def test_a_sync_does_not_take_for_filed_a_file_whose_purge_has_files_to_delete(bundle: Path, tmp_path: Path) -> None:
    (docs := tmp_path / "docs").mkdir()
    (docs / "a.md").write_text(TEXT, encoding="utf-8")
    source = LocalFolderSource(docs)
    w, _ = make(bundle)
    [change] = source.changes(None).changes
    w.ingest_file((docs / "a.md").read_bytes(), "a.md", origin=change.origin)  # no cursor is kept
    purge_held(w, change.origin.key)
    report = sync(w, source)
    assert (report.skipped, [key for key, _ in report.errors]) == (0, [change.origin.key]) and report.stopped
    w = reopened(w, bundle)
    assert sync(w, source).created == 1 and w.origin(change.origin.key)
    w.close()


def test_a_file_does_not_take_the_name_of_one_whose_purge_has_files_to_delete(bundle: Path, tmp_path: Path) -> None:
    (docs := tmp_path / "docs").mkdir()
    (docs / "other.md").write_text("topic: fish-1\na carp.", encoding="utf-8")
    source, key = LocalFolderSource(docs), f"local:{docs.resolve()}:secret.md"
    w, _ = make(bundle)
    sync(w, source)
    w._stop_filer()
    w._journal().journal.append_entry("", state={"forget": {"kh": F.key_hash(key)}})  # a purge cut as soon as its files were gone
    (docs / "other.md").rename(docs / "secret.md")
    sync(w, source)
    w = reopened(w, bundle)
    sync(w, source)
    assert w.origin(key) and any("a carp" in p.read_text("utf-8") for p in notes(bundle)) and w.check() == []
    w.close()
