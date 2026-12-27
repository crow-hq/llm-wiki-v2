# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What the library does on each system, tried on every system by giving the code the system's answers: the boot id and clock of Windows
and of Linux, a system with no `pread`, the memory a system says is free, and the flush of a file on macOS."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import ctypes
import os
import sys
import time
import types
from pathlib import Path
from typing import Any

import pytest

from llmw2.bundle import journal as J
from llmw2.bundle import store, txn


@pytest.fixture
def fresh_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    """The boot id is read once a process: these tests make it be read again, and the next test read it again too."""
    monkeypatch.setattr(J, "_BOOT_ID", [])


def fake_registry(monkeypatch: pytest.MonkeyPatch, boot_id: int | None) -> None:
    """A `winreg` that holds the boot counter of Windows (or none: the key cannot be opened)."""
    winreg = types.ModuleType("winreg")
    winreg.HKEY_LOCAL_MACHINE = object()  # type: ignore[attr-defined]

    @contextlib.contextmanager
    def open_key(root: object, path: str) -> Any:
        if boot_id is None:
            raise OSError("no such key")
        yield path

    winreg.OpenKey = open_key  # type: ignore[attr-defined]
    winreg.QueryValueEx = lambda key, name: (boot_id, 4)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "winreg", winreg)


def test_a_windows_machine_is_known_by_its_boot_counter(monkeypatch: pytest.MonkeyPatch, fresh_boot: None) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    fake_registry(monkeypatch, 4711)

    assert J._boot_id() == "win:4711"


def test_a_machine_whose_registry_does_not_say_has_no_boot_id_and_no_boot_clock(monkeypatch: pytest.MonkeyPatch, fresh_boot: None) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    fake_registry(monkeypatch, None)

    assert J._boot_id() is None and J.boot_clock() is None


def test_a_linux_machine_is_known_by_the_boot_id_the_kernel_gives(monkeypatch: pytest.MonkeyPatch, fresh_boot: None) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(Path, "read_text", lambda self, encoding=None, errors=None: "0a1b2c3d-boot\n")

    assert J._boot_id() == "linux:0a1b2c3d-boot"


def test_a_system_that_is_neither_has_no_boot_id(monkeypatch: pytest.MonkeyPatch, fresh_boot: None) -> None:
    monkeypatch.setattr(sys, "platform", "freebsd14")

    assert J._boot_id() is None


def test_the_boot_id_is_read_once_a_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(J, "_BOOT_ID", ["win:1"])
    monkeypatch.setattr(sys, "platform", "freebsd14")

    assert J._boot_id() == "win:1"


def test_the_boot_clock_of_windows_is_its_tick_count_in_seconds(monkeypatch: pytest.MonkeyPatch, fresh_boot: None) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    fake_registry(monkeypatch, 9)
    kernel32 = types.SimpleNamespace(GetTickCount64=lambda: 12_500)
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(kernel32=kernel32), raising=False)

    assert J.boot_clock() == ("win:9", 12.5)


def test_the_boot_clock_of_linux_counts_the_time_the_machine_slept(monkeypatch: pytest.MonkeyPatch, fresh_boot: None) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(Path, "read_text", lambda self, encoding=None, errors=None: "abc\n")
    monkeypatch.setattr(time, "CLOCK_BOOTTIME", 7, raising=False)
    monkeypatch.setattr(time, "clock_gettime", lambda clock: 99.0 if clock == 7 else -1.0, raising=False)

    assert J.boot_clock() == ("linux:abc", 99.0)


def test_a_boot_clock_that_cannot_be_read_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(J, "_BOOT_ID", ["linux:abc"])
    monkeypatch.setattr(sys, "platform", "linux")

    def refuse(clock: int) -> float:
        raise OSError("no such clock")

    monkeypatch.setattr(time, "CLOCK_BOOTTIME", 7, raising=False)
    monkeypatch.setattr(time, "clock_gettime", refuse, raising=False)

    assert J.boot_clock() is None


