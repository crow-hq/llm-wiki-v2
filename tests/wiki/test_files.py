# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Text extraction from dropped files, and helpers other tests reuse to build PDFs."""

from __future__ import annotations

import io
import struct

import pytest

from llmw2.bundle import files, formats
from llmw2.bundle.files import extract_text, title_of
from llmw2.errors import InputError


def make_pdf(*lines: str) -> bytes:
    """A minimal one-page PDF whose text layer holds `lines`."""
    text = " ".join(f"({line}) Tj 0 -20 Td" for line in lines)
    stream = f"BT /F1 12 Tf 72 720 Td {text} ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, obj)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def test_text_and_markdown_are_decoded_as_utf8() -> None:
    assert extract_text("# Caffè\n\nPrezzi.".encode(), "note.md") == "# Caffè\n\nPrezzi."
    assert extract_text(b"plain", "a.TXT") == "plain"


def test_a_utf8_bom_is_dropped() -> None:
    assert extract_text("﻿hello".encode(), "a.txt") == "hello"


def test_extract_text_when_a_utf8_bom_precedes_accented_text_then_decodes_it_without_the_bom() -> None:
    # ACT
    text = extract_text(b"\xef\xbb\xbf" + "Caffè".encode(), "menu.md")

    # ASSERT
    assert text == "Caffè"


@pytest.mark.parametrize("filename", ["photo.txt", "notes.md", "README"])
def test_extract_text_when_a_nul_byte_is_in_the_first_8_kb_then_raises(filename: str) -> None:
    # ARRANGE
    data = b"x" * 8191 + b"\x00" + b"more text"

    # ACT / ASSERT
    with pytest.raises(InputError, match=f"^{filename}: a binary file, not text$"):
        extract_text(data, filename)


def test_extract_text_when_a_nul_byte_comes_only_after_8_kb_then_decodes_the_file() -> None:
    # ARRANGE
    data = b"x" * 8192 + b"\x00tail"

    # ACT
    text = extract_text(data, "long.txt")

    # ASSERT
    assert text == "x" * 8192 + "\x00tail"


def test_pdf_text_layer_is_extracted() -> None:
    text = extract_text(make_pdf("Refunds within 30 days.", "Digital goods 14 days."), "policy.pdf")
    assert "Refunds within 30 days." in text and "Digital goods 14 days." in text


def test_pdf_without_text_is_rejected() -> None:
    with pytest.raises(ValueError, match="no text layer"):
        extract_text(make_pdf(), "scan.pdf")


def test_broken_pdf_is_rejected() -> None:
    with pytest.raises(ValueError):
        extract_text(b"%PDF-1.4 not really", "broken.pdf")


def _encrypted_pdf(user: str, owner: str) -> bytes:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf("Refunds within 30 days."))))
    writer.encrypt(user, owner)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_a_pdf_that_asks_for_a_password_is_refused_in_plain_words() -> None:
    pytest.importorskip("cryptography")

    with pytest.raises(InputError, match="protected by a password"):
        extract_text(_encrypted_pdf("secret", "owner"), "locked.pdf")


def test_a_pdf_whose_password_is_empty_is_read_like_any_other() -> None:
    pytest.importorskip("cryptography")

    assert "Refunds within 30 days." in extract_text(_encrypted_pdf("", "owner"), "copy-protected.pdf")


def test_a_pdf_that_needs_the_cryptography_package_says_so_and_not_that_it_has_a_password(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("cryptography")
    from pypdf import PdfReader
    from pypdf.errors import DependencyError

    def no_package(self: PdfReader, password: str) -> int:
        raise DependencyError("cryptography>=3.1 is required for AES algorithm")

    monkeypatch.setattr(PdfReader, "decrypt", no_package)  # where pypdf opens an AES file without the package
    with pytest.raises(InputError, match=r"encrypted with AES, which needs the cryptography package \(pip install cryptography\)"):
        extract_text(_encrypted_pdf("secret", "owner"), "locked.pdf")

    def no_package_at_open(self: PdfReader, *args: object, **kwargs: object) -> None:
        raise DependencyError("cryptography>=3.1 is required for AES algorithm")

    monkeypatch.setattr(PdfReader, "__init__", no_package_at_open)  # and where it does so already when it opens the file
    with pytest.raises(InputError, match="pip install cryptography"):
        extract_text(make_pdf("x"), "aes.pdf")


@pytest.mark.parametrize("error", [RecursionError("deep"), NotImplementedError("x" * 500), AttributeError("no"), struct.error("bad")])
def test_whatever_pypdf_raises_is_an_input_error_with_a_short_message(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    from pypdf import PdfReader

    def fail(self: PdfReader, *args: object, **kwargs: object) -> str:
        raise error

    monkeypatch.setattr("pypdf.PageObject.extract_text", fail)

    with pytest.raises(InputError, match=type(error).__name__) as caught:
        extract_text(make_pdf("text"), "odd.pdf")
    assert len(str(caught.value)) < 200


def test_a_lone_surrogate_in_what_a_reader_gives_is_replaced_so_that_the_text_can_be_written(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "_pdf_text", lambda data: "before \ud800 after")  # what a broken font map can give

    text = extract_text(b"%PDF", "odd.pdf")

    assert text == "before \ufffd after" and text.encode("utf-8")


def test_a_lone_surrogate_is_replaced_in_documents_and_sheets_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(formats, "markdown", lambda data: "a\udc00b")
    monkeypatch.setattr(formats, "sheets", lambda data: [("S\ud800", [["x\udfff"]])])

    assert extract_text(b"", "a.docx") == "a\ufffdb"
    [(name, text)] = files.sheet_sources(b"", "a.xlsx")
    assert name == "S\ufffd" and "x\ufffd" in text and text.encode("utf-8")


def test_unsupported_types_are_rejected() -> None:
    with pytest.raises(ValueError, match="unsupported file type"):
        extract_text(b"\x89PNG", "photo.png")


def test_title_of_turns_a_file_name_into_words() -> None:
    assert title_of("q3-board_minutes.pdf") == "q3 board minutes"
    assert title_of("README") == "README"
