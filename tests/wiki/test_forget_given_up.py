# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`forget` with the id of a memory given up (or `delete_note` of its `pending:<id>`, or `purge("pending:<id>")`) takes out that one
alone: the notes of its key stay, and no byte of it is left. By the key, or of a memory still queued, every version goes, as before."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

from llmw2 import FilerError, Wiki, cli
from llmw2 import filer as F
from llmw2.bundle import journal as J
from llmw2.errors import ReplyInvalid
from llmw2.memory import Memory
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import ContentLLM
from tests.wiki.test_memory_journal import Held, one
from tests.wiki.test_purge_journal import complete, leftovers
from tests.wiki.test_remember import make
from tests.wiki.test_remember_receipts import AT
from tests.wiki.test_search_background import _env
from tests.wiki.test_search_pending import ROOT, paths

OLD = "topic: boat-1\nThe boat is at berth 17 of the marina."
NEW = "topic: boat-1\nThe boat moved to quay 31 of the marina."
LATER = "topic: boat-1\nThe boat moved to dock 40 of the marina."
WORDS = "quay 31"


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(F, "RETRY_FIRST", 0.05)
    monkeypatch.setattr(F, "IDLE_POLL", 0.01)


@pytest.fixture
def aside(bundle: Path) -> str:
    """A wiki with OLD in a note and NEW, of the same key, given up after three replies cut short: the id of NEW."""
    w, _ = make(bundle, ContentLLM(UsageTracker(), fail_on={WORDS: ReplyInvalid("reply cut")}))
    w.remember(OLD, key="boat").wait(30)
    receipt = w.remember(NEW, key="boat")
    while receipt.state != "failed":
        with pytest.raises(FilerError):
            receipt.wait(30)
    w.close()
    return receipt.id


def opened(bundle: Path) -> Wiki:
    w, _ = make(bundle)
    w.cfg.mcp = True
    return w


def gone_from_disk(w: Wiki, *words: str) -> bool:
    """The words are in no file of the wiki's folder, once what the forget leaves to the filer (or to the close) is done."""
    return complete(w) and leftovers(w.cfg.bundle, *words) == []


def texts(w: Wiki) -> dict[str, bytes]:
    return {n.rel: n.path.read_bytes() for n in w.store.load().all_notes()}


def forget(w: Wiki, tool: str, ident: str) -> Any:
    """The memory taken out as an agent does: by its id, or by the path `status` gave."""
    named = {"forget": {"id": ident}, "delete_note": {"path": f"pending:{ident}"}}[tool]
    return one(Memory(lambda: w), tool, {**named, "confirm": True})


@pytest.mark.parametrize("tool", ["forget", "delete_note"])
def test_one_given_up_goes_alone_and_the_note_of_its_key_stays(bundle: Path, aside: str, tool: str) -> None:
    w = opened(bundle)
    before = texts(w)
    assert len(before) == 1 and paths(w, "boat marina") == list(before)

    report = forget(w, tool, aside).structured_content

    assert (report["entries"], report["notes"], report["sources"], report["pending"]) == (1, [], [], ["journal"])
    assert texts(w) == before and paths(w, "boat marina") == list(before)
    assert w.status()["failed"] == 0 and w.receipt(aside).state == "forgotten"  # type: ignore[union-attr]
    assert gone_from_disk(w, WORDS) and w.check() == []

    assert forget(w, tool, aside).is_error  # a client that asks twice does not take the note out either
    assert texts(w) == before
    w.close()


def test_with_a_later_text_in_its_note_it_goes_alone(bundle: Path, aside: str) -> None:
    w = opened(bundle)
    w.remember(LATER, key="boat").wait(30)
    w.drain(30)
    before = texts(w)
    assert f"pending:{aside}" in next(x for x in w.status()["warnings"] if "given up" in x)
    assert w.read_note(f"pending:{aside}").body == NEW  # what the id names, not the later text

    forget(w, "forget", aside)

    assert texts(w) == before and any(b"dock 40" in x for x in before.values())
    assert w.status()["failed"] == 0 and gone_from_disk(w, WORDS)
    w.close()