def test_a_system_with_no_pread_and_no_pwrite_reads_and_writes_at_an_offset_all_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "segment"
    path.write_bytes(b"0123456789")
    monkeypatch.delattr(os, "pread", raising=False)
    monkeypatch.delattr(os, "pwrite", raising=False)
    fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
    try:
        J._pwrite(fd, b"ABC", 4)
        assert J._pread(fd, 5, 3) == b"3ABC7"
    finally:
        os.close(fd)

    assert path.read_bytes() == b"0123ABC789"


def test_a_system_with_pread_and_pwrite_does_the_same(tmp_path: Path) -> None:
    path = tmp_path / "segment"
    path.write_bytes(b"0123456789")
    fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
    try:
        J._pwrite(fd, b"ABC", 4)
        assert J._pread(fd, 5, 3) == b"3ABC7"
    finally:
        os.close(fd)


def test_a_part_of_a_file_that_cannot_be_opened_reads_as_empty(tmp_path: Path) -> None:
    assert J._pread_path(tmp_path / "missing", 8) == b""


def test_a_folder_is_not_flushed_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    flushed: list[int] = []
    monkeypatch.setattr(os, "fsync", lambda fd: flushed.append(fd))
    monkeypatch.setattr(sys, "platform", "win32")

    J._fsync_dir(tmp_path)

    assert flushed == []


@pytest.mark.skipif(sys.platform == "win32", reason="a folder is opened to be flushed where the system allows it")
def test_a_folder_is_flushed_where_the_system_allows_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    flushed: list[int] = []
    monkeypatch.setattr(os, "fsync", lambda fd: flushed.append(fd))

    J._fsync_dir(tmp_path)

    assert len(flushed) == 1


def test_the_memory_a_unix_system_says_is_free_is_its_pages_times_their_size(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "sysconf", lambda name: {"SC_AVPHYS_PAGES": 1000, "SC_PAGE_SIZE": 4096}[name], raising=False)

    assert store.free_memory() == 4_096_000


def test_a_system_that_does_not_say_how_much_memory_is_free_gives_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")

    def unknown(name: str) -> int:
        raise ValueError(name)

    monkeypatch.setattr(os, "sysconf", unknown, raising=False)

    assert store.free_memory() is None


@pytest.mark.parametrize(("ok", "expected"), [(1, 0), (0, None)])
def test_the_memory_windows_says_is_free_is_read_from_its_status_and_a_refusal_gives_none(
    monkeypatch: pytest.MonkeyPatch, ok: int, expected: int | None
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    kernel32 = types.SimpleNamespace(GlobalMemoryStatusEx=lambda status: ok)
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(kernel32=kernel32), raising=False)

    assert store.free_memory() == expected


def test_on_macos_a_file_is_flushed_to_the_drive_with_a_full_fsync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[int, int]] = []
    fcntl = types.ModuleType("fcntl")
    fcntl.F_FULLFSYNC = 51  # type: ignore[attr-defined]
    fcntl.fcntl = lambda fd, op: calls.append((fd, op))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fcntl", fcntl)
    monkeypatch.setattr(sys, "platform", "darwin")
    plain: list[int] = []
    monkeypatch.setattr(os, "fsync", lambda fd: plain.append(fd))

    txn._fsync_fd(5, full=True)
    txn._fsync_fd(6)

    assert calls == [(5, 51)] and plain == [6]  # a full flush replaces the plain one; without `full`, the plain one


def test_on_macos_a_file_system_that_does_not_know_the_full_fsync_gets_the_plain_one(monkeypatch: pytest.MonkeyPatch) -> None:
    fcntl = types.ModuleType("fcntl")
    fcntl.F_FULLFSYNC = 51  # type: ignore[attr-defined]

    def refuse(fd: int, op: int) -> None:
        raise OSError("not supported")

    fcntl.fcntl = refuse  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fcntl", fcntl)
    monkeypatch.setattr(sys, "platform", "darwin")
    plain: list[int] = []
    monkeypatch.setattr(os, "fsync", lambda fd: plain.append(fd))

    txn._fsync_fd(5, full=True)

    assert plain == [5]


def test_a_folder_that_is_asked_to_be_read_as_a_file_is_not_a_file(tmp_path: Path) -> None:
    assert txn._read(tmp_path) is None and txn._read(tmp_path / "missing") is None and txn._read(tmp_path / "x" / "y") is None


