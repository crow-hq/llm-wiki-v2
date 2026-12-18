# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Text out of the files people drop in: plain text, Markdown, PDFs with a text layer, Office and OpenDocument."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import io
import re
from pathlib import PurePath
from typing import TYPE_CHECKING

from llmw2.bundle import formats
from llmw2.bundle.sheets import sheet_text
from llmw2.errors import InputError

if TYPE_CHECKING:
    from pypdf import PdfReader

TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".text", ".csv", ".json", ".html", ".htm", ".rst", ""}
DOCUMENT_SUFFIXES = {".docx", ".pptx", ".odt"}
SHEET_SUFFIXES = {".xlsx", ".ods"}  # one source per sheet: see `sheet_sources`
SUFFIXES = TEXT_SUFFIXES | DOCUMENT_SUFFIXES | SHEET_SUFFIXES | {".pdf"}
_SURROGATES = re.compile("[\ud800-\udfff]")
READABLE = "text, Markdown, PDF, Word (.docx), PowerPoint (.pptx), Excel (.xlsx) or OpenDocument (.odt, .ods)"


def extract_text(data: bytes, filename: str) -> str:
    """The text of a file, without lone surrogates (which no UTF-8 file can hold); InputError when the type is unsupported
    or no text is found.

    A spreadsheet gives all its sheets, one after the other; `sheet_sources` gives them one by one.
    """
    return _printable(_extract_text(data, filename))


def _printable(text: str) -> str:
    """`text` with each lone surrogate (a reader can pass one on from a broken file) replaced, so that it can be written as UTF-8."""
    return _SURROGATES.sub("\ufffd", text)


def _extract_text(data: bytes, filename: str) -> str:
    suffix = PurePath(filename).suffix.lower()
    if suffix == ".pdf":
        text = _pdf_text(data)
        if not text.strip():
            raise InputError(f"{filename}: the PDF has no text layer (scanned?); run OCR first")
        return text
    if suffix in DOCUMENT_SUFFIXES:
        return formats.markdown(data)
    if suffix in SHEET_SUFFIXES:
        return "\n".join(text for _, text in sheet_sources(data, filename))
    if suffix not in TEXT_SUFFIXES:
        raise InputError(f"{filename}: unsupported file type {suffix!r} (readable: {READABLE})")
    if b"\x00" in data[:8192]:  # git's test for binary: text never holds a NUL byte
        raise InputError(f"{filename}: a binary file, not text")
    # One kind of line end: the same file saved on Windows and elsewhere is the same text, with the same hash.
    return data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def sheet_sources(data: bytes, filename: str) -> list[tuple[str, str]]:
    """(sheet name, source text) of each sheet of a spreadsheet that holds anything; InputError when there is none."""
    found = [(_printable(name), _printable(sheet_text(PurePath(filename).name, name, rows))) for name, rows in formats.sheets(data)]
    if not found:
        raise InputError(f"{filename}: the spreadsheet is empty")
    return found


def is_spreadsheet(filename: str) -> bool:
    return PurePath(filename).suffix.lower() in SHEET_SUFFIXES


def title_of(filename: str) -> str:
    """A readable title from a file name: "q3-board_minutes.pdf" → "q3 board minutes"."""
    return " ".join(PurePath(filename).stem.replace("_", " ").replace("-", " ").split()) or filename


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import DependencyError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            _unlock(reader)
        return "\n\n".join((page.extract_text() or "").strip() for page in reader.pages).strip()
    except InputError:
        raise
    except DependencyError as e:  # AES, with no `cryptography` package: RC4 needs none, so the same PDF may open elsewhere
        message = "cannot read the PDF: it is encrypted with AES, which needs the cryptography package (pip install cryptography)"
        raise InputError(message) from e
    except Exception as e:  # pypdf raises whatever a broken file leads it to: all the file's fault, none a reason to stop a batch
        raise InputError(f"cannot read the PDF: {type(e).__name__}: {str(e)[:120]}") from e


def _unlock(reader: PdfReader) -> None:
    """Open a PDF that asks for a password with the empty one (many do: they only forbid copying); InputError when it needs a real one."""
    if not reader.decrypt(""):
        raise InputError("cannot read the PDF: it is protected by a password")