def test_by_its_key_every_version_goes_with_the_note(bundle: Path, aside: str) -> None:
    w = opened(bundle)
    report = one(Memory(lambda: w), "forget", {"key": "boat", "confirm": True}).structured_content
    assert (report["entries"], len(report["notes"])) == (2, 1)
    assert texts(w) == {} and w.status()["failed"] == 0
    assert gone_from_disk(w, WORDS, "berth 17")
    w.close()


def test_one_still_queued_goes_with_its_key_as_before(bundle: Path) -> None:
    w = opened(bundle)
    w.remember(OLD, key="boat").wait(30)
    w.drain(30)
    w._stop_filer()
    queued = w.remember(NEW, key="boat")
    report = forget(w, "forget", queued.id).structured_content
    assert (report["entries"], len(report["notes"])) == (2, 1) and texts(w) == {}
    w.close()


def test_given_again_and_filed_it_goes_alone_and_asked_twice_takes_no_note(bundle: Path, aside: str) -> None:
    w = opened(bundle)
    w.remember(NEW, key="boat").wait(30)
    w.drain(30)
    before = texts(w)
    assert any(WORDS.encode() in x for x in before.values())
    assert not forget(w, "forget", aside).is_error and w.status()["failed"] == 0
    refused = forget(w, "forget", aside)
    assert refused.is_error and "forgotten already" in refused.content[0].text
    assert texts(w) == before
    w.close()


def test_the_purge_command_takes_it_out_alone(
    bundle: Path, aside: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "make_wiki", lambda **_: make(bundle)[0])
    before = texts(make(bundle)[0])
    said = ["--bundle", str(bundle), "purge", f"pending:{aside}"]
    assert cli.main(said) == 2 and "delete 0 note(s)" in capsys.readouterr().err  # a dry run: nothing goes
    assert leftovers(bundle, WORDS) == [WORDS]

    assert cli.main([*said, "--yes"]) == 0

    assert leftovers(bundle, WORDS) == [] and texts(make(bundle)[0]) == before


FORGETS = r"""
import sys
from pathlib import Path
from llmw2 import Wiki, WikiConfig
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import ContentLLM
w = Wiki(WikiConfig(bundle=Path(sys.argv[1]), mode="classic"), llm=ContentLLM(UsageTracker()))
print(w.purge("pending:" + sys.argv[2]).pending, flush=True)
w.close()
"""


def test_another_process_forgets_it_while_this_one_files(bundle: Path, aside: str) -> None:
    w = opened(bundle)
    before = texts(w)
    w.remember("topic: rope-1\nThe rope is new.").wait(30)  # the filer of this process holds the lease
    assert w.status()["failed"] == 1

    args = [sys.executable, "-c", FORGETS, str(bundle), aside]
    done = subprocess.run(args, cwd=ROOT, env=_env(), capture_output=True, text=True, timeout=60)

    assert done.returncode == 0, done.stderr
    assert gone_from_disk(w, WORDS)
    assert w.status()["failed"] == 0 and w._set_aside() is None
    assert set(before) <= set(texts(w))
    w.close()
    again = opened(bundle)  # the journal read from its start
    assert again.status()["failed"] == 0 and again.receipt(aside) is None
    assert set(before) <= set(texts(again))
    again.close()


def test_a_copy_alone_after_the_tombstone_is_forgotten_by_a_process_that_starts(tmp_path: Path) -> None:
    """The same copy, and the segment of the original was zeroed: the tombstone is read first, of an entry not seen yet."""
    late, j = F.Hub(tmp_path), J.Journal(tmp_path)
    j.prepare()
    j.append_entry(NEW, key="boat", hash="i", at=AT, id="new")
    j.append(J.T_ABANDON, {"id": "new", "error": "reply cut"})
    late.refresh()
    first = late.entries["new"].seg
    j.seal()
    j.append_entry("", state={"forget": {"files": True, "ids": ["new"]}})
    late.journal.sync(F.carry(late, late.entries["new"]))
    assert j.recycle(first)
    fresh = F.Hub(tmp_path)
    fresh.refresh()
    assert fresh.entries["new"].seg > first and fresh.entries["new"].forgotten and fresh.failed_count() == 0
    for journal in (j, late.journal, fresh.journal):
        journal.close()