def test_a_file_that_is_refused_to_be_read_is_an_error_but_a_folder_that_says_so_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(self: Path) -> bytes:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_bytes", denied)
    (tmp_path / "locked").write_bytes(b"x")

    assert txn._read(tmp_path) is None  # Windows says "permission denied" for a folder
    with pytest.raises(PermissionError):
        txn._read(tmp_path / "locked")


def test_a_path_that_is_gone_or_a_folder_on_windows_is_not_flushed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    flushed: list[int] = []
    monkeypatch.setattr(os, "fsync", lambda fd: flushed.append(fd))

    txn._fsync_path(tmp_path / "gone")  # skipped
    monkeypatch.setattr(sys, "platform", "win32")
    txn._fsync_path(tmp_path, directory=True)  # no way to flush a folder from Python there

    assert flushed == []


def test_a_file_is_flushed_through_a_handle_open_for_writing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    flushed: list[int] = []
    monkeypatch.setattr(os, "fsync", lambda fd: flushed.append(fd))
    file = tmp_path / "f"
    file.write_bytes(b"x")

    txn._fsync_path(file)

    assert len(flushed) == 1


def test_a_file_the_system_will_not_open_for_writing_is_flushed_through_a_read_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "f"
    file.write_bytes(b"x")
    real_open = os.open
    modes: list[int] = []

    def open_(path: Any, flags: int, *args: Any) -> int:
        modes.append(flags & (os.O_RDONLY | os.O_RDWR))
        if flags & os.O_RDWR:
            raise PermissionError("read-only")
        return real_open(path, flags, *args)

    flushed: list[int] = []
    with monkeypatch.context() as patch:  # undone before pytest removes the folder: on Linux that opens it too
        patch.setattr(os, "open", open_)
        patch.setattr(os, "fsync", lambda fd: flushed.append(fd))
        txn._fsync_path(file)

    assert modes == [os.O_RDWR, os.O_RDONLY] and len(flushed) == 1


def test_a_folder_the_system_refuses_to_open_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(path: Any, flags: int, *args: Any) -> int:
        raise PermissionError("no")

    with monkeypatch.context() as patch:  # undone before pytest removes the folder
        patch.setattr(os, "open", denied)
        txn._fsync_path(tmp_path, directory=True)  # nothing raised


def test_a_flush_a_folder_refuses_is_ignored_and_one_a_file_refuses_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(fd: int) -> None:
        raise OSError("io error")

    monkeypatch.setattr(os, "fsync", refuse)
    file = tmp_path / "f"
    file.write_bytes(b"x")

    if sys.platform != "win32":
        txn._fsync_path(tmp_path, directory=True)
    with pytest.raises(OSError, match="io error"):
        txn._fsync_path(file)


def test_a_replace_that_is_refused_for_a_moment_is_tried_again_and_one_refused_for_good_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "t.txt"
    target.write_bytes(b"old")
    real_replace = os.replace
    refused = {"left": 2}

    def replace(src: Any, dst: Any) -> None:
        if refused["left"]:
            refused["left"] -= 1
            raise PermissionError("held by another program")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(time, "sleep", lambda s: None)

    txn._write_plain(target, b"new")

    assert target.read_bytes() == b"new" and not list(tmp_path.glob(".*.tmp"))

    def never(src: Any, dst: Any) -> None:
        raise PermissionError("held for good")

    monkeypatch.setattr(os, "replace", never)
    with pytest.raises(PermissionError, match="held for good"):
        txn._write_plain(target, b"newer")
    assert target.read_bytes() == b"new" and not list(tmp_path.glob(".*.tmp"))


def test_a_file_another_program_holds_is_deleted_when_it_lets_go(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "held.txt"
    file.write_bytes(b"x")
    real_unlink = Path.unlink
    refused = {"left": 2}

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if refused["left"]:
            refused["left"] -= 1
            raise PermissionError("held")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(time, "sleep", lambda s: None)

    txn.unlink(file)

    assert not file.exists()


def test_a_file_another_program_holds_for_good_is_an_error_to_delete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "held.txt"
    file.write_bytes(b"x")

    def unlink(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("held")

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(time, "sleep", lambda s: None)

    with pytest.raises(PermissionError, match="held"):
        txn.unlink(file)
