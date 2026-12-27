# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Journal corrections before `remember` writes into it: a segment with a bad header is kept aside, never deleted; `recycle` zeroes
outside the append lock; the incremental read."""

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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from llmw2.bundle import journal as J
from llmw2.bundle.check import check
from llmw2.bundle.journal import Journal
from tests.wiki.test_journal import SMALL, grep, new, seg_path

# -- a segment with no valid header --------------------------------------------------------------------------------------------


def _spare_with_header(tmp_path: Path, payload: bytes | None) -> tuple[Journal, Path]:
    """A journal whose spare segment (number 2) has a header that is not valid: the next `prepare` has to make another one."""
    j = new(tmp_path)
    j.append_entry("the first entry")
    j.prepare()
    if j._preparer is not None:  # the background spare thread is done before we rewrite the spare segment
        j._preparer.join(timeout=60)
    spare = seg_path(tmp_path, 2)
    data = bytearray(spare.read_bytes())
    data[20] ^= 0xFF  # the header CRC no longer holds
    if payload is not None:
        data[4096 : 4096 + len(payload)] = payload
    spare.write_bytes(bytes(data))
    assert J.parse_header(bytes(data[:64])) is None
    return j, spare


def test_a_segment_with_a_bad_header_and_bytes_in_it_is_kept_aside_and_check_says_so(tmp_path: Path) -> None:
    payload = b"AN-ENTRY-THAT-WAS-ACKED-9917"
    j, spare = _spare_with_header(tmp_path, payload)
    j.prepare()
    kept = [p for p in (tmp_path / ".llmw2" / "journal").iterdir() if p.suffix not in (".wal", ".lock") and p.name.startswith(spare.stem)]
    assert len(kept) == 1 and payload in kept[0].read_bytes()  # not deleted: the name is no longer a segment's
    assert not spare.exists() or J.parse_header(spare.read_bytes()[:64]) is not None  # the name is free for a good segment
    assert any("quarantine" in p.text for p in new(tmp_path, writable=False).check())
    assert any("quarantine" in p.message for p in check(tmp_path))
    j.append_entry("and it goes on")
    assert [e.text for e in j.read().entries()] == [b"the first entry", b"and it goes on"]


def test_a_segment_of_zeros_that_never_got_its_header_is_not_worth_keeping(tmp_path: Path) -> None:
    j, spare = _spare_with_header(tmp_path, None)
    spare.write_bytes(bytes(SMALL))  # a creation that was cut before the header: nothing in it
    j.prepare()
    leftovers = [p for p in (tmp_path / ".llmw2" / "journal").iterdir() if p.suffix not in (".wal", ".lock") and p.stem.isdigit()]
    assert leftovers == [] and j.check() == []


# -- recycle does not stop the acks ----------------------------------------------------------------------------------------------


def _filled(tmp_path: Path) -> tuple[Journal, J.Ref]:
    j = new(tmp_path)
    secret = j.append_entry("DEAD-COPY-TEXT " + "x" * 2000)
    for i in range(40):
        j.append_entry(f"filler {i} " + "f" * 3000)
    assert secret.seg == 1
    if j._preparer is not None:  # the background spare thread is done before tests monkeypatch journal helpers
        j._preparer.join(timeout=60)
    return j, secret


def test_recycle_zeroes_while_other_writers_can_ack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    j, _ = _filled(tmp_path)
    other = new(tmp_path)
    acked: list[bool] = []
    real = J._pwrite

    def pwrite(fd: int, data: bytes, off: int) -> None:
        if off >= J.HEADER_SIZE and not any(data) and not acked:  # the first write of zeros over the old bytes
            t = threading.Thread(target=lambda: (other.append_entry("acked meanwhile"), acked.append(True)), daemon=True)
            t.start()
            t.join(10)
        real(fd, data, off)

    monkeypatch.setattr(J, "_pwrite", pwrite)
    assert j.recycle(1)
    assert acked == [True]  # the append lock was free while the bytes were zeroed
    monkeypatch.undo()
    assert grep(tmp_path, b"DEAD-COPY-TEXT") == 0 and j.check() == []


def test_a_writer_still_attached_to_the_segment_does_not_write_into_it_while_it_is_recycled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer that has not seen the seal of the old segment is attached to it. Once the zeros have taken the seal away its tail
    looks free: its ack must go to the segment in use, not into bytes that are about to get a new header."""
    w = new(tmp_path)
    w.append_entry("w0")  # attached to segment 1 and behind what comes next
    j = new(tmp_path)
    for i in range(40):
        j.append_entry(f"filler {i} " + "f" * 3000)  # fills segment 1, seals it, goes on in the next
    assert j.rotations >= 1
    if j._preparer is not None:  # the background spare thread is done before we monkeypatch _zero_used
        j._preparer.join(timeout=60)
    real, acked = J._zero_used, []

    def zero(path: Path) -> None:
        real(path)
        acked.append(w.append_entry("ACKED-DURING-RECYCLE"))  # the writer acks after the zeros and before the header is final

    monkeypatch.setattr(J, "_zero_used", zero)
    assert j.recycle(1)
    monkeypatch.undo()
    assert acked and acked[0].seg != 1
    got = [e.text.decode() for e in new(tmp_path).read().entries()]
    assert "ACKED-DURING-RECYCLE" in got and got[0] == got[0] and len(got) == len(set(got))
    assert j.check() == []


