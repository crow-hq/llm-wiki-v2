# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Text out of the files people drop in: plain text, Markdown, HTML, PDFs with a text layer, Office and OpenDocument."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import io
import re
from collections.abc import Callable
from pathlib import PurePath
from typing import TYPE_CHECKING, Any

from llmw2.bundle import formats
from llmw2.bundle.keys import masked
from llmw2.bundle.sheets import sheet_text
from llmw2.errors import InputError

if TYPE_CHECKING:
    from pypdf import PdfReader

TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".text", ".csv", ".json", ".rst", ""}
HTML_SUFFIXES = {".html", ".htm"}
DOCUMENT_SUFFIXES = {".docx", ".pptx", ".odt"}
SHEET_SUFFIXES = {".xlsx", ".ods"}  # one source per sheet: see `sheet_sources`
SUFFIXES = TEXT_SUFFIXES | HTML_SUFFIXES | DOCUMENT_SUFFIXES | SHEET_SUFFIXES | {".pdf"}
_SURROGATES = re.compile("[\ud800-\udfff]")
READABLE = "text, Markdown, HTML, PDF, Word (.docx), PowerPoint (.pptx), Excel (.xlsx) or OpenDocument (.odt, .ods)"
_TAG = f"[{chr(0xE0000)}-{chr(0xE007F)}]"
_NO_WIDTH = "".join(map(chr, (0x180E, *range(0x200B, 0x2010), *range(0x2060, 0x2065), *range(0xFE00, 0xFE10), 0xFEFF)))
_MAY_BE = re.compile(f"[{_NO_WIDTH}{chr(0x202D)}{chr(0x202E)}{chr(0xE0000)}-{chr(0xE01EF)}]")  # most texts have none: a quick look
_UNSEEN = re.compile(  # see `visible`
    f"({chr(0x1F3F4)}{_TAG}{{1,6}}{chr(0xE007F)})|{_TAG}+|[{_NO_WIDTH}{chr(0xE0100)}-{chr(0xE01EF)}]{{3,}}|[{chr(0x202D)}{chr(0x202E)}]+"
)
MAX_PAGE_CHARS = 500_000  # bytes of text one PDF page may show: pypdf joins them in quadratic time; drawings do not count
PDF_SAMPLE_PAGES = 200  # pages after which a PDF projected past 2x the text limit is refused at once


def extract_text(data: bytes, filename: str) -> str:
    """The text of a file, without lone surrogates (which no UTF-8 file can hold); InputError when the type is unsupported
    or no text is found.

    A spreadsheet gives all its sheets, one after the other; `sheet_sources` gives them one by one.
    """
    return _printable(_extract_text(data, filename))


def html_as_it_was(data: bytes, filename: str) -> str | None:
    """What was read of an HTML file before its tags were (2.1 and earlier): a wiki may hold it filed as this. None for other files."""
    return _plain(data) if PurePath(filename).suffix.lower() in HTML_SUFFIXES else None


def _printable(text: str) -> str:
    """`text` with each lone surrogate (a reader can pass one on from a broken file) replaced, so that it can be written as UTF-8, and
    without what nobody sees or no one should (`clean`)."""
    return clean(_SURROGATES.sub("\ufffd", text))


def clean(text: str) -> str:
    """`text` as the wiki takes it in and as the memory's tools give it: what no screen shows left out, and the keys in it masked."""
    return masked(visible(text))


def visible(text: str) -> str:
    """`text` without the characters that no screen shows and a model reads: a sentence written in them is an order to the model that no
    person sees. They are the letters of the Unicode tags (but in a flag), three or more characters of no width or variation selectors in
    a row (one or two are how some scripts and emoji are written), and the two marks that show a text in reverse."""
    return text if text.isascii() or not _MAY_BE.search(text) else _UNSEEN.sub(lambda m: m[1] or "", text)


def _extract_text(data: bytes, filename: str) -> str:
    suffix = PurePath(filename).suffix.lower()
    if suffix == ".pdf":
        text = _pdf_text(data)
        if not text.strip():
            raise InputError(f"{filename}: the PDF has no text layer (scanned?); run OCR first")
        return text
    if suffix in DOCUMENT_SUFFIXES:
        return formats.markdown(data)
    if suffix in HTML_SUFFIXES:
        from llmw2.bundle import htmltext  # loaded for the first page, not for whoever has none

        return htmltext.read(data)
    if suffix in SHEET_SUFFIXES:
        return "\n".join(text for _, text in sheet_sources(data, filename))
    if suffix not in TEXT_SUFFIXES:
        raise InputError(f"{filename}: unsupported file type {suffix!r} (readable: {READABLE})")
    if b"\x00" in data[:8192]:  # git's test for binary: text never holds a NUL byte
        raise InputError(f"{filename}: a binary file, not text")
    return _plain(data)


def _plain(data: bytes) -> str:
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


def _page_guard(page_num: int, limit: int) -> Callable[..., None]:
    """A visitor for `extract_text` that stops a page as soon as the text its operators show passes `limit`."""
    shown = 0

    def count(operator: bytes, args: Any, *_: Any) -> None:
        nonlocal shown
        if operator not in (b"Tj", b"TJ", b"'", b'"') or not args:  # a broken operator may have no operand
            return
        items = args[-1] if operator == b"TJ" and isinstance(args[-1], list) else args[-1:]
        shown += sum(len(a) for a in items if isinstance(a, (str, bytes)))
        if shown > limit:
            raise InputError(
                f"the PDF is too heavy to read: page {page_num} shows more than {limit:,} characters of text "
                "(set OKF_MAX_PAGE_CHARS to raise the limit)"
            )

    return count


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import DependencyError

    max_chars = formats._max_text_chars()
    max_page_chars = formats._env_int("OKF_MAX_PAGE_CHARS", MAX_PAGE_CHARS)
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            _unlock(reader)
        total_pages = len(reader.pages)
        parts: list[str] = []
        chars = 0
        first = last = 0  # the first and the last page with text
        for page_num, page in enumerate(reader.pages, 1):
            chunk = (page.extract_text(visitor_operand_before=_page_guard(page_num, max_page_chars)) or "").strip()
            parts.append(chunk)
            if chunk:  # the length of the text as joined, the blank pages between two with text included
                first, last = first or page_num, page_num
                chars += len(chunk)
            length = chars + 2 * (last - first)
            if length > max_chars:
                raise InputError(
                    f"the PDF exceeds the {max_chars:,}-character text limit (set OKF_MAX_TEXT_CHARS to raise it)"
                )
            if page_num == PDF_SAMPLE_PAGES and length * total_pages > 2 * max_chars * PDF_SAMPLE_PAGES:
                raise InputError(
                    f"the PDF is projected to exceed the {max_chars:,}-character text limit across {total_pages:,} pages "
                    "(set OKF_MAX_TEXT_CHARS to raise it)"
                )
        return "\n\n".join(parts).strip()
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
