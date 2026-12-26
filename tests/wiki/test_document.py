# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from llmw2.bundle import document
from llmw2.bundle.document import OKFDocument, OKFDocumentError

NOTE = (
    "---\n"
    "type: Note\n"
    "title: Refund policy\n"
    "tags: [refunds, policy]\n"
    "generated: {by: test, at: 2026-05-27T00:00:00Z}\n"
    "---\n"
    "\n"
    "# Refund policy\n"
    "\n"
    "Acme refunds orders within 30 days.\n"
)


def test_parse_splits_frontmatter_and_body() -> None:
    doc = OKFDocument.parse(NOTE)

    assert doc.frontmatter["type"] == "Note"
    assert doc.frontmatter["tags"] == ["refunds", "policy"]
    assert doc.body == "# Refund policy\n\nAcme refunds orders within 30 days."


def test_round_trip_is_byte_identical_and_keeps_timestamps_as_text() -> None:
    doc = OKFDocument.parse(NOTE)

    assert doc.frontmatter["generated"]["at"] == "2026-05-27T00:00:00Z"
    again = OKFDocument.parse(doc.serialize())
    assert again == doc
    assert again.serialize() == doc.serialize()


def test_serialize_keeps_key_order_and_unicode() -> None:
    text = OKFDocument({"type": "Note", "title": "Perché"}, "Corpo").serialize()

    assert text == "---\ntype: Note\ntitle: Perché\n---\n\nCorpo\n"


@pytest.mark.parametrize("text", ["# Hello\n\nNo frontmatter here.\n", ""])
def test_text_without_frontmatter_is_all_body(text: str) -> None:
    assert OKFDocument.parse(text) == OKFDocument({}, text)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("---\ntype: X\nstill in frontmatter\n", "Unterminated YAML frontmatter block"),
        ("---\ntype: [unclosed\n---\n", "Invalid YAML in frontmatter"),
        ("---\n- a\n- b\n---\n", "Frontmatter must be a YAML mapping"),
    ],
)
def test_malformed_frontmatter_raises(text: str, message: str) -> None:
    with pytest.raises(OKFDocumentError, match=message):
        OKFDocument.parse(text)


@pytest.mark.parametrize("as_written", [False, True])
@pytest.mark.parametrize("value", [
    "[" * 30_000, "{a: " * 30_000, "\n  " + "- " * 30_000 + "x", "\n" + "\n".join(" " * n + "a:" for n in range(1, 1_500)),
], ids=["lists", "mappings", "lists on one line", "lines"])
def test_values_one_in_another_by_the_thousand_raise_and_do_not_end_the_process(value: str, as_written: bool) -> None:
    with pytest.raises(OKFDocumentError, match="Invalid YAML in frontmatter"):
        OKFDocument.parse(f"---\na: {value}\n---\nBody", as_written=as_written)


def test_many_values_side_by_side_are_read() -> None:
    text = "---\ntype: Note\nrows: [" + ", ".join(["[1, yes, 12:30]"] * 1_100) + "]\n---\nBody"

    assert OKFDocument.parse(text).frontmatter["rows"][-1] == [1, True, 750]
    assert OKFDocument.parse(text, as_written=True).frontmatter["rows"][-1] == ["1", "yes", "12:30"]


def test_empty_frontmatter_block_is_an_empty_mapping() -> None:
    assert OKFDocument.parse("---\n---\nBody\n") == OKFDocument({}, "Body")


def test_validate_requires_type_only() -> None:
    OKFDocument({"type": "Note"}).validate()
    with pytest.raises(OKFDocumentError, match="Missing required frontmatter keys: type"):
        OKFDocument({"title": "Untyped"}).validate()


def test_a_value_holding_a_delimiter_line_does_not_end_the_frontmatter() -> None:
    doc = OKFDocument({"type": "Note", "description": "Refund policy.\n---\nSecond line", "fields": {"a": "x\n---\ny"}}, "Body.\n")

    again = OKFDocument.parse(doc.serialize())

    assert again.frontmatter == doc.frontmatter
    assert again.body == "Body."


def test_a_byte_order_mark_before_the_frontmatter_is_ignored() -> None:
    doc = OKFDocument.parse("﻿" + NOTE)

    assert (doc.frontmatter["title"], doc.body) == ("Refund policy", "# Refund policy\n\nAcme refunds orders within 30 days.")


@pytest.mark.parametrize("separator", ["\x0c", "\u2028", "\x1e", "\x85"])
def test_characters_splitlines_breaks_on_stay_in_the_body(separator: str) -> None:
    body = f"Page one.{separator}Page two.\n"

    assert OKFDocument.parse(OKFDocument({"type": "Note"}, body).serialize()).body == body.rstrip("\n")


def test_a_file_being_replaced_by_another_process_is_read_once_it_is_there(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "note.md"
    path.write_bytes(NOTE.replace("\n", "\r\n").encode("utf-8"))
    real, refused = document.open_note, []

    def open_note(path: Path) -> Any:
        if len(refused) < 2:  # Windows refuses to open a file while another process replaces it
            refused.append(path)
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(document, "open_note", open_note)
    monkeypatch.setattr(document.time, "sleep", lambda _: None)

    doc = OKFDocument.read(path)

    assert len(refused) == 2
    assert (doc.frontmatter["title"], doc.body) == ("Refund policy", "# Refund policy\n\nAcme refunds orders within 30 days.")


def test_a_file_that_stays_refused_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "note.md"
    path.write_text(NOTE, encoding="utf-8")

    def open_note(path: Path) -> Any:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(document, "open_note", open_note)
    monkeypatch.setattr(document.time, "sleep", lambda _: None)

    with pytest.raises(PermissionError):
        OKFDocument.read(path)