# -- the incremental read ----------------------------------------------------------------------------------------------------


def test_read_from_gives_what_came_after_a_position(tmp_path: Path) -> None:
    j = new(tmp_path)
    for i in range(3):
        j.append_entry(f"e{i}")
    first, pos = j.read_from()
    assert [r.text for r in first] == [b"e0", b"e1", b"e2"] and pos[0] == 1
    assert j.read_from(pos) == ([], pos)
    j.append_entry("e3")
    other = new(tmp_path)  # another process writes too
    other.append_entry("e4")
    more, pos2 = j.read_from(pos)
    assert [r.text for r in more] == [b"e3", b"e4"] and pos2[1] > pos[1]
    assert j.read_from(pos2) == ([], pos2)


def test_read_from_follows_the_journal_across_segments_and_a_segment_used_again(tmp_path: Path) -> None:
    j = new(tmp_path)
    j.append_entry("a")
    _, pos = j.read_from()
    for i in range(60):
        j.append_entry(f"e{i} " + "x" * 3000)
    assert j.rotations >= 1
    got, pos = j.read_from(pos)
    assert [r.text.decode()[:3] for r in got if r.type == J.T_ENTRY][:2] == ["e0 ", "e1 "] and len(got) >= 60
    whole = [(r.seg, r.off) for r in j.read().records]
    assert [(r.seg, r.off) for r in j.read_from()[0]] == whole
    assert j.recycle(1)  # the segment the first position was in is gone
    j.append_entry("after")
    tail, _ = j.read_from(pos)
    assert [r.text for r in tail] == [b"after"]
    assert [r.text for r in j.read_from((1, J.HEADER_SIZE))[0] if r.type == J.T_ENTRY][-1] == b"after"


