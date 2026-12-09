# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The journal's format as a program reads it: the format number of a folder, a record cut short or damaged being no record, a journal
opened to be read refusing to write, and the segments' file-names."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import struct
from pathlib import Path

import pytest

from llmw2.bundle import journal as J
from llmw2.errors import BundleFormatError

SALT = 0x1234


def test_a_folder_that_says_nothing_of_its_format_is_in_the_first(tmp_path: Path) -> None:
    assert J.bundle_format(tmp_path) == 1 and J.bundle_format(tmp_path / "no-such-folder") == 1


def test_a_folder_says_its_format_once_and_keeps_it(tmp_path: Path) -> None:
    (tmp_path / ".llmw2").mkdir()
    (tmp_path / ".llmw2" / "format.99.tmp").write_text("left by a process that died", encoding="utf-8")

    J.write_format(tmp_path)
    J.write_format(tmp_path)  # the second does nothing

    assert J.bundle_format(tmp_path) == J.BUNDLE_FORMAT and not list((tmp_path / ".llmw2").glob("format.*.tmp"))


def test_a_format_file_that_is_not_a_number_or_not_text_is_a_format_error(tmp_path: Path) -> None:
    (tmp_path / ".llmw2").mkdir()
    path = tmp_path / J.FORMAT_FILE
    path.write_text("two\n", encoding="utf-8")
    with pytest.raises(BundleFormatError, match="does not hold a format number"):
        J.bundle_format(tmp_path)

    path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(BundleFormatError, match="does not hold a format number"):
        J.bundle_format(tmp_path)


def test_a_folder_in_a_newer_format_is_not_opened(tmp_path: Path) -> None:
    (tmp_path / ".llmw2").mkdir()
    (tmp_path / J.FORMAT_FILE).write_text(f"{J.BUNDLE_FORMAT + 1}\n", encoding="utf-8")

    with pytest.raises(BundleFormatError, match="newer than the format"):
        J.check_format(tmp_path)


def test_a_format_file_another_program_holds_for_good_is_a_system_error_not_a_format_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(self: Path) -> bytes:
        raise PermissionError("held by an indexer")

    monkeypatch.setattr(Path, "read_bytes", denied)
    monkeypatch.setattr(J.time, "sleep", lambda s: None)

    with pytest.raises(PermissionError):
        J.bundle_format(tmp_path)


def test_a_header_cut_short_is_no_header() -> None:
    assert J.parse_header(b"too short") is None


def test_a_header_packed_is_the_header_parsed() -> None:
    header = J.Header(version=J.VERSION, number=3, salt=SALT, node="host-1")

    assert J.parse_header(header.pack()) == header


def test_a_record_body_is_its_metadata_then_its_text() -> None:
    body = J.encode_body({"id": "abc"}, "texte é".encode())

    assert J._decode_body(body) == ({"id": "abc"}, "texte é".encode())


@pytest.mark.parametrize(
    "body",
    [b"", b"\x01\x00", struct.pack("<I", 99) + b"{}", struct.pack("<I", 3) + b"{x}", J.encode_body({})[:3]],
    ids=["empty", "cut length", "length past the end", "not json", "cut"],
)
def test_a_record_body_that_is_cut_or_damaged_is_no_body(body: bytes) -> None:
    assert J._decode_body(body) is None


def test_a_body_whose_metadata_is_not_an_object_is_no_body() -> None:
    raw = b"[1, 2]"

    assert J._decode_body(struct.pack("<I", len(raw)) + raw) is None


def test_a_record_packed_is_found_where_it_was_put_and_nowhere_else() -> None:
    body = J.encode_body({"id": "abc"}, b"text")
    data = bytes(J.HEADER_SIZE) + J.pack_record(SALT, 1, 0, J.T_ENTRY, 0, body)

    found = J._parse_at(data, J.HEADER_SIZE, SALT)

    assert found is not None and found[1] == body and found[0][2] == 1
    assert J._parse_at(data, J.HEADER_SIZE, SALT + 1) is None  # another segment's salt: not its record
    assert J._parse_at(data, -1, SALT) is None
    assert J._parse_at(data, len(data), SALT) is None
    assert J._parse_at(data, J.HEADER_SIZE, SALT, limit=J.HEADER_SIZE + J.HEAD_SIZE) is None  # the end of what is valid comes first


def test_a_record_cut_in_the_middle_of_its_body_is_no_record() -> None:
    data = bytes(J.HEADER_SIZE) + J.pack_record(SALT, 1, 0, J.T_ENTRY, 0, J.encode_body({"id": "abc"}, b"a long enough text to cut"))

    assert J._parse_at(data[: J.HEADER_SIZE + J.HEAD_SIZE + 8], J.HEADER_SIZE, SALT) is None


def test_a_record_of_a_type_not_known_keeps_its_body_as_it_is_and_a_known_one_with_a_damaged_body_is_dropped() -> None:
    unknown = J._record_from(0, SALT, 0, (10, 0, 1, 0, ord("?"), 0), b"raw bytes")
    damaged = J._record_from(0, SALT, 0, (3, 0, 1, 0, J.T_ENTRY, 0), b"abc")

    assert unknown is not None and unknown.meta == {} and unknown.text == b"raw bytes"
    assert damaged is None


def test_a_journal_opened_to_be_read_refuses_to_write(tmp_path: Path) -> None:
    j = J.Journal(tmp_path, writable=False)

    with pytest.raises(J.JournalError, match="opened to be read"):
        j.append(J.T_ENTRY, {"id": "abc"}, b"text")
    with pytest.raises(J.JournalError, match="opened to be read"):
        j.append_entry("text")
