# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Text extraction from dropped files, and helpers other tests reuse to build PDFs."""

from __future__ import annotations

import io
import struct
import zlib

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


def _build_pdf(objects: list[bytes]) -> bytes:
    """Assemble raw PDF object bodies (1-indexed) with root at object 1."""
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, obj)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def _stream_obj(raw: bytes, *, extra: bytes = b"", compress: bool = False) -> bytes:
    body = zlib.compress(raw) if compress else raw
    filt = b" /Filter /FlateDecode" if compress else b""
    return b"<<%s%s /Length %d >>\nstream\n%s\nendstream" % (extra, filt, len(body), body)


def _multipage_pdf(pages: list[str]) -> bytes:
    """A minimal PDF with one content stream per entry in `pages`."""
    # 1: Catalog, 2: Pages, 3: Font, then pairs of (Page, ContentStream).
    kids = b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(len(pages)))
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(pages)),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, text in enumerate(pages):
        page_id = 4 + 2 * i
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R /Resources << /Font << /F1 3 0 R >> >> >>"
            % (page_id + 1)
        )
        objects.append(_stream_obj(stream))
    return _build_pdf(objects)


def _one_page(stream: bytes) -> bytes:
    return _build_pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            _stream_obj(stream, compress=True),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
    )


def test_pdf_a_heavy_drawing_with_little_text_is_read() -> None:
    paths = b"1 1 m 2 2 l 3 3 4 4 5 5 c S\n" * 100_000  # 2.8 MB of drawing, as a map or a CAD page holds
    assert extract_text(_one_page(paths + b"BT /F1 12 Tf 72 720 Td (hello) Tj ET"), "map.pdf") == "hello"


@pytest.mark.parametrize("show", [b"(%s) Tj", b"[(%s)] TJ", b"(%s) '"])
def test_pdf_a_page_showing_too_much_text_is_refused(monkeypatch: pytest.MonkeyPatch, show: bytes) -> None:
    pdf = _one_page(b"BT /F1 12 Tf 72 720 Td " + (show % (b"x" * 300)) * 2 + b" ET")
    monkeypatch.setenv("OKF_MAX_PAGE_CHARS", "500")
    with pytest.raises(InputError, match=r"page 1 .*500.*OKF_MAX_PAGE_CHARS"):
        extract_text(pdf, "dense.pdf")
    monkeypatch.setenv("OKF_MAX_PAGE_CHARS", "600")
    assert "xxx" in extract_text(pdf, "dense.pdf")


def test_pdf_text_limit_stops_as_soon_as_exceeded_and_preserves_exact_text_under_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _multipage_pdf(["a" * 10, "b" * 10, "c" * 10, "d" * 10])
    expected = extract_text(pdf, "four.pdf")
    assert expected == "aaaaaaaaaa\n\nbbbbbbbbbb\n\ncccccccccc\n\ndddddddddd"

    monkeypatch.setenv("OKF_MAX_TEXT_CHARS", str(len(expected)))
    assert extract_text(pdf, "four.pdf") == expected

    calls = 0
    real_extract = __import__("pypdf").PageObject.extract_text

    def spy(self: object, *args: object, **kwargs: object) -> str:
        nonlocal calls
        calls += 1
        return str(real_extract(self, *args, **kwargs))

    monkeypatch.setattr("pypdf.PageObject.extract_text", spy)
    monkeypatch.setenv("OKF_MAX_TEXT_CHARS", "20")
    with pytest.raises(InputError, match=r"20.*OKF_MAX_TEXT_CHARS"):
        extract_text(pdf, "four.pdf")
    assert calls == 2  # stops at page 2 (10 + 2 + 10 = 22 > 20), never reads pages 3-4


def test_pdf_200_page_projection_refuses_huge_pdf_at_page_200(monkeypatch: pytest.MonkeyPatch) -> None:
    # 500 pages of 20 chars each: after 200 pages chars = 200*20 + 199*2 = 4398 <= 5000,
    # projected = 4398 / 200 * 500 = 10995 > 2 * 5000 = 10000 -> raises at page 200.
    pdf = _multipage_pdf(["x" * 20] * 500)
    calls = 0
    real_extract = __import__("pypdf").PageObject.extract_text

    def spy(self: object, *args: object, **kwargs: object) -> str:
        nonlocal calls
        calls += 1
        return str(real_extract(self, *args, **kwargs))

    monkeypatch.setattr("pypdf.PageObject.extract_text", spy)
    monkeypatch.setenv("OKF_MAX_TEXT_CHARS", "5000")
    with pytest.raises(InputError, match=r"5,000.*OKF_MAX_TEXT_CHARS"):
        extract_text(pdf, "huge.pdf")
    assert calls == 200

    # A 300-page PDF whose projection stays <= 2 * limit and whose remaining pages are empty succeeds.
    sparse = _multipage_pdf(["x" * 10] * 200 + [""] * 100)
    calls = 0
    monkeypatch.setenv("OKF_MAX_TEXT_CHARS", "3000")
    text = extract_text(sparse, "sparse.pdf")
    assert calls == 300 and len(text) == 200 * 10 + 199 * 2


@pytest.mark.parametrize("var", ["OKF_MAX_TEXT_CHARS", "OKF_MAX_PAGE_CHARS"])
@pytest.mark.parametrize("bad", ["abc", "0", "-1", "2.5"])
def test_invalid_pdf_limit_env_raises_input_error_naming_it(monkeypatch: pytest.MonkeyPatch, var: str, bad: str) -> None:
    monkeypatch.setenv(var, bad)
    with pytest.raises(InputError, match=var):
        extract_text(make_pdf("hello"), "doc.pdf")


def test_a_pdf_operator_with_no_operand_does_not_refuse_the_document() -> None:
    assert extract_text(_one_page(b"BT /F1 12 Tf 10 700 Td TJ 0 TJ (alpha) Tj ET"), "a.pdf") == "alpha"


def test_the_blank_pages_between_two_with_text_count_in_the_text_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _multipage_pdf(["aaaa", "", "", "aaaa"])
    text = extract_text(pdf, "a.pdf")
    monkeypatch.setenv("OKF_MAX_TEXT_CHARS", str(len(text)))
    assert extract_text(pdf, "a.pdf") == text
    monkeypatch.setenv("OKF_MAX_TEXT_CHARS", str(len(text) - 1))
    with pytest.raises(InputError, match="OKF_MAX_TEXT_CHARS"):
        extract_text(pdf, "a.pdf")


def test_blank_pages_after_the_text_do_not_count_in_the_projection(monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = _multipage_pdf(["x" * 100] + [""] * 499)
    monkeypatch.setenv("OKF_MAX_TEXT_CHARS", "500")
    assert extract_text(pdf, "a.pdf") == "x" * 100
