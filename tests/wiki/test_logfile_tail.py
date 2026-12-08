# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`log.md` read from its end and remembered between appends (`LogTail`): the last heading, the newest lines, and a file that someone
else changed, replaced or deleted being read again; and the queue of proposed areas that is read as none when its file is damaged."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import logging
from pathlib import Path

import pytest

from llmw2.bundle import logfile
from llmw2.bundle.proposals import PROPOSALS_FILE, Proposal, read_proposals, write_proposals

LOG = (
    "# Wiki log (oldest first)\n\n## 2026-01-01\n\n* **Created**: [One](a/one.md) - first\n\n"
    "## 2026-01-02\n\n* **Moved**: two\n* **Created**: three\n"
)


@pytest.fixture
def log(tmp_path: Path) -> Path:
    path = tmp_path / "log.md"
    path.write_text(LOG, encoding="utf-8")
    return path


def test_the_last_heading_is_found_from_the_end(log: Path) -> None:
    assert logfile.last_heading(log, log.stat().st_size) == "## 2026-01-02"


def test_the_last_heading_is_found_when_it_is_the_first_line_of_the_file(tmp_path: Path) -> None:
    path = tmp_path / "log.md"
    path.write_text("## 2026-03-04\r\n* line\r\n", encoding="utf-8", newline="")

    assert logfile.last_heading(path, path.stat().st_size) == "## 2026-03-04"


def test_a_log_with_no_heading_has_none(tmp_path: Path) -> None:
    path = tmp_path / "log.md"
    path.write_text("# Wiki log (oldest first)\n\nnothing yet\n", encoding="utf-8")

    assert logfile.last_heading(path, path.stat().st_size) == ""


def test_the_last_heading_is_found_across_blocks_of_a_long_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logfile, "BLOCK", 64)
    path = tmp_path / "log.md"
    path.write_text("# T\n\n## 2026-02-01\n\n" + "* **Created**: a line that fills a good part of a block\n" * 8, encoding="utf-8")

    assert logfile.last_heading(path, path.stat().st_size) == "## 2026-02-01"


def test_the_newest_lines_come_first_and_only_as_many_as_asked(log: Path) -> None:
    assert logfile.newest_lines(log, 2) == ["* **Created**: three", "* **Moved**: two"]
    assert len(logfile.newest_lines(log, 10)) == 3


def test_the_newest_lines_are_read_a_block_at_a_time(log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logfile, "BLOCK", 16)

    assert logfile.newest_lines(log, 3) == ["* **Created**: three", "* **Moved**: two", "* **Created**: [One](a/one.md) - first"]


def test_a_tail_that_is_as_remembered_says_so_and_one_that_is_not_is_read_again(log: Path) -> None:
    tail = logfile.LogTail()

    assert tail.sync(log) is False and tail.heading == "## 2026-01-02" and tail.size == log.stat().st_size
    assert tail.sync(log) is True
    with log.open("a", encoding="utf-8") as f:
        f.write("* **Created**: by someone else\n")
    assert tail.sync(log) is False and tail.size == log.stat().st_size


def test_a_tail_of_a_file_that_is_gone_forgets_it(log: Path) -> None:
    tail = logfile.LogTail()
    tail.sync(log)
    log.unlink()

    assert tail.sync(log) is False and tail.size == -1 and tail.heading == "" and tail.splits is None


def test_an_append_the_store_made_moves_the_tail_with_it(log: Path) -> None:
    tail = logfile.LogTail()
    tail.sync(log)
    tail.splits = {}
    entry = "* **Split**: [Folder](big/index.md) - at 12 notes\n"
    added = ("\n## 2026-01-03\n\n" + entry).encode("utf-8")
    with log.open("ab") as f:
        f.write(added)

    tail.appended(log, added, "## 2026-01-03", entry)

    assert tail.size == log.stat().st_size and tail.heading == "## 2026-01-03" and tail.splits == {"big": 12}
    assert tail.sync(log) is True


def test_an_append_of_a_log_not_read_yet_changes_nothing(log: Path) -> None:
    tail = logfile.LogTail()

    tail.appended(log, b"x", None, "* x")

    assert tail.size == -1


def test_an_append_while_someone_else_wrote_too_makes_the_next_look_read_the_file_again(log: Path) -> None:
    tail = logfile.LogTail()
    tail.sync(log)
    with log.open("ab") as f:
        f.write(b"* **Created**: by another process\n* **Created**: by the store\n")

    tail.appended(log, b"* **Created**: by the store\n", None, "* **Created**: by the store")

    assert tail.size == -1


def test_an_append_to_a_log_that_was_deleted_makes_the_next_look_read_the_file_again(log: Path) -> None:
    tail = logfile.LogTail()
    tail.sync(log)
    log.unlink()

    tail.appended(log, b"* **Created**: x\n", None, "* **Created**: x")

    assert tail.size == -1


def test_the_proposals_of_a_missing_file_are_none_and_of_a_damaged_one_are_none_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert read_proposals(tmp_path) == []

    (tmp_path / PROPOSALS_FILE).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / PROPOSALS_FILE).write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="llmw2.bundle.proposals"):
        assert read_proposals(tmp_path) == []

    assert "ignoring" in caplog.text


def test_proposals_written_are_the_proposals_read(tmp_path: Path) -> None:
    proposal = Proposal(id="p1", label="suppliers", description="Who we buy from.", notes=["abc123"])

    write_proposals(tmp_path, [proposal])

    assert read_proposals(tmp_path) == [proposal]