def test_a_copy_carried_forward_meanwhile_is_forgotten_by_whoever_reads_the_journal(tmp_path: Path) -> None:
    """Another process carries the entry forward (a reuse of its segment) without having seen the tombstone: the copy stands after it."""
    late, hub = F.Hub(tmp_path), F.Hub(tmp_path)
    j = hub.journal
    j.prepare()
    j.append_entry(OLD, key="boat", hash="h", at=AT, id="old")
    j.append(J.T_FILED, {"id": "old", "note": "boat.md"})
    j.append(J.T_DONE, {"id": "old"})
    j.append_entry(NEW, key="boat", hash="i", at=AT, id="new")
    j.append(J.T_ABANDON, {"id": "new", "error": "reply cut"})
    late.refresh()
    tomb = j.append_entry("", state={"forget": {"files": True, "ids": ["new"]}}).id
    late.journal.sync(F.carry(late, late.entries["new"]))
    hub.refresh()
    late.refresh()
    fresh = F.Hub(tmp_path)
    fresh.refresh()
    for reader in (hub, late, fresh):
        assert reader.entries["new"].forgotten and reader.failed_count() == 0 and reader.backlog_bytes() == (0, 0)
        assert not reader.let_through and reader.searchable(0) == []
        assert not reader.entries["old"].forgotten and reader.latest() == {("boat", False): "old"}

    assert F.close_forget(fresh, fresh.entries[tomb])

    assert leftovers(tmp_path, WORDS) == []
    last = F.Hub(tmp_path)
    last.refresh()
    assert "new" not in last.entries and last.failed_count() == 0 and not last.forgets()
    for reader in (hub, late, fresh, last):
        reader.journal.close()


def test_forgotten_and_reused_between_the_two_reads_it_takes_no_note(bundle: Path, aside: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Asked twice: the second finds the entry, and another process reuses its segment before the entry is read again."""
    w = opened(bundle)
    w._stop_filer()
    before = texts(w)
    assert w.purge(f"pending:{aside}") is not None
    hub, reads = w._journal(), []
    refresh = hub.refresh

    def reused_before_the_second_read() -> None:
        reads.append(1)
        if len(reads) == 2:
            other = F.Hub(bundle)
            other.refresh()
            assert F.close_forget(other, other.forgets()[0])
            other.journal.close()
        refresh()

    monkeypatch.setattr(hub, "refresh", reused_before_the_second_read)
    assert forget(w, "forget", aside).is_error
    assert len(reads) >= 2
    assert texts(w) == before
    w.close()


def test_a_forget_repeated_by_id_leaves_the_new_memory_of_its_key(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The journal still holds the entry forgotten: its id is no way to what the key was given after it."""
    monkeypatch.setattr(F, "close_forget", lambda *_, **__: False)
    w = opened(bundle)
    first = w.remember(OLD, key="boat")
    first.wait(30)
    w.drain(30)
    assert not forget(w, "forget", first.id).is_error and texts(w) == {}
    w.remember(NEW, key="boat").wait(30)
    w.drain(30)
    before = texts(w)
    assert len(before) == 1
    for tool in ("forget", "delete_note"):
        refused = forget(w, tool, first.id)
        assert refused.is_error and "forgotten already" in refused.content[0].text
    assert texts(w) == before
    w.close()


def test_a_forget_cut_before_its_files_goes_on_when_it_is_repeated_by_id(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = opened(bundle)
    first = w.remember(OLD, key="boat")
    first.wait(30)
    w.drain(30)
    w._stop_filer()
    monkeypatch.setattr(F, "FORGET_WAIT", 0.2)
    other = Held(make(bundle)[0])
    report = w.purge("boat")
    other.release()
    assert report is not None and "files" in report.pending and len(texts(w)) == 1
    monkeypatch.setattr(F, "FORGET_WAIT", 30.0)
    assert not forget(w, "forget", first.id).is_error and texts(w) == {}
    w.close()