def test_read_from_reads_only_what_is_new(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    j = new(tmp_path)
    for i in range(200):
        j.append_entry(f"e{i} " + "x" * 200)
    if j._preparer is not None:
        j._preparer.join(timeout=10)
    _, pos = j.read_from()
    j.append_entry("one more")
    tid = threading.get_ident()
    read: list[int] = []
    real = J._pread

    def counted(fd: int, n: int, off: int) -> bytes:
        if threading.get_ident() == tid:
            read.append(n)
        return real(fd, n, off)

    monkeypatch.setattr(J, "_pread", counted)
    got, pos = j.read_from(pos)
    assert [r.text for r in got] == [b"one more"] and sum(read) < 16 << 10  # a few bytes, not the 40 KB behind
    monkeypatch.setattr(Journal, "read", lambda self: pytest.fail("a full read"))
    assert j.read_from(pos)[0] == []


def test_prepare_with_recycling_segment_never_deadlocks_with_rotate_or_big_segment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`prepare()` finishes `FLAG_RECYCLING` under `prepare.lock` without acquiring `append.lock`, keeping a single
    global lock order (`admit.lock` -> `append.lock` -> `prepare.lock`) so concurrent `prepare()` and `_big_segment()`
    never AB-BA deadlock."""
    j = new(tmp_path)
    try:
        j.prepare()
        j.append_entry("seed entry")
        seg2 = seg_path(tmp_path, 2)
        h2 = J.parse_header(J._pread_path(seg2, J.HEADER_SIZE))
        assert h2 is not None
        J._set_header(seg2, J.Header(h2.version, h2.number, h2.salt ^ 1, j.node_id(), J.FLAG_RECYCLING))

        t1_in_zero = threading.Event()
        t2_in_big = threading.Event()
        real_zero = J._zero_used
        real_big = Journal._big_segment

        def hooked_zero(path: Path) -> None:
            if path == seg2:
                t1_in_zero.set()
                t2_in_big.wait(timeout=3.0)
            real_zero(path)

        def hooked_big(self: Journal, need: int) -> None:
            t2_in_big.set()
            real_big(self, need)

        monkeypatch.setattr(J, "_zero_used", hooked_zero)
        monkeypatch.setattr(Journal, "_big_segment", hooked_big)

        errors: list[BaseException] = []

        def preparer() -> None:
            try:
                j1 = new(tmp_path)
                try:
                    j1.prepare()
                finally:
                    j1.close()
            except BaseException as exc:
                errors.append(exc)

        def writer() -> None:
            try:
                assert t1_in_zero.wait(timeout=5.0), "preparer never entered _zero_used"
                j2 = new(tmp_path)
                try:
                    j2.append_entry("big " + "z" * (SMALL + 4096))
                finally:
                    j2.close()
            except BaseException as exc:
                errors.append(exc)

        t1 = threading.Thread(target=preparer, daemon=True)
        t2 = threading.Thread(target=writer, daemon=True)
        t1.start()
        t2.start()
        t1.join(timeout=8.0)
        t2.join(timeout=8.0)
        t1_in_zero.set()
        t2_in_big.set()
        assert not t1.is_alive() and not t2.is_alive(), "AB-BA deadlock between prepare() and _big_segment()"
        assert not errors, f"concurrent journal operations failed: {errors!r}"
        assert [p for p in j.check() if p.severity == "error"] == []
        h2_after = J.parse_header(J._pread_path(seg2, J.HEADER_SIZE))
        assert h2_after is None or not (h2_after.flags & J.FLAG_RECYCLING)
    finally:
        j.close()


def test_finish_recycling_is_serialized_under_prepare_lock_and_never_zeroes_claimed_segment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent `finish_recycling()` calls and `prepare()`/`append()` claiming the recycled slot must be serialized
    under `prepare.lock` so a stale recycler can never zero a segment after another writer claimed and appended to it."""
    w = new(tmp_path)
    try:
        for i in range(45):
            w.append_entry(f"seed{i} " + "x" * 3000)
        w.prepare()
        if w._preparer is not None:  # the background spare thread is done before we interleave finish_recycling()
            w._preparer.join(timeout=60)
        seg1 = seg_path(tmp_path, 1)
        h1 = J.parse_header(J._pread_path(seg1, J.HEADER_SIZE))
        assert h1 is not None
        J._set_header(seg1, J.Header(h1.version, h1.number, h1.salt ^ 1, w.node_id(), J.FLAG_RECYCLING))

        b_in_zero = threading.Event()
        zero_count = 0
        real_zero = J._zero_used

        def hooked_zero(path: Path) -> None:
            nonlocal zero_count
            if path == seg1:
                zero_count += 1
                b_in_zero.set()
                time.sleep(0.15)  # hold prepare.lock while A and C contend on prepare.lock
            real_zero(path)

        monkeypatch.setattr(J, "_zero_used", hooked_zero)

        acked: list[str] = []
        a_done: list[int] = []
        errors: list[BaseException] = []

        def run_b() -> None:
            try:
                jb = new(tmp_path)
                try:
                    jb.finish_recycling()
                finally:
                    jb.close()
            except BaseException as exc:
                errors.append(exc)

        def run_a_and_c() -> None:
            try:
                assert b_in_zero.wait(timeout=5.0)
                ja, jc = new(tmp_path), new(tmp_path)
                try:
                    a_done.append(ja.finish_recycling())
                    jc.prepare()
                    for n in range(200):
                        text = f"C{n} " + "x" * 3000
                        jc.append_entry(text)
                        acked.append(text)
                        hh = J.parse_header(J._pread_path(seg1, J.HEADER_SIZE))
                        if hh is not None and hh.number > 0 and any(J._pread_path(seg1, 8192)[4096 : 4096 + 64]):
                            break
                    for k in range(3):
                        text = f"Cinterest{k} " + "x" * 3000
                        jc.append_entry(text)
                        acked.append(text)
                finally:
                    ja.close()
                    jc.close()
            except BaseException as exc:
                errors.append(exc)

        tb = threading.Thread(target=run_b, daemon=True)
        tac = threading.Thread(target=run_a_and_c, daemon=True)
        tb.start()
        tac.start()
        tb.join(timeout=15.0)
        tac.join(timeout=15.0)
        assert not tb.is_alive() and not tac.is_alive()
        assert not errors, f"concurrent recycling race failed: {errors!r}"
        assert zero_count == 1  # only B zeroed seg1; A waited on prepare.lock and saw it already freed
        assert a_done == [0]

        fresh = new(tmp_path, writable=False)
        try:
            got = {e.text.decode() for e in fresh.read().entries()}
            lost = [t for t in acked if t not in got]
            assert lost == [], f"lost {len(lost)} acked records"
            assert [p for p in fresh.check() if p.severity == "error"] == []
        finally:
            fresh.close()
    finally:
        w.close()


def test_recycle_phase2_never_zeroes_segment_already_freed_and_claimed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between `recycle()` Phase 1 (marking `FLAG_RECYCLING` under `append.lock`) and Phase 2 (zeroing under
    `prepare.lock`), if another process calls `finish_recycling()`, claims the slot, and appends acked records,
    Phase 2 re-reads the header under `prepare.lock`, sees the salt changed, skips `_zero_used`, and returns True."""
    w = new(tmp_path)
    try:
        for i in range(45):
            w.append_entry(f"seed{i} " + "x" * 3000)
        w.prepare()
        if w._preparer is not None:  # the background spare thread is done before we interleave finish_recycling()
            w._preparer.join(timeout=60)
        seg1 = seg_path(tmp_path, 1)

        acked: list[str] = []
        interleaved = False
        after_interleave = False
        zeroed_by_r = False
        real_zero = J._zero_used

        # Hook R._flock so right before R acquires prepare.lock in Phase 2, A frees seg1 and C claims & writes to it.
        r = new(tmp_path)
        a = new(tmp_path)
        c = new(tmp_path)
        try:
            real_r_flock = r._flock

            def hooked_r_flock(name: str) -> J.FileLock:
                nonlocal interleaved, after_interleave
                if name == "prepare.lock" and not interleaved:
                    interleaved = True
                    assert a.finish_recycling() == 1
                    c.prepare()
                    for n in range(200):
                        text = f"C{n} " + "x" * 3000
                        c.append_entry(text)
                        acked.append(text)
                        hh = J.parse_header(J._pread_path(seg1, J.HEADER_SIZE))
                        if hh is not None and hh.number > 0 and any(J._pread_path(seg1, 8192)[4096 : 4096 + 64]):
                            break
                    for k in range(3):
                        text = f"Ctail{k} " + "x" * 3000
                        c.append_entry(text)
                        acked.append(text)
                    after_interleave = True
                return real_r_flock(name)

            def hooked_zero(path: Path) -> None:
                nonlocal zeroed_by_r
                if path == seg1 and after_interleave:
                    zeroed_by_r = True
                real_zero(path)

            monkeypatch.setattr(r, "_flock", hooked_r_flock)
            monkeypatch.setattr(J, "_zero_used", hooked_zero)
            assert r.recycle(1) is True
            assert interleaved and after_interleave
            assert not zeroed_by_r
        finally:
            r.close()
            a.close()
            c.close()

        fresh = new(tmp_path, writable=False)
        try:
            got = {e.text.decode() for e in fresh.read().entries()}
            lost = [t for t in acked if t not in got]
            assert lost == [], f"lost {len(lost)} acked records"
            assert [p for p in fresh.check() if p.severity == "error"] == []
        finally:
            fresh.close()
    finally:
        w.close()


# -- check, while a segment is being reused and after a process died at it ------------------------------------------------------


def _reuse_problems(root: Path) -> list[tuple[str, str]]:
    return [(p.severity, p.message) for p in check(root) if "reused" in p.message]


@pytest.mark.parametrize("held", ["before the zeros", "while it writes them"])
def test_check_says_nothing_of_a_segment_that_is_being_reused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: str) -> None:
    j, _ = _filled(tmp_path)
    inside, go = threading.Event(), threading.Event()
    name = "_set_header" if held == "before the zeros" else "_zero_used"
    real = getattr(J, name)

    def paused(*args: object) -> None:
        if name == "_set_header":
            real(*args)  # the flag is on the disk, `prepare.lock` is not taken yet
        if not inside.is_set():
            inside.set()
            go.wait(30)
        if name == "_zero_used":
            real(*args)

    monkeypatch.setattr(J, name, paused)
    done: list[bool] = []
    t = threading.Thread(target=lambda: done.append(j.recycle(1)), daemon=True)
    t.start()
    try:
        assert inside.wait(30)
        assert _reuse_problems(tmp_path) == []
    finally:
        go.set()
        t.join(30)
    assert done == [True] and _reuse_problems(tmp_path) == []


def test_check_reports_a_reuse_that_a_process_died_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    j, _ = _filled(tmp_path)
    j.close()
    die = (
        "import os, sys; from pathlib import Path; from llmw2.bundle import journal as J; from tests.wiki.test_journal import new; "
        "J._zero_used = lambda path: os._exit(7); new(Path(sys.argv[1])).recycle(1)"
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    assert subprocess.run([sys.executable, "-c", die, str(tmp_path)], env=env, timeout=120).returncode == 7

    [(severity, message)] = _reuse_problems(tmp_path)
    assert severity == "error" and "when a process died" in message

    def no_lock(self: J.FileLock, timeout: float | None = None) -> bool:
        raise PermissionError("no locks here")

    with monkeypatch.context() as m:
        m.setattr(J.FileLock, "acquire", no_lock)
        [(severity, message)] = _reuse_problems(tmp_path)
    assert severity == "warning" and "interrupted" in message

    new(tmp_path).finish_recycling()
    assert _reuse_problems(tmp_path) == []


def test_checks_at_once_all_report_a_reuse_that_a_process_died_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    j, _ = _filled(tmp_path)

    def die(path: Path) -> None:
        raise OSError("cut before the zeros")  # the lock is let go, the flag stays: as after a death

    with monkeypatch.context() as m, pytest.raises(OSError):
        m.setattr(J, "_zero_used", die)
        j.recycle(1)
    with ThreadPoolExecutor(4) as pool:  # each takes the lock the others try
        found = list(pool.map(lambda _: _reuse_problems(tmp_path), range(400)))
    assert [p for p in found if [severity for severity, _ in p] != ["error"]] == []
